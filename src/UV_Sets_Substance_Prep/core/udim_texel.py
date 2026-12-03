"""Per-UDIM tile resolution: raise texel density by giving tiles more pixels.

Texel density = sqrt(UV area / 3D area) * texture resolution.

Maya's Set Texel Density changes the first factor (it scales the UV shells),
and scaling the object changes the 3D area. This module changes the last
factor *per UDIM tile*: every tile can have its own texture resolution
(Substance Painter, Mari and most renderers support mixed tile resolutions),
so a tile's density goes up without touching its UVs or the geometry, and
without stealing UV space from the other shells.

    import UV_Sets_Substance_Prep.core.udim_texel as ut
    ut.set_tile_resolution(1002, 4096)           # tile 1002 is now a 4K tile
    ut.measure_tiles(default=2048)               # per-tile density report
    ut.fit_resolutions(target=20.48)             # pick each tile's resolution for a density
    ut.boost(factor=2)                           # selected shells -> free tile at 2x resolution
    ut.export_manifest("C:/tmp/tiles.json")      # hand the tile list to texturing

Tile resolutions are stored in the scene (network node ``uvtkTileResolutions``)
so they are saved with the file. Tiles without an entry use the default map
size. Every failure raises ``UVToolError``.
"""
import json
import math
import os
from collections import OrderedDict

import numpy as np
import maya.cmds as cmds
import maya.api.OpenMaya as om

from . import _common as c
from . import uv_layout as lay
from .uv_editor_ops import _act, action
from .uv_errors import UVToolError, require, require_range

STATE_NODE = "uvtkTileResolutions"
RESOLUTIONS = (256, 512, 1024, 2048, 4096, 8192, 16384)
MIN_RES, MAX_RES = RESOLUTIONS[0], RESOLUTIONS[-1]
_EDGE = 1e-6  # UVs sitting exactly on a tile border don't count as crossing it


# --------------------------------------------------------------------------- #
# Tiles
# --------------------------------------------------------------------------- #
def tile_of(u, v):
    """UDIM number of the tile containing (u, v), or None outside the UDIM range."""
    iu, iv = int(math.floor(u)), int(math.floor(v))
    if not (0 <= iu <= 9 and iv >= 0):
        return None
    return 1001 + iu + 10 * iv


def tile_origin(tile):
    return lay.udim_offset(tile)


def _check_tile(tile):
    require(isinstance(tile, int) and tile >= 1001 and (tile - 1001) % 10 <= 9, _act(),
            "'{}' is not a UDIM tile number.".format(tile),
            "Use a number like 1001 (first tile), 1002 (next to the right) or 1011 (above 1001).")


def _check_res(res, label="Resolution"):
    require(res in RESOLUTIONS, _act(),
            "{} {} is not a supported tile size.".format(label, res),
            "Pick one of: {}.".format(", ".join(str(r) for r in RESOLUTIONS)))


def _pow2_at_least(value):
    for r in RESOLUTIONS:
        if r >= value - 1e-6:
            return r
    return None


