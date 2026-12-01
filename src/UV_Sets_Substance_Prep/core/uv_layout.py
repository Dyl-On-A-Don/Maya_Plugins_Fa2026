"""UV Layout engine.

Wraps every option of Maya's Unfold3D layout (``u3dLayout``) and adds:

* scopes       - pack everything together, each object on its own, or each
                 group of shells inside the UDIM tile it already sits in
* stacking     - stack similar shells with a real, user-set threshold
                 (max outline deviation in % of the shell size, size
                 tolerance, optional mirrored matches). Maya's own
                 polyUVStackSimilarShells stacks any shells with the same
                 topology, whatever their size or tolerance.
* overlap fix  - shells that overlap *themselves* (folded projections) can't
                 be fixed by packing; they are unfolded and/or re-projected
                 before the layout
* verification - counts (and optionally selects) faces that still overlap
                 after the layout, ignoring intentional stacks

    import UV_Sets_Substance_Prep.core.uv_layout as lay
    lay.layout()                                  # selection, saved settings
    lay.layout(stack=True, stack_threshold=0.5)   # override any setting
"""
import contextlib
import json
import math
import time
from collections import OrderedDict

import numpy as np
import maya.cmds as cmds
import maya.mel as mel
import maya.api.OpenMaya as om

from . import _common as c
from .uv_errors import UVToolError, require_plugin

EPS = 1e-12
SETTINGS_VAR = "uvtkLayoutSettings"
PRESETS_VAR = "uvtkLayoutUserPresets"

# (label, value) pairs; value is what u3dLayout expects. Mapping verified
# against Maya 2027's performPolyLayoutUV.mel and by measurement.
SCOPES = (("Pack all selected together", "together"),
          ("Pack each object on its own (objects share the region)", "per_object"),
          ("Pack each UDIM tile in place (shells stay in their tile)", "per_tile"))
PRE_ROTATE = (("Off", 0), ("Horizontal", 1), ("Vertical", 2),
              ("Axis X to V", 3), ("Axis Y to V", 4), ("Axis Z to V", 5))
PRE_SCALE = (("Off (keep current UV sizes)", 0),
             ("Preserve 3D (equal texel density)", 1),
             ("Preserve UV", 3))
SCALE_MODES = (("Off (keep size, don't fit)", 0),
               ("Uniform (fit region)", 2),
               ("Non-uniform (stretch to region)", 3))
DISTRIBUTION = (("Distribute over tiles", "distribute"), ("Center", "center"))
OVERLAP_FIX = (("Off (pack as is)", "off"),
               ("Unfold self-overlapping shells", "unfold"),
               ("Unfold, then auto-project what still overlaps", "unfold_project"),
               ("Auto-project self-overlapping shells", "project"))
PACK_REGIONS = OrderedDict([
    ("Full tile", (0.0, 1.0, 0.0, 1.0)), ("Top half", (0.0, 1.0, 0.5, 1.0)),
    ("Top left", (0.0, 0.5, 0.5, 1.0)), ("Top right", (0.5, 1.0, 0.5, 1.0)),
    ("Bottom half", (0.0, 1.0, 0.0, 0.5)), ("Bottom left", (0.0, 0.5, 0.0, 0.5)),
    ("Bottom right", (0.5, 1.0, 0.0, 0.5)), ("Left half", (0.0, 0.5, 0.0, 1.0)),
    ("Right half", (0.5, 1.0, 0.0, 1.0)), ("Custom", None)])

DEFAULTS = OrderedDict([
    # target
    ("uv_set", ""),                 # "" = each mesh's current UV set
    ("scope", "together"),
    ("start_udim", 1001),
    ("tiles_u", 1),
    ("tiles_v", 1),
    ("distribution", "distribute"),
    ("region", "Full tile"),
    ("region_box", [0.0, 1.0, 0.0, 1.0]),
    # texture / padding
    ("map_size", 2048),
    ("padding_units", "px"),        # px | uv
    ("shell_padding", 8.0),
    ("tile_margin", 4.0),
    # packer
    ("pack_resolution", 1024),      # packer raster grid (64-8192), higher = tighter/safer
    ("mutations", 1),               # packing iterations
    ("pre_rotate", 0),
    ("pre_scale", 1),
    ("scale_mode", 2),
    ("translate", True),
    ("rotate", True),
    ("rotate_step", 90.0),
    ("rotate_min", 0.0),
    ("rotate_max", 360.0),
    # repair
    ("fix_topology", False),        # Maya's "Fix non-manifold" before layout
    ("fix_self_overlap", "unfold_project"),
    ("unfold_iterations", 1),
    # stacking
    ("stack", False),
    ("stack_threshold", 1.0),       # max outline deviation, % of shell size
    ("stack_size_tolerance", 2.0),  # max size difference, %
    ("stack_mirrored", False),
    ("stack_across_objects", True),
    ("stack_same_topology", False),
    ("stack_samples", 128),
    # after
    ("verify", True),
    ("select_overlaps", False),
])

BUILTIN_PRESETS = OrderedDict([
    ("Default", {}),
    ("Game asset - stack similar", dict(stack=True, stack_threshold=1.0, stack_size_tolerance=2.0,
                                        shell_padding=8.0, tile_margin=4.0, map_size=2048)),
    ("Lightmap - every shell unique", dict(stack=False, fix_self_overlap="unfold_project",
                                           map_size=512, shell_padding=4.0, tile_margin=2.0,
                                           pack_resolution=1024, rotate_step=90.0)),
    ("Tight pack (slow)", dict(rotate_step=15.0, mutations=6, pack_resolution=2048,
                               shell_padding=4.0, tile_margin=2.0)),
    ("Keep scale (no fit)", dict(scale_mode=0, pre_scale=0)),
    ("UDIM - 4 tiles across", dict(tiles_u=4, tiles_v=1, distribution="distribute")),
    ("Repack each tile in place", dict(scope="per_tile")),
])


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def make_settings(base=None, **overrides):
    s = OrderedDict(DEFAULTS)
    for src in (base or {}, overrides):
        for k, v in src.items():
            if k in s:
                s[k] = v
    return s


def load_settings():
    raw = cmds.optionVar(query=SETTINGS_VAR) if cmds.optionVar(exists=SETTINGS_VAR) else ""
    try:
        return make_settings(json.loads(raw) if raw else {})
    except ValueError:
        return make_settings()


def save_settings(settings):
    cmds.optionVar(stringValue=(SETTINGS_VAR, json.dumps(make_settings(settings))))


def user_presets():
    raw = cmds.optionVar(query=PRESETS_VAR) if cmds.optionVar(exists=PRESETS_VAR) else ""
    try:
        return OrderedDict(json.loads(raw)) if raw else OrderedDict()
    except ValueError:
        return OrderedDict()


def all_presets():
    out = OrderedDict((k, make_settings(v)) for k, v in BUILTIN_PRESETS.items())
    for k, v in user_presets().items():
        out[k] = make_settings(v)
    return out


def save_user_preset(name, settings):
    presets = user_presets()
    presets[name] = dict(make_settings(settings))
    cmds.optionVar(stringValue=(PRESETS_VAR, json.dumps(presets)))


def delete_user_preset(name):
    presets = user_presets()
    if presets.pop(name, None) is not None:
        cmds.optionVar(stringValue=(PRESETS_VAR, json.dumps(presets)))
        return True
    return False


def _region_box(s):
    box = PACK_REGIONS.get(s["region"])
    if box is None:
        box = s["region_box"]
    u0, u1, v0, v1 = [float(x) for x in box]
    if u1 <= u0 or v1 <= v0:
        raise UVToolError("Layout", "The packing region is empty or inverted ({}).".format(box),
                          "Set U max greater than U min and V max greater than V min.")
    return u0, u1, v0, v1


def udim_offset(udim):
    i = int(udim) - 1001
    return i % 10, i // 10


def _flags(s, box, multi=True):
    width = max(box[1] - box[0], 1e-6)
    k = width / float(s["map_size"]) if s["padding_units"] == "px" else 1.0
    f = dict(resolution=int(s["pack_resolution"]), mutations=int(s["mutations"]),
             preRotateMode=int(s["pre_rotate"]), preScaleMode=int(s["pre_scale"]),
             layoutScaleMode=int(s["scale_mode"]), translate=bool(s["translate"]),
             shellSpacing=float(s["shell_padding"]) * k, tileMargin=float(s["tile_margin"]) * k,
             packBox=tuple(box), multiObject=bool(multi))
    if s["rotate"]:
        f.update(rotateMin=float(s["rotate_min"]), rotateMax=float(s["rotate_max"]),
                 rotateStep=float(s["rotate_step"]))
    else:
        f.update(rotateMin=0.0, rotateMax=0.0, rotateStep=0.0)
    if s["distribution"] == "center":
        f["tileAssignMode"] = 1
    if int(s["tiles_u"]) > 1:
        f["tileU"] = int(s["tiles_u"])
    if int(s["tiles_v"]) > 1:
        f["tileV"] = int(s["tiles_v"])
    return f