# --------------------------------------------------------------------------- #
# Stored resolutions
# --------------------------------------------------------------------------- #
def load_resolutions():
    """{tile: resolution} overrides stored in the scene."""
    data = c.load_state(STATE_NODE) or {}
    out = {}
    for k, v in data.items():
        try:
            out[int(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _save(res):
    c.save_state(STATE_NODE, {str(k): int(v) for k, v in sorted(res.items())})


def resolution_of(tile, default, overrides=None):
    overrides = load_resolutions() if overrides is None else overrides
    return overrides.get(tile, int(default))


@action("Set Tile Resolution")
def set_tile_resolution(tile, resolution):
    """Give ``tile`` its own resolution. ``resolution`` None/0 = back to the default."""
    tile = int(tile)
    _check_tile(tile)
    res = load_resolutions()
    if not resolution:
        res.pop(tile, None)
    else:
        _check_res(int(resolution))
        res[tile] = int(resolution)
    _save(res)
    return "{} -> {}".format(tile, resolution or "default")


@action("Clear Tile Resolutions")
def clear_tile_resolutions():
    require(load_resolutions(), _act(), "No tile has its own resolution yet.",
            "Nothing to clear. Set a tile's resolution in the table first.")
    c.delete_state(STATE_NODE)


# --------------------------------------------------------------------------- #
# Measuring
#
# Everything is computed per mesh with numpy in one pass (no per-shell Python
# objects holding geometry), so scanning a whole scene stays light.
# --------------------------------------------------------------------------- #
class _MeshUVs(object):
    """UV positions and per-UV shell ids of one mesh / UV set."""

    def __init__(self, mesh, uv_set, P, sid):
        self.mesh, self.uv_set, self.P, self.sid = mesh, uv_set, P, sid


class _Shell(object):
    __slots__ = ("data", "id", "area", "world_area", "lo", "hi", "udim", "crosses")

    def __init__(self, data, sid, area, world_area, lo, hi):
        self.data, self.id = data, sid
        self.area, self.world_area = float(area), float(world_area)
        self.lo, self.hi = lo, hi
        self.udim = tile_of(*((lo + hi) * 0.5))
        self.crosses = tile_of(*(lo + _EDGE)) != tile_of(*(hi - _EDGE))

    @property
    def mesh(self):
        return self.data.mesh

    @property
    def center(self):
        return (self.lo + self.hi) * 0.5


def _face_world_areas(fn):
    """3D area of every face (world space), vectorised from the triangulation."""
    pts = np.array(fn.getFloatPoints(om.MSpace.kWorld), dtype=np.float64)[:, :3]
    tri_counts, tri_verts = fn.getTriangles()
    tri_counts = np.array(tri_counts, dtype=np.int64)
    if not len(tri_verts):
        return np.zeros(len(tri_counts))
    T = pts[np.array(tri_verts, dtype=np.int64).reshape(-1, 3)]
    a = 0.5 * np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    return np.bincount(np.repeat(np.arange(len(tri_counts)), tri_counts), weights=a,
                       minlength=len(tri_counts))


def _uv_shell_ids(n_uvs, a, b):
    """Shell id per UV: connected components of the face edges (a[i], b[i]).

    Same result as MFnMesh.getUvShellsIds, which gets very slow with tens of
    thousands of shells. Vectorised label propagation with pointer jumping.
    """
    label = np.arange(n_uvs, dtype=np.int64)
    while True:
        la, lb = label[a], label[b]
        lo = np.minimum(la, lb)
        before = label.copy()
        np.minimum.at(label, la, lo)      # hook the larger root onto the smaller
        np.minimum.at(label, lb, lo)
        while True:                        # pointer jumping: compress to roots
            nxt = label[label]
            if np.array_equal(nxt, label):
                break
            label = nxt
        if np.array_equal(label, before):
            break
    roots, sid = np.unique(label, return_inverse=True)
    return len(roots), sid.astype(np.int64).ravel()


def _mesh_shells(mesh, uv_set, want):
    """Shells of one mesh. want: None = all, else {'uv': ids, 'face': ids}."""
    fn = om.MFnMesh(c.dag_path(c.get_shape(mesh)))
    counts, ids = fn.getAssignedUVs(uv_set)
    counts = np.array(counts, dtype=np.int64)
    ids = np.array(ids, dtype=np.int64)
    if not len(ids):
        return []
    u, v = fn.getUVs(uv_set)
    P = np.column_stack((np.array(u, dtype=np.float64), np.array(v, dtype=np.float64)))

    start = np.cumsum(counts) - counts
    face_c = np.repeat(np.arange(len(counts)), counts)
    nxt = np.arange(len(ids)) + 1
    wrap = nxt == (start + counts)[face_c]
    nxt[wrap] = start[face_c][wrap]
    n_shells, sid = _uv_shell_ids(len(P), ids, ids[nxt])
    data = _MeshUVs(mesh, uv_set, P, sid)

    # UV area per face (shoelace) and the shell each face belongs to
    A, B = P[ids], P[ids[nxt]]
    face_uv = 0.5 * np.abs(np.bincount(face_c, weights=A[:, 0] * B[:, 1] - B[:, 0] * A[:, 1],
                                       minlength=len(counts)))
    has = np.flatnonzero(counts > 0)
    face_shell = sid[ids[start[has]]]
    world = _face_world_areas(fn)[has]
    uv_area = np.bincount(face_shell, weights=face_uv[has], minlength=n_shells)
    w_area = np.bincount(face_shell, weights=world, minlength=n_shells)
    used = np.unique(ids)
    lo = np.full((n_shells, 2), np.inf)
    hi = np.full((n_shells, 2), -np.inf)
    np.minimum.at(lo, sid[used], P[used])
    np.maximum.at(hi, sid[used], P[used])

    if want is None:
        wanted = np.unique(face_shell).tolist()
    else:
        picked = set()
        if want["uv"]:
            uv_ids = np.array(sorted(want["uv"]), dtype=np.int64)
            picked.update(sid[uv_ids[uv_ids < len(sid)]].tolist())
        if want["face"]:
            picked.update(face_shell[np.isin(has, sorted(want["face"]))].tolist())
        with_faces = set(np.unique(face_shell).tolist())
        wanted = sorted(x for x in picked if x in with_faces)
    return [_Shell(data, int(k), uv_area[k], w_area[k], lo[k], hi[k]) for k in wanted]


def _scene_meshes():
    """Every mesh in the scene, whatever is selected."""
    return c.get_meshes([], all_if_empty=True)


def _shells(nodes=None, whole_scene_if_empty=False):
    """Shells of the selection (or ``nodes``), each with area, world_area, udim, crosses."""
    if nodes is None:
        nodes = cmds.ls(selection=True, long=True) or []
    if not nodes and whole_scene_if_empty:
        nodes = _scene_meshes()
    targets = lay.resolve_selection(nodes)
    require(targets, _act(), "Nothing usable is selected.", "Select meshes, faces or UVs first.")
    shells = []
    for mesh, want in targets.items():
        uv_set = c.current_uv_set(mesh)
        if uv_set:
            shells += _mesh_shells(mesh, uv_set, want)
    require(shells, _act(), "No UV shells were found in the selection.",
            "Make sure the meshes have UVs in their current UV set; create some with a projection first.")
    return shells


def _density_1px(uv_area, world_area):
    return math.sqrt(uv_area / world_area) if uv_area > 0 and world_area > 0 else 0.0


def _require_udim(shells):
    outside = [sh for sh in shells if sh.udim is None]
    require(not outside, _act(),
            "{} shell(s) sit outside the UDIM range (U 0-10, V 0 and up).".format(len(outside)),
            "Move those shells into a UDIM tile (Layout, or Transform > Move), then try again.")


@action("Measure Tiles")
def measure_tiles(default=2048, nodes=None):
    """Per-tile report for the selection (whole scene if nothing is selected).

    Returns OrderedDict tile -> dict(resolution, override, shells, density,
    min, max, fill, crossing). Tiles with an override but no shells are listed
    with shells=0 so they can be cleared.
    """
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    overrides = load_resolutions()
    shells = _shells(nodes, whole_scene_if_empty=True)
    per = OrderedDict()
    for sh in shells:
        if sh.udim is not None:
            per.setdefault(sh.udim, []).append(sh)
    out = OrderedDict()
    for tile in sorted(set(per) | set(overrides)):
        group = per.get(tile, [])
        res = overrides.get(tile, int(default))
        uv = sum(s.area for s in group)
        world = sum(s.world_area for s in group)
        each = [_density_1px(s.area, s.world_area) * res for s in group if s.world_area > 0]
        out[tile] = dict(resolution=res, override=tile in overrides, shells=len(group),
                         density=_density_1px(uv, world) * res,
                         min=min(each) if each else 0.0, max=max(each) if each else 0.0,
                         fill=uv, crossing=sum(1 for s in group if s.crosses))
    return out


@action("Get Tile-Aware Density")
def get_density(default=2048):
    """Area-weighted density of the selection, each shell at its own tile's resolution."""
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    overrides = load_resolutions()
    shells = _shells()
    _require_udim(shells)
    # sum(px^2) / sum(world): pixels covered, divided by surface
    px2 = sum(s.area * resolution_of(s.udim, default, overrides) ** 2 for s in shells)
    world = sum(s.world_area for s in shells)
    require(px2 > 0 and world > 0, _act(), "The selection has zero UV or 3D area.",
            "Select faces with real UVs (not collapsed to a point) and non-degenerate geometry.")
    return math.sqrt(px2 / world)


# --------------------------------------------------------------------------- #
# Writing UVs: one setAttr per mesh
#
# Calling polyEditUV once per shell makes Maya keep undo data on every call; on
# dense meshes with many shells that grows until Maya runs out of memory and
# crashes. Instead the new positions are computed with numpy and written in a
# single setAttr per mesh, which Maya undoes as one step:
#   * no history  -> the shape's own UV points (absolute values)
#   * history     -> the polyTweakUV node right above the shape (offsets);
#                    polyEditUV creates/reuses that node, we fill it in one go
# Writing old + (target - current) is correct for both.
# --------------------------------------------------------------------------- #
def _uv_set_index(shape, uv_set):
    for i in cmds.getAttr(shape + ".uvSet", multiIndices=True) or []:
        if cmds.getAttr("{}.uvSet[{}].uvSetName".format(shape, i)) == uv_set:
            return i
    return None


def _nearest_tweak(shape, uv_set):
    """Closest polyTweakUV for ``uv_set`` upstream of the shape (deformers in between are fine)."""
    for node in cmds.listHistory(shape) or []:
        if cmds.nodeType(node) == "polyTweakUV" and cmds.getAttr(node + ".uvSetName") == uv_set:
            return node
    return None


def _add_tweak(mesh, uv_set, any_uv):
    """Zero move: makes Maya add (or pick) its UV tweak node for this set."""
    with c.active_uv_set([mesh], uv_set):
        cmds.polyEditUV("{}.map[{}]".format(mesh, any_uv), uValue=0.0, vValue=0.0, relative=True)


def _set_plug(fn, uv_set, plug, old, delta, target, i0, i1):
    """old + delta -> plug; returns the largest error read back (restores on failure)."""
    cmds.setAttr(plug, *(old + delta[i0:i1 + 1]).ravel().tolist())
    u, v = fn.getUVs(uv_set)
    err = float(np.abs(np.column_stack((u, v))[i0:i1 + 1] - target[i0:i1 + 1]).max())
    if err > 1e-4:
        cmds.setAttr(plug, *old.ravel().tolist())
    return err


def _read_plug(mesh, plug, i0, i1):
    old = np.array(cmds.getAttr(plug), dtype=np.float64).reshape(-1, 2)
    require(len(old) == i1 - i0 + 1, _act(), "Couldn't read the UVs of {}.".format(c.short_name(mesh)),
            "Delete the mesh's non-deformer history (Edit > Delete by Type > Non-Deformer History) "
            "and try again.")
    return old


def _write_uvs(data, target):
    """Set every UV of ``data`` to ``target`` (N x 2) in one undoable setAttr."""
    mesh, uv_set = data.mesh, data.uv_set
    shape = c.get_shape(mesh)
    fn = om.MFnMesh(c.dag_path(shape))
    u, v = fn.getUVs(uv_set)
    delta = target - np.column_stack((u, v))
    changed = np.flatnonzero(np.abs(delta).max(1) > 1e-12)
    if not len(changed):
        return 0
    i0, i1 = int(changed[0]), int(changed[-1])
    rng = "[{}:{}]".format(i0, i1)

    if not cmds.listConnections(shape + ".inMesh", source=True, destination=False):
        k = _uv_set_index(shape, uv_set)
        require(k is not None, _act(), "UV set '{}' wasn't found on {}.".format(uv_set, c.short_name(mesh)),
                "Pick an existing UV set in the UV Sets section.")
        plug = "{}.uvSet[{}].uvSetPoints{}".format(shape, k, rng)
        err = _set_plug(fn, uv_set, plug, _read_plug(mesh, plug, i0, i1), delta, target, i0, i1)
    else:
        node = _nearest_tweak(shape, uv_set)
        err = None
        if node:
            plug = node + ".uvTweak" + rng
            err = _set_plug(fn, uv_set, plug, _read_plug(mesh, plug, i0, i1), delta, target, i0, i1)
        if err is None or err > 1e-4:  # no tweak node yet, or one that a later node overrides
            _add_tweak(mesh, uv_set, i0)
            fresh = _nearest_tweak(shape, uv_set)
            require(fresh is not None, _act(),
                    "Couldn't find where Maya stores UV edits on {}.".format(c.short_name(mesh)),
                    "Delete the mesh's non-deformer history (Edit > Delete by Type > Non-Deformer "
                    "History) and try again.")
            plug = fresh + ".uvTweak" + rng
            err = _set_plug(fn, uv_set, plug, _read_plug(mesh, plug, i0, i1), delta, target, i0, i1)
    if err > 1e-4:
        raise UVToolError(_act(), "Maya didn't apply the UV change to {} (off by {:.4f}).".format(
            c.short_name(mesh), err),
            "Something in the mesh history overrides UV edits. Delete non-deformer history "
            "(Edit > Delete by Type > Non-Deformer History) and try again.")
    return len(changed)


def _apply(shells, per_shell):
    """per_shell(shell) -> (scale, (du, dv)), scale about the shell's bbox center.
    Everything is applied with one write per mesh."""
    by_mesh = OrderedDict()
    for sh in shells:
        by_mesh.setdefault(id(sh.data), (sh.data, []))[1].append(sh)
    for data, group in by_mesh.values():
        n = int(data.sid.max()) + 1
        k = np.ones(n)
        piv = np.zeros((n, 2))
        off = np.zeros((n, 2))
        hit = np.zeros(n, dtype=bool)
        for sh in group:
            scale, move = per_shell(sh)
            k[sh.id], piv[sh.id], off[sh.id], hit[sh.id] = scale, sh.center, move, True
        sel = (data.sid >= 0) & hit[np.maximum(data.sid, 0)]
        s = data.sid[sel]
        target = data.P.copy()
        target[sel] = (data.P[sel] - piv[s]) * k[s][:, None] + piv[s] + off[s]
        _write_uvs(data, target)


@action("Set Tile-Aware Density")
def set_density(density=10.24, default=2048):
    """Scale each selected shell so it hits ``density`` at the resolution of the
    tile it sits in. A shell in a 4K tile ends up half the UV size of the same
    shell in a 2K tile."""
    require_range(_act(), "Texel density", density, 0.0001)
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    overrides = load_resolutions()
    shells = _shells()
    _require_udim(shells)
    flat = [s for s in shells if _density_1px(s.area, s.world_area) <= 0]
    require(not flat, _act(), "{} shell(s) have zero UV or 3D area.".format(len(flat)),
            "Unfold or re-project collapsed shells first.")
    scales = {}
    crossing = 0
    for sh in shells:
        k = density / (_density_1px(sh.area, sh.world_area) * resolution_of(sh.udim, default, overrides))
        scales[id(sh)] = k
        half = (sh.hi - sh.lo) * 0.5 * k
        crossing += tile_of(*(sh.center - half + _EDGE)) != tile_of(*(sh.center + half - _EDGE))
    _apply(shells, lambda sh: (scales[id(sh)], (0.0, 0.0)))
    msg = "{} shells".format(len(shells))
    if crossing:
        msg += "; {} now cross a tile border - run Layout with 'Pack each UDIM tile in place'".format(crossing)
    return msg


# --------------------------------------------------------------------------- #
# Raising density through tile resolution (UVs and geometry untouched)
# --------------------------------------------------------------------------- #
@action("Fit Tile Resolutions")
def fit_resolutions(target=10.24, default=2048, use="average", max_res=8192):
    """Give every tile in the selection the smallest resolution that reaches
    ``target`` density. use='average' (area-weighted) or 'lowest' (every shell
    reaches it). UVs are not moved or scaled. Returns {tile: (old, new)}."""
    require_range(_act(), "Target density", target, 0.0001)
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    _check_res(int(max_res), "Max resolution")
    require(use in ("average", "lowest"), _act(), "Mode '{}' is unknown.".format(use),
            "Use 'average' or 'lowest'.")
    overrides = load_resolutions()
    shells = _shells()
    _require_udim(shells)
    per = OrderedDict()
    for sh in shells:
        per.setdefault(sh.udim, []).append(sh)
    changes, capped = OrderedDict(), []
    for tile, group in sorted(per.items()):
        if use == "lowest":
            d1 = min(_density_1px(s.area, s.world_area) for s in group)
        else:
            d1 = _density_1px(sum(s.area for s in group), sum(s.world_area for s in group))
        require(d1 > 0, _act(), "Tile {} has shells with zero UV or 3D area.".format(tile),
                "Unfold or re-project collapsed shells in that tile first.")
        new = _pow2_at_least(target / d1)
        if new is None or new > max_res:
            capped.append(tile)
            new = int(max_res)
        new = max(new, MIN_RES)
        old = overrides.get(tile, int(default))
        overrides[tile] = new
        changes[tile] = (old, new)
    _save(overrides)
    msg = ", ".join("{}: {}->{}".format(t, o, n) for t, (o, n) in changes.items())
    if capped:
        msg += " | capped at {} (still under target): {}. Use Boost to spread those shells over " \
               "more tiles, or Set Tile-Aware Density.".format(max_res, ", ".join(map(str, capped)))
    return msg


def _tiles_touched(shells):
    """Every UDIM tile the shells' bounding boxes overlap."""
    used = set()
    for sh in shells:
        lo, hi = sh.lo + _EDGE, sh.hi - _EDGE
        if not (np.all(np.isfinite(lo)) and np.all(np.isfinite(hi))):
            continue
        lo, hi = np.maximum(lo, 0.0), np.minimum(hi, (10.0, 1000.0))  # UDIM range only
        for iu in range(int(math.floor(lo[0])), int(math.floor(hi[0])) + 1):
            for iv in range(int(math.floor(lo[1])), int(math.floor(hi[1])) + 1):
                if 0 <= iu <= 9 and iv >= 0:
                    used.add(1001 + iu + 10 * iv)
    return used


def _free_tile(taken, after):
    tile = after + 1
    while tile in taken:
        tile += 1
    return tile


@action("Boost Density")
def boost(factor=2, default=2048, target_tile=0):
    """Double (or 4x) the density of the selected shells without scaling them.

    The selected shells of each tile move, as a block and keeping their exact
    layout, into an empty tile whose resolution is ``factor`` times the source
    tile's. If every shell of a tile is selected, nothing moves: the tile's own
    resolution goes up. target_tile 0 = next free tile.
    """
    require(factor in (2, 4), _act(), "Boost factor {} isn't supported.".format(factor),
            "Pick 2x or 4x (the tile resolution has to stay a power of two).")
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    overrides = load_resolutions()
    picked = _shells()
    _require_udim(picked)
    crossing = [s for s in picked if s.crosses]
    require(not crossing, _act(), "{} selected shell(s) cross a tile border.".format(len(crossing)),
            "Move those shells fully inside one tile first (Layout with 'Pack each UDIM tile in place').")

    groups = OrderedDict()
    for sh in picked:
        groups.setdefault(sh.udim, []).append(sh)
    if target_tile:
        _check_tile(int(target_tile))
        require(len(groups) == 1, _act(),
                "The selection comes from {} tiles but only one target tile is set.".format(len(groups)),
                "Set the target tile to 0 (next free tile), or select shells from a single tile.")

    # How many shells each tile holds in the whole scene, to spot "whole tile selected".
    everything = _shells(_scene_meshes())
    total = {}
    for sh in everything:
        total[sh.udim] = total.get(sh.udim, 0) + 1
    occupied = _tiles_touched(everything)
    taken = occupied | set(overrides)

    report, moves = [], {}
    last = max(taken | {1000})
    for src, group in groups.items():
        old = overrides.get(src, int(default))
        new = old * factor
        require(new <= MAX_RES, _act(),
                "Tile {} is already {}, so {}x would be {} (max {}).".format(src, old, factor, new, MAX_RES),
                "Use a smaller factor, or Set Tile-Aware Density to give these shells more UV space instead.")
        if len(group) == total.get(src, 0) and not target_tile:
            overrides[src] = new
            report.append("{}: whole tile, {}->{}".format(src, old, new))
            continue
        if target_tile:
            dest = int(target_tile)
            require(dest not in occupied, _act(), "Tile {} already has UVs in it.".format(dest),
                    "Pick an empty tile, or set the target tile to 0 to use the next free one.")
        else:
            dest = _free_tile(taken, last)
        taken.add(dest)
        last = max(last, dest)
        (su, sv), (du, dv) = tile_origin(src), tile_origin(dest)
        for sh in group:
            moves[id(sh)] = (float(du - su), float(dv - sv))
        overrides[dest] = new
        report.append("{} shell(s) {}->{} at {}".format(len(group), src, dest, new))
    moved = [sh for sh in picked if id(sh) in moves]
    if moved:
        _apply(moved, lambda sh: (1.0, moves[id(sh)]))
    _save(overrides)
    return "; ".join(report)


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
@action("Export Tile Resolutions")
def export_manifest(path="", default=2048):
    """Write {tile: resolution} (+ measured density) as JSON for the texturing app.
    path "" = next to the scene file as <scene>_udim_tiles.json."""
    require_range(_act(), "Default map size", default, MIN_RES, MAX_RES)
    if not path:
        scene = cmds.file(query=True, sceneName=True)
        require(scene, _act(), "The scene hasn't been saved, so there's no folder to write to.",
                "Save the scene first, or pick a file path.")
        path = os.path.splitext(scene)[0] + "_udim_tiles.json"
    tiles = measure_tiles(default, nodes=_scene_meshes())
    data = OrderedDict([
        ("default_resolution", int(default)),
        ("tiles", OrderedDict((str(t), OrderedDict([
            ("resolution", d["resolution"]), ("shells", d["shells"]),
            ("texel_density", round(d["density"], 4))])) for t, d in tiles.items())),
    ])
    try:
        with open(path, "w") as fh:
            json.dump(data, fh, indent=2)
    except (IOError, OSError) as exc:
        raise UVToolError(_act(), "Couldn't write '{}'.".format(path),
                          "Check the folder exists and the file isn't read-only.", str(exc))
    return path