# --------------------------------------------------------------------------- #
# Selection -> shells
# --------------------------------------------------------------------------- #
def _sel_items(strings):
    """{transform long name: set(indices) or None for whole object}."""
    out = OrderedDict()
    if not strings:
        return out
    sel = om.MSelectionList()
    for s in strings:
        try:
            sel.add(s)
        except RuntimeError:
            pass
    for i in range(sel.length()):
        try:
            dag, comp = sel.getComponent(i)
        except RuntimeError:
            continue
        if dag.apiType() == om.MFn.kMesh:
            dag.pop()
        key = dag.fullPathName()
        if comp.isNull():
            out[key] = None
        elif out.get(key, 0) is not None:
            out.setdefault(key, set()).update(om.MFnSingleIndexedComponent(comp).getElements())
    return out


def resolve_selection(nodes=None):
    """{mesh: None (whole mesh) or {'uv': set, 'face': set}} from objects/components."""
    if nodes is None:
        nodes = cmds.ls(selection=True, long=True) or []
    nodes = [nodes] if isinstance(nodes, str) else list(nodes)
    out = OrderedDict()
    objects = [n for n in nodes if "." not in n]
    for mesh in c.get_meshes(objects) if objects else []:
        out[mesh] = None
    comps = [n for n in nodes if "." in n]
    uvs = [x for x in comps if ".map[" in x]
    other = [x for x in comps if ".map[" not in x]
    faces = (cmds.polyListComponentConversion(other, toFace=True) or []) if other else []
    for kind, items in (("uv", uvs), ("face", faces)):
        for mesh, ids in _sel_items(items).items():
            if mesh in out and out[mesh] is None:
                continue
            if ids is None:
                out[mesh] = None
                continue
            entry = out.setdefault(mesh, {"uv": set(), "face": set()})
            entry[kind].update(ids)
    return out


class Shell(object):
    def __init__(self, mesh, uv_set, uvs, faces, P, tri, bedges):
        self.mesh, self.uv_set = mesh, uv_set
        self.uvs, self.faces = uvs, faces
        self.pts = P[uvs]
        if len(tri):
            T = P[tri]
            d1, d2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
            sa = 0.5 * (d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
            w = np.abs(sa)
            self.area = float(w.sum())
            self.orient = 1 if sa.sum() >= 0 else -1
            cen = T.mean(1)
            self.centroid = (cen * w[:, None]).sum(0) / self.area if self.area > EPS else self.pts.mean(0)
        else:
            self.area, self.orient, self.centroid = 0.0, 1, self.pts.mean(0)
        self.segs = P[bedges] if len(bedges) else np.zeros((0, 2, 2))
        self.perim = float(np.linalg.norm(self.segs[:, 1] - self.segs[:, 0], axis=1).sum()) if len(bedges) else 0.0
        lo, hi = self.pts.min(0), self.pts.max(0)
        self.tile = (int(math.floor((lo[0] + hi[0]) * 0.5)), int(math.floor((lo[1] + hi[1]) * 0.5)))
        self.desc = None
        self.leader, self.members, self.xform, self.err = None, [], None, None


def _group(keys, values):
    if not len(keys):
        return {}
    order = np.argsort(keys, kind="stable")
    k, v = keys[order], values[order]
    cuts = np.flatnonzero(np.diff(k)) + 1
    return {int(kk[0]): vv for kk, vv in zip(np.split(k, cuts), np.split(v, cuts))}


def _mesh_fn(mesh):
    return om.MFnMesh(c.dag_path(c.get_shape(mesh)))


def read_uvs(mesh, uv_set):
    u, v = _mesh_fn(mesh).getUVs(uv_set)
    return np.column_stack((np.array(u, dtype=np.float64), np.array(v, dtype=np.float64)))


def collect_shells(targets, set_of):
    shells = []
    empty = np.zeros(0, dtype=np.int64)
    for mesh, want in targets.items():
        uv_set = set_of.get(mesh)
        if not uv_set:
            continue
        fn = _mesh_fn(mesh)
        counts, ids = fn.getAssignedUVs(uv_set)
        counts = np.array(counts, dtype=np.int64)
        ids = np.array(ids, dtype=np.int64)
        if not len(ids):
            continue
        sid = np.array(fn.getUvShellsIds(uv_set)[1], dtype=np.int64)
        P = read_uvs(mesh, uv_set)
        start = np.cumsum(counts) - counts
        face_c = np.repeat(np.arange(len(counts)), counts)
        pos = np.arange(len(ids)) - start[face_c]
        last = counts[face_c] - 1
        nxt = np.arange(len(ids)) + 1
        wrap = pos == last
        nxt[wrap] = start[face_c][wrap]
        j = np.flatnonzero((pos >= 1) & (pos < last))
        tri = np.stack((ids[start[face_c[j]]], ids[j], ids[j + 1]), 1) if len(j) else np.zeros((0, 3), np.int64)
        a, b = ids, ids[nxt]
        n = len(P)
        key = np.minimum(a, b) * n + np.maximum(a, b)
        _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
        border = (cnt[inv.ravel()] == 1) & (a != b)
        bed = np.stack((a[border], b[border]), 1)
        has = np.flatnonzero(counts > 0)
        face_shell = sid[ids[start[has]]]
        used = np.unique(ids)
        if want is None:
            wanted = set(np.unique(face_shell).tolist())
        else:
            wanted = set(sid[sorted(want["uv"])].tolist()) if want["uv"] else set()
            if want["face"]:
                wanted |= set(face_shell[np.isin(has, sorted(want["face"]))].tolist())
        gu = _group(sid[used], used)
        gf = _group(face_shell, has)
        gt = _group(sid[tri[:, 0]], np.arange(len(tri)))
        gb = _group(sid[bed[:, 0]], np.arange(len(bed)))
        for s in sorted(wanted):
            if s not in gf or s not in gu:
                continue
            shells.append(Shell(mesh, uv_set, gu[s], gf[s], P, tri[gt.get(s, empty)], bed[gb.get(s, empty)]))
    return shells


@contextlib.contextmanager
def _uv_context(meshes, uv_set):
    if uv_set:
        valid = [m for m in meshes if uv_set in c.uv_sets(m)]
        for m in set(meshes) - set(valid):
            c.warn("{} has no UV set '{}', skipped.".format(c.short_name(m), uv_set))
        with c.active_uv_set(valid, uv_set):
            yield OrderedDict((m, uv_set) for m in valid)
    else:
        yield OrderedDict((m, c.current_uv_set(m)) for m in meshes)


def _comps(shells, kind):
    per = OrderedDict()
    for sh in shells:
        per.setdefault(sh.mesh, []).extend((sh.uvs if kind == "map" else sh.faces).tolist())
    out = []
    for mesh, ids in per.items():
        out.extend(c.component_ranges(mesh, kind, ids))
    return out


# --------------------------------------------------------------------------- #
# Overlaps
# --------------------------------------------------------------------------- #
def overlapping_faces(shells):
    """Face components that overlap any other face among ``shells``."""
    comps = _comps(shells, "f")
    if not comps:
        return []
    return cmds.polyUVOverlap(comps, overlappingComponents=True) or []


def self_overlapping_shells(shells):
    hit = _sel_items(overlapping_faces(shells))
    bad = []
    for sh in shells:
        ids = hit.get(sh.mesh)
        if ids is None and sh.mesh in hit:
            ids = set(sh.faces.tolist())
        if not ids or not np.isin(sh.faces, sorted(ids)).any():
            continue
        if overlapping_faces([sh]):
            bad.append(sh)
    return bad


def _fix_topology(meshes):
    if not meshes:
        return 0
    try:
        errors = mel.eval("u3dTopoValid -type " + " ".join('"{}"'.format(m) for m in meshes)) or []
    except RuntimeError:
        return 0
    if errors:
        mel.eval("source Unfold3DFixNonManifold")
        mel.eval("Unfold3DFixNonManifold({" + ",".join('"{}"'.format(e) for e in errors) + "})")
    return len(errors)


def fix_self_overlaps(shells, s):
    """Returns (found, fixed, still_overlapping_shell_count). Shells change - recollect after."""
    mode = s["fix_self_overlap"]
    bad = self_overlapping_shells(shells)
    if not bad or mode == "off":
        return len(bad), 0, len(bad)
    left = bad
    if mode in ("unfold", "unfold_project"):
        for sh in bad:
            try:
                cmds.u3dUnfold(_comps([sh], "map"), iterations=int(s["unfold_iterations"]), pack=False,
                               borderintersection=True, triangleflip=True,
                               mapsize=int(s["map_size"]), roomspace=0)
            except RuntimeError as exc:
                c.warn("Unfold failed on a shell of {}: {}".format(c.short_name(sh.mesh), exc))
        refreshed = collect_shells(OrderedDict((sh.mesh, {"uv": set(), "face": set(sh.faces.tolist())})
                                               for sh in bad), {sh.mesh: sh.uv_set for sh in bad})
        left = self_overlapping_shells(refreshed)
    if mode in ("unfold_project", "project"):
        for sh in left:
            cmds.polyAutoProjection(_comps([sh], "f"), uvSetName=sh.uv_set, createNewMap=False,
                                    planes=6, optimize=1, layout=0, percentageSpace=0.2,
                                    insertBeforeDeformers=False)
            if c.current_uv_set(sh.mesh) != sh.uv_set:
                cmds.polyUVSet(sh.mesh, currentUVSet=True, uvSet=sh.uv_set)
        left = []
    return len(bad), len(bad) - len(left), len(left)


# --------------------------------------------------------------------------- #
# Stacking
# --------------------------------------------------------------------------- #
def _rot(P, a):
    ca, sa = math.cos(a), math.sin(a)
    return P @ np.array([[ca, sa], [-sa, ca]])


def _describe(sh, K):
    if sh.desc is not None:
        return sh.desc
    segs = sh.segs - sh.centroid
    L = np.linalg.norm(segs[:, 1] - segs[:, 0], axis=1) if len(segs) else np.zeros(0)
    total = float(L.sum())
    if total <= EPS:
        samples = sh.pts - sh.centroid
    else:
        t = (np.arange(K) + 0.5) / K * total
        cum = np.cumsum(L)
        idx = np.clip(np.searchsorted(cum, t), 0, len(L) - 1)
        f = (t - (cum[idx] - L[idx])) / np.maximum(L[idx], EPS)
        samples = segs[idx, 0] + (segs[idx, 1] - segs[idx, 0]) * f[:, None]
    cov = np.cov(samples.T) if len(samples) > 2 else np.eye(2)
    ev = np.linalg.eigvalsh(cov)
    theta = 0.5 * math.atan2(2 * cov[0, 1], cov[0, 0] - cov[1, 1])
    # Angles of the outline's farthest points (corners): cheap rotation candidates
    # that work for near-isotropic shells where principal axes are arbitrary.
    r = np.hypot(samples[:, 0], samples[:, 1])
    ang = np.arctan2(samples[:, 1], samples[:, 0])
    far = []
    for i in np.argsort(-r):
        if r[i] < 0.9 * r.max() and len(far) >= 2:
            break
        if all(abs((ang[i] - a + math.pi) % (2 * math.pi) - math.pi) > 0.2 for a in far):
            far.append(float(ang[i]))
        if len(far) >= 8:
            break
    sh.desc = (samples, segs, theta, float(ev[0] / max(ev[1], EPS)), far)
    return sh.desc


def _nn_mean(A, B):
    d = ((A[:, None, :] - B[None, :, :]) ** 2).sum(-1)
    return float(np.sqrt(d.min(1)).mean() + np.sqrt(d.min(0)).mean())


def _pt_seg(P, segs, chunk=4000000):
    if not len(segs):
        return np.full(len(P), np.inf)
    A, AB = segs[:, 0], segs[:, 1] - segs[:, 0]
    ll = np.maximum((AB ** 2).sum(1), EPS)
    step = max(1, chunk // max(len(segs), 1))
    out = []
    for i in range(0, len(P), step):
        AP = P[i:i + step, None, :] - A[None]
        t = np.clip((AP * AB).sum(-1) / ll, 0.0, 1.0)
        D = AP - t[..., None] * AB
        out.append(np.sqrt((D ** 2).sum(-1)).min(1))
    return np.concatenate(out)


def match_shells(a, b, s):
    """Fit ``b`` onto ``a``. Returns (deviation % of a's size, (angle, scale, mirror)) or None."""
    if a.area <= EPS or b.area <= EPS:
        return None
    if s["stack_same_topology"] and (len(a.uvs) != len(b.uvs) or len(a.faces) != len(b.faces)):
        return None
    sc = math.sqrt(a.area / b.area)
    if abs(sc - 1.0) * 100.0 > float(s["stack_size_tolerance"]) + 1e-6:
        return None
    if a.perim > EPS and abs(b.perim * sc / a.perim - 1.0) > 0.5:
        return None
    mirror = a.orient != b.orient
    if mirror and not s["stack_mirrored"]:
        return None
    K = int(s["stack_samples"])
    Sa, Ga, ta, an_a, far_a = _describe(a, K)
    Sb, Gb, tb, an_b, far_b = _describe(b, K)
    M = np.array([-1.0 if mirror else 1.0, 1.0])
    Sb2 = Sb * sc * M
    tb2 = -tb if mirror else tb
    fb = [math.pi - x if mirror else x for x in far_b]
    cands = [ta - tb2 + k * math.pi / 2 for k in range(4)]
    cands += [far_a[0] - x for x in fb] if far_a else []
    limit = float(s["stack_threshold"])
    step = max(1, len(Sa) // 32)

    def evaluate(phi):
        for _ in range(8):  # ICP refinement of the angle
            R = _rot(Sb2, phi)
            nn = Sa[((R[:, None, :] - Sa[None]) ** 2).sum(-1).argmin(1)]
            d = math.atan2(float((R[:, 0] * nn[:, 1] - R[:, 1] * nn[:, 0]).sum()), float((R * nn).sum()))
            phi += d
            if abs(d) < 1e-7:
                break
        Gb2 = _rot((Gb * sc * M).reshape(-1, 2), phi).reshape(-1, 2, 2)
        err = max(float(_pt_seg(_rot(Sb2, phi), Ga).max()), float(_pt_seg(Sa, Gb2).max()))
        return err / math.sqrt(a.area) * 100.0, phi

    Sa_s = Sa[::step]
    phi = min(cands, key=lambda p: _nn_mean(_rot(Sb2[::step], p), Sa_s))
    err, phi = evaluate(phi)
    if err > limit and max(an_a, an_b) > 0.6:
        # Near-isotropic outline: fall back to a coarse brute-force angle search.
        brute = [math.radians(x) for x in range(0, 360, 4)]
        phi2 = min(brute, key=lambda p: _nn_mean(_rot(Sb2[::step], p), Sa_s))
        err2, phi2 = evaluate(phi2)
        if err2 < err:
            err, phi = err2, phi2
    return err, (phi, sc, mirror)


def find_stacks(shells, s, per_mesh=False):
    """Assign shell.leader / .xform. Returns the leaders (shells that get packed)."""
    for sh in shells:
        sh.leader, sh.members, sh.xform, sh.err = None, [], None, None
    leaders = []
    tol = float(s["stack_size_tolerance"])
    for sh in sorted(shells, key=lambda x: -x.area):
        best = None
        if sh.area > EPS:
            for L in leaders:
                if (per_mesh or not s["stack_across_objects"]) and L.mesh != sh.mesh:
                    continue
                if L.area <= EPS or abs(math.sqrt(L.area / sh.area) - 1.0) * 100.0 > tol + 1e-6:
                    continue
                m = match_shells(L, sh, s)
                if m and m[0] <= float(s["stack_threshold"]) and (best is None or m[0] < best[0]):
                    best = (m[0], L, m[1])
        if best:
            sh.err, sh.leader, sh.xform = best
            best[1].members.append(sh)
        else:
            leaders.append(sh)
    return leaders


def _edit(mesh, uvs, pre, mirror, angle, su, sv, post):
    """x -> diag(su, sv) @ Rot(angle) @ Mirror @ (x - pre) + post."""
    comps = c.component_ranges(mesh, "map", uvs.tolist())
    if abs(su - sv) <= 1e-9 * max(abs(su), 1.0):
        # One call: polyEditUV scales, then rotates about the pivot, then translates
        # (order verified in Maya 2027). A mirror is a negative U scale.
        cmds.polyEditUV(comps, pivotU=float(pre[0]), pivotV=float(pre[1]),
                        scaleU=-su if mirror else su, scaleV=sv, angle=math.degrees(angle),
                        uValue=float(post[0] - pre[0]), vValue=float(post[1] - pre[1]), relative=True)
        return
    cmds.polyEditUV(comps, uValue=-pre[0], vValue=-pre[1], relative=True)
    if mirror:
        cmds.polyEditUV(comps, pivotU=0.0, pivotV=0.0, scaleU=-1.0, scaleV=1.0)
    if abs(angle) > 1e-9:
        cmds.polyEditUV(comps, pivotU=0.0, pivotV=0.0, angle=math.degrees(angle))
    if abs(su - 1.0) > 1e-9 or abs(sv - 1.0) > 1e-9:
        cmds.polyEditUV(comps, pivotU=0.0, pivotV=0.0, scaleU=su, scaleV=sv)
    cmds.polyEditUV(comps, uValue=post[0], vValue=post[1], relative=True)


def _fit_affine(P0, P1):
    X = np.column_stack((P0, np.ones(len(P0))))
    sol = np.linalg.lstsq(X, P1, rcond=None)[0]
    A, t = sol[:2].T, sol[2]
    psi = math.atan2(A[1, 0] - A[0, 1], A[0, 0] + A[1, 1])
    return psi, math.hypot(A[0, 0], A[0, 1]), math.hypot(A[1, 0], A[1, 1]), t


def place_members(leaders, moved=True):
    """Move every stacked shell onto its leader (at the leader's current position)."""
    cache = {}
    count = 0
    for L in leaders:
        if not L.members:
            continue
        psi, sx, sy, t = 0.0, 1.0, 1.0, np.zeros(2)
        if moved:
            key = (L.mesh, L.uv_set)
            if key not in cache:
                cache[key] = read_uvs(L.mesh, L.uv_set)
            psi, sx, sy, t = _fit_affine(L.pts, cache[key][L.uvs])
        ca = _rot(L.centroid[None], psi)[0] * [sx, sy] + t
        for m in L.members:
            phi, sc, mirror = m.xform
            _edit(m.mesh, m.uvs, m.centroid, mirror, phi + psi, sx * sc, sy * sc, ca)
            count += 1
    return count


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def _targets(nodes, action):
    targets = resolve_selection(nodes)
    if not targets:
        raise UVToolError(action, "Nothing usable is selected.",
                          "Select meshes, faces or UVs first.")
    return targets


def _prepare(nodes, s, report):
    targets = _targets(nodes, "Layout")
    report["meshes"] = len(targets)
    return targets


def layout(nodes=None, settings=None, **overrides):
    """Lay out the selected objects / shells. Returns a report dict.

    settings: dict (see DEFAULTS); None = saved settings. Keyword overrides
    win over both. The whole operation is one undo step.
    """
    s = make_settings(settings if settings is not None else load_settings(), **overrides)
    require_plugin("Layout")
    report = OrderedDict()
    t0 = time.perf_counter()
    targets = _prepare(nodes, s, report)
    region = _region_box(s)
    scope = s["scope"]
    with c.undo_chunk("UVTK Layout"), _uv_context(list(targets), s["uv_set"]) as set_of:
        targets = OrderedDict((m, w) for m, w in targets.items() if m in set_of)
        if s["fix_topology"]:
            report["topology_fixes"] = _fix_topology(list(targets))
        shells = collect_shells(targets, set_of)
        if not shells:
            raise UVToolError("Layout", "No UV shells were found in the selection.",
                              "Make sure the meshes have UVs in the chosen UV set; create some "
                              "with a projection first.")
        found, fixed, left = fix_self_overlaps(shells, s)
        report.update(self_overlaps_found=found, self_overlaps_fixed=fixed, self_overlaps_left=left)
        if found and s["fix_self_overlap"] != "off":
            targets = OrderedDict()
            for sh in shells:
                targets.setdefault(sh.mesh, {"uv": set(), "face": set()})["face"].update(sh.faces.tolist())
            shells = collect_shells(targets, set_of)
        report["shells"] = len(shells)

        if s["stack"]:
            leaders = find_stacks(shells, s, per_mesh=scope == "per_object")
        else:
            leaders = list(shells)
            for sh in shells:
                sh.leader, sh.members = None, []
        report["stacks"] = sum(1 for L in leaders if L.members)
        report["stacked_shells"] = len(shells) - len(leaders)

        # Group leaders and pack.
        groups = OrderedDict()
        if scope == "per_object":
            for L in leaders:
                groups.setdefault(("mesh", L.mesh), []).append(L)
        elif scope == "per_tile":
            for L in leaders:
                groups.setdefault(("tile", L.tile), []).append(L)
        else:
            groups[("all", None)] = leaders
        du0, dv0 = udim_offset(s["start_udim"])
        for (kind, key), members in groups.items():
            du, dv = key if kind == "tile" else (du0, dv0)
            box = (region[0] + du, region[1] + du, region[2] + dv, region[3] + dv)
            cmds.u3dLayout(_comps(members, "map"), **_flags(s, box, multi=True))
        place_members(leaders, moved=True)

        if s["verify"]:
            hits = []
            for members in groups.values() if scope == "per_object" else [leaders]:
                hits.extend(overlapping_faces(members))
            n = sum(len(v) if v is not None else 0 for v in _sel_items(hits).values())
            report["overlapping_faces"] = n
            if hits and s["select_overlaps"]:
                cmds.select(hits, replace=True)
    report["time"] = time.perf_counter() - t0
    _log_report(report)
    return report


def stack_similar(nodes=None, settings=None, **overrides):
    """Stack similar shells onto each other without repacking."""
    s = make_settings(settings if settings is not None else load_settings(), **overrides)
    report = OrderedDict()
    targets = _prepare(nodes, s, report)
    with c.undo_chunk("UVTK Stack Similar"), _uv_context(list(targets), s["uv_set"]) as set_of:
        shells = collect_shells(OrderedDict((m, w) for m, w in targets.items() if m in set_of), set_of)
        leaders = find_stacks(shells, s)
        report["shells"] = len(shells)
        report["stacks"] = sum(1 for L in leaders if L.members)
        report["stacked_shells"] = place_members(leaders, moved=False)
    _log_report(report)
    return report


def preview_stacks(nodes=None, settings=None, **overrides):
    """Select the UVs of every shell that WOULD be stacked (nothing moves)."""
    s = make_settings(settings if settings is not None else load_settings(), **overrides)
    targets = _targets(nodes, "Stack preview")
    with _uv_context(list(targets), s["uv_set"]) as set_of:
        shells = collect_shells(OrderedDict((m, w) for m, w in targets.items() if m in set_of), set_of)
        leaders = find_stacks(shells, s)
    groups = [[L] + L.members for L in leaders if L.members]
    comps = _comps([sh for g in groups for sh in g], "map")
    if comps:
        cmds.select(comps, replace=True)
    else:
        cmds.select(clear=True)
    errs = [m.err for g in groups for m in g[1:]]
    c.info("Stack preview: {} group(s), {} shell(s) would stack{}.".format(
        len(groups), len(errs), ", worst deviation {:.2f}%".format(max(errs)) if errs else ""))
    return groups


def select_overlaps(nodes=None, self_only=False, settings=None, **overrides):
    s = make_settings(settings if settings is not None else load_settings(), **overrides)
    targets = _targets(nodes, "Select overlaps")
    with _uv_context(list(targets), s["uv_set"]) as set_of:
        shells = collect_shells(OrderedDict((m, w) for m, w in targets.items() if m in set_of), set_of)
        if self_only:
            hits = _comps(self_overlapping_shells(shells), "f")
        else:
            hits = overlapping_faces(shells)
    if hits:
        cmds.select(hits, replace=True)
    else:
        cmds.select(clear=True)
    c.info("{} {}.".format("Self-overlapping shells:" if self_only else "Overlapping faces:",
                           len(cmds.ls(hits, flatten=True)) if hits else 0))
    return hits


def fix_overlaps(nodes=None, settings=None, **overrides):
    """Repair self-overlapping shells only (no packing)."""
    s = make_settings(settings if settings is not None else load_settings(), **overrides)
    if s["fix_self_overlap"] == "off":
        s["fix_self_overlap"] = "unfold_project"
    targets = _targets(nodes, "Fix overlaps")
    require_plugin("Fix overlaps")
    with c.undo_chunk("UVTK Fix Self Overlaps"), _uv_context(list(targets), s["uv_set"]) as set_of:
        shells = collect_shells(OrderedDict((m, w) for m, w in targets.items() if m in set_of), set_of)
        found, fixed, left = fix_self_overlaps(shells, s)
    c.info("Self-overlapping shells: {} found, {} fixed, {} left.".format(found, fixed, left))
    return found, fixed, left


def _log_report(r):
    parts = ["{} mesh(es)".format(r.get("meshes", 0)), "{} shell(s)".format(r.get("shells", 0))]
    if r.get("stacked_shells"):
        parts.append("{} stacked into {} stack(s)".format(r["stacked_shells"], r["stacks"]))
    if r.get("self_overlaps_found"):
        parts.append("self-overlaps {} found / {} fixed".format(r["self_overlaps_found"],
                                                                r["self_overlaps_fixed"]))
    if "overlapping_faces" in r:
        parts.append("overlapping faces after layout: {}".format(r["overlapping_faces"]))
    if "time" in r:
        parts.append("{:.2f}s".format(r["time"]))
    c.info("Layout: " + " | ".join(parts))
