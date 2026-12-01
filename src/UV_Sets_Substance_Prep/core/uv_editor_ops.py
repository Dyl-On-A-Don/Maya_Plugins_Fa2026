"""UV Editor operations with up-front validation.

Each function checks the selection and its settings first and raises
``uv_errors.UVToolError`` (what's wrong + how to fix it) instead of letting
Maya fail with a generic error. Every call is one undo step.

    import UV_Sets_Substance_Prep.core.uv_editor_ops as ops
    ops.cut()                          # cut selected edges
    ops.unfold(iterations=2, pack=False)
    ops.set_texel_density(10.24, map_size=2048)

Settings use the same names as Maya's UV Toolkit / option boxes.
"""
import contextlib
import functools

import maya.cmds as cmds
import maya.mel as mel
import maya.api.OpenMaya as om

from . import _common as c
from .uv_errors import (UVToolError, maya_errors, require, require_plugin, require_range,
                        require_valid_name)

_current = ["UV tool"]  # name of the running action, used by the validators


def _act():
    return _current[0]


def action(name):
    """Decorator: names the action, wraps Maya errors and makes it one undo step."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            previous = _current[0]
            _current[0] = name
            try:
                with maya_errors(name), c.undo_chunk("UVTK " + name):
                    return fn(*args, **kwargs)
            finally:
                _current[0] = previous
        wrapper.action_name = name
        return wrapper
    return deco


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #
_KIND_MASK = {"vertex": 31, "edge": 32, "face": 34, "uv": 35}
_KIND_NAMES = {"vertex": ("vertex", "vertices"), "edge": ("edge", "edges"),
               "face": ("face", "faces"), "uv": ("UV", "UVs")}
_KIND_MODE = {"vertex": "Vertex (F9)", "edge": "Edge (F10)", "face": "Face (F11)",
              "uv": "UV (F12)"}


class Selection(object):
    def __init__(self):
        self.raw = cmds.ls(selection=True, long=True) or []
        self.comps = {k: cmds.filterExpand(self.raw, selectionMask=m, expand=False) or []
                      for k, m in _KIND_MASK.items()}
        objects = cmds.ls(self.raw, objectsOnly=True, long=True) or []
        self.meshes = c.get_meshes(objects)
        comp_items = [x for x in self.raw if "." in x]
        with_comps = set(c.get_meshes(cmds.ls(comp_items, objectsOnly=True, long=True) or []))             if comp_items else set()
        self.objects = [m for m in self.meshes if m not in with_comps]  # whole meshes
        mesh_set = set(self.meshes) | {c.get_shape(m) for m in self.meshes}
        self.other = [o for o in cmds.ls(self.raw, objectsOnly=True, long=True) or []
                      if o not in mesh_set and not cmds.ls(o, dag=True, type="mesh")]

    def kinds(self):
        return [k for k in ("uv", "face", "edge", "vertex") if self.comps[k]]

    def describe(self):
        parts = [_count(len(cmds.ls(v, flatten=True)), k) for k, v in self.comps.items() if v]
        if self.objects:
            parts.append("{} whole mesh(es)".format(len(self.objects)))
        return ", ".join(parts) or "nothing"


def _count(n, kind):
    return "{} {}".format(n, _KIND_NAMES[kind][0 if n == 1 else 1])


def selection_summary():
    """Short text for the UI status line (never raises)."""
    try:
        sel = Selection()
    except Exception:  # noqa
        return "Selection: ?"
    if not sel.raw:
        return "Selection: nothing"
    text = "Selection: " + sel.describe()
    if sel.meshes:
        text += "  |  UV set: {}".format(c.current_uv_set(sel.meshes[0]) or "-")
    return text


def _selection(needs="meshes, faces, edges or UVs"):
    sel = Selection()
    require(sel.raw, _act(), "Nothing is selected.",
            "Select {} in the viewport or UV Editor, then click the button again.".format(needs))
    if not sel.meshes:
        names = ", ".join("{} ({})".format(c.short_name(o), cmds.nodeType(o)) for o in sel.other[:5])
        raise UVToolError(_act(), "The selection contains no polygon meshes: {}.".format(names or "?"),
                          "Select polygon meshes. NURBS / curves / lights have no UVs here; convert "
                          "NURBS with Modify > Convert > NURBS to Polygons first.")
    return sel


def _check_has_uvs(meshes):
    empty = []
    for mesh in meshes:
        if not (cmds.polyEvaluate(mesh, uvcoord=True) or 0):
            empty.append("{} (set '{}')".format(c.short_name(mesh), c.current_uv_set(mesh)))
    require(not empty, _act(), "These meshes have no UVs in their current UV set: {}.".format(
        ", ".join(empty)),
        "Create UVs first with a projection (Projections section > Automatic or Planar), or "
        "switch to a UV set that has UVs (UV Sets section > Set Current).")


def _check_manifold(meshes):
    require_plugin(_act())
    bad = {}
    for mesh in meshes:
        try:
            errors = mel.eval('u3dTopoValid -type "{}"'.format(mesh)) or []
        except RuntimeError:
            errors = []
        if errors:
            bad[c.short_name(mesh)] = len(errors)
    require(not bad, _act(), "Non-manifold / invalid topology on: {}.".format(
        ", ".join("{} ({} components)".format(k, v) for k, v in bad.items())),
        "Unfold3D can't solve non-manifold geometry. Click 'Fix Non-Manifold' in the Selection "
        "section, or run Mesh > Cleanup with 'Nonmanifold geometry' ticked, then try again.")


def _whole(meshes, kind):
    return ["{}.{}[*]".format(m, {"uv": "map", "face": "f", "edge": "e", "vertex": "vtx"}[kind])
            for m in meshes]


def uv_targets(sel=None, check_uvs=True):
    """Selected UVs; other components are converted; whole meshes give all UVs."""
    sel = sel or _selection()
    if check_uvs:
        _check_has_uvs(sel.meshes)
    if sel.comps["uv"]:
        out = list(sel.comps["uv"])
    else:
        comps = sel.comps["face"] + sel.comps["edge"] + sel.comps["vertex"]
        out = cmds.polyListComponentConversion(comps, toUV=True) if comps else []
    out += _whole(sel.objects, "uv")
    require(out, _act(), "The selected components don't map to any UVs.",
            "Select faces, edges or UVs that have UVs in the current UV set.")
    return out


def face_targets(sel=None):
    sel = sel or _selection()
    if sel.comps["face"]:
        out = list(sel.comps["face"])
    else:
        comps = sel.comps["uv"] + sel.comps["edge"] + sel.comps["vertex"]
        out = cmds.polyListComponentConversion(comps, toFace=True) if comps else []
    out += _whole(sel.objects, "face")
    require(out, _act(), "The selected components don't belong to any faces.",
            "Select whole meshes or faces.")
    return out


def edge_targets(sel=None, why="works on edges"):
    sel = sel or _selection("edges")
    if sel.comps["edge"]:
        return list(sel.comps["edge"])
    got = sel.describe()
    raise UVToolError(_act(), "This tool {} but you have {} selected.".format(why, got),
                      "Switch to Edge mode (right-click > Edge, or F10) in the viewport or UV "
                      "Editor, select the edges, then click again.")


def require_kind(sel, kind, minimum=1, why=""):
    items = cmds.ls(sel.comps[kind], flatten=True) or []
    if len(items) >= minimum:
        return items
    raise UVToolError(_act(), "Needs at least {} selected{}; you have {}.".format(
        _count(minimum, kind), " " + why if why else "", sel.describe()),
        "Switch to {} mode, select {} or more, then click again.".format(_KIND_MODE[kind], minimum))


def _edge_is_seam(edge):
    return len(cmds.ls(cmds.polyListComponentConversion(edge, toUV=True), flatten=True)) > 2


def _bbox_center(items):
    (u0, u1), (v0, v1) = cmds.polyEvaluate(items, boundingBoxComponent2d=True)
    return (u0 + u1) * 0.5, (v0 + v1) * 0.5


def uv_shells(uv_comps):
    """Group UV component strings into shells -> list of lists of 'mesh.map[i]'."""
    by_mesh = {}
    for item in cmds.ls(uv_comps, flatten=True, long=True) or []:
        mesh, idx = item.rsplit(".map[", 1)
        by_mesh.setdefault(mesh, []).append(int(idx[:-1]))
    shells = []
    for mesh, indices in by_mesh.items():
        shape = c.get_shape(mesh)
        fn = om.MFnMesh(c.dag_path(shape))
        _, ids = fn.getUvShellsIds(c.current_uv_set(shape))
        groups = {}
        for i in indices:
            groups.setdefault(ids[i], []).append(i)
        shells += [c.component_ranges(mesh, "map", g) for g in groups.values()]
    return shells


@contextlib.contextmanager
def _selected(items):
    """Temporarily select ``items`` (for MEL procs that read the selection)."""
    previous = cmds.ls(selection=True, long=True) or []
    cmds.select(items, replace=True)
    try:
        yield
    finally:
        existing = [p for p in previous if cmds.objExists(p.split(".")[0])]
        cmds.select(existing, replace=True) if existing else cmds.select(clear=True)


def _mel_arg(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "{" + ",".join(_mel_arg(x) for x in v) + "}"
    return '"{}"'.format(str(v).replace("\\", "\\\\").replace('"', '\\"'))


def _mel(proc, *args):
    return mel.eval("{}({})".format(proc, ", ".join(_mel_arg(a) for a in args)))


def _require_shells(uvs, minimum, why):
    shells = uv_shells(uvs)
    require(len(shells) >= minimum, _act(),
            "Needs at least {} UV shells {}; the selection covers {}.".format(minimum, why, len(shells)),
            "Select UVs or faces on {} or more separate shells (or several meshes).".format(minimum))
    return shells


# =========================================================================== #
# Cut & Sew
# =========================================================================== #
@action("Auto Seams")
def auto_seams(split_shells=0.0, cut_pipes=True):
    require_range(_act(), "Split shells", split_shells, 0.0, 1.0)
    require_plugin(_act())
    sel = _selection()
    _check_manifold(sel.meshes)
    with _selected(face_targets(sel)):
        cmds.u3dAutoSeam(splitShells=split_shells, cutPipes=cut_pipes)


@action("Cut UVs")
def cut():
    edges = edge_targets(why="cuts along edges")
    if all(_edge_is_seam(e) for e in cmds.ls(edges, flatten=True)):
        raise UVToolError(_act(), "Every selected edge is already a UV seam.",
                          "Nothing to cut. Select edges inside a shell (not on its border).")
    cmds.polyMapCut(edges)


@action("Sew UVs")
def sew():
    edges = edge_targets(why="sews along edges")
    _check_seams(edges, "sew")
    cmds.polyMapSew(edges)


@action("Move and Sew")
def move_and_sew(limit_piece_size=False, number_faces=10):
    require_range(_act(), "Number of faces", number_faces, 1)
    edges = edge_targets(why="sews along edges")
    _check_seams(edges, "sew")
    cmds.polyMapSewMove(edges, limitPieceSize=limit_piece_size, numberFaces=number_faces)


def _check_seams(edges, verb):
    flat = cmds.ls(edges, flatten=True)
    if not any(_edge_is_seam(e) for e in flat):
        raise UVToolError(_act(), "None of the {} selected edges is a UV seam, so there's nothing "
                          "to {}.".format(len(flat), verb),
                          "Select edges along open UV borders (turn on Display > UV Border Edges "
                          "in the UV Editor to see them).")


@action("Stitch Together")
def stitch_together(smaller_to_larger=True):
    edges = edge_targets(why="stitches shells along shared edges")
    _check_seams(edges, "stitch")
    with _selected(edges):
        _mel("texMultiStitch", 0 if smaller_to_larger else 1)


@action("Split UVs")
def split():
    sel = _selection("UVs")
    uvs = require_kind(sel, "uv", 1, "to split")
    edges = cmds.polyListComponentConversion(uvs, fromUV=True, toEdge=True)
    require(edges, _act(), "The selected UVs have no connected edges.", "Select UVs on a mesh.")
    cmds.polyMapCut(edges)


@action("Create Shell")
def create_shell():
    sel = _selection("faces")
    faces = require_kind(sel, "face", 1, "to turn into a shell")
    border = cmds.polyListComponentConversion(faces, fromFace=True, toEdge=True, border=True)
    require(border, _act(), "The selected faces have no border with the rest of the mesh.",
            "You selected every face; select only the faces that should become a new shell.")
    cmds.polyMapCut(border)


@action("Merge UVs")
def merge(distance=0.001):
    require_range(_act(), "Merge distance", distance, 0.0)
    sel = _selection("UVs")
    require_kind(sel, "uv", 2, "to merge")
    cmds.polyMergeUV(sel.comps["uv"], distance=distance)


# =========================================================================== #
# Unfold / Optimize / Straighten
# =========================================================================== #
@action("Unfold")
def unfold(iterations=1, pack=False, border_intersection=True, triangle_flip=True,
           map_size=1024, room_space=2):
    require_range(_act(), "Iterations", iterations, 0, 100)
    require_range(_act(), "Map size", map_size, 16, 16384)
    require_range(_act(), "Room space", room_space, 0, 1000)
    sel = _selection()
    uvs = uv_targets(sel)
    _check_manifold(sel.meshes)
    cmds.u3dUnfold(uvs, iterations=iterations, pack=pack, borderintersection=border_intersection,
                   triangleflip=triangle_flip, mapsize=map_size, roomspace=room_space)


@action("Optimize")
def optimize(iterations=1, power=100, surface_angle=1.0, border_intersection=True,
             triangle_flip=True, map_size=1024, room_space=2):
    require_range(_act(), "Iterations", iterations, 1, 100)
    require_range(_act(), "Power", power, 1, 100)
    require_range(_act(), "Surface angle", surface_angle, 0.0, 1.0)
    sel = _selection()
    uvs = uv_targets(sel)
    _check_manifold(sel.meshes)
    cmds.u3dOptimize(uvs, iterations=iterations, power=power, surfangle=surface_angle,
                     borderintersection=border_intersection, triangleflip=triangle_flip,
                     mapsize=map_size, roomspace=room_space)


@action("Unfold Along Axis")
def unfold_along(axis="U"):
    require(axis in ("U", "V"), _act(), "Axis '{}' is not U or V.".format(axis), "Pick U or V.")
    uvs = uv_targets()
    cmds.unfold(uvs, iterations=5000, stoppingThreshold=0.001, globalBlend=0, globalMethodBlend=0.5,
                pinUvBorder=False, pinSelected=False, optimizeAxis=2 if axis == "U" else 1,
                useScale=False)


@action("Straighten UVs")
def straighten_uvs(axis="UV", tolerance=30.0):
    require(axis in ("U", "V", "UV"), _act(), "Axis '{}' is invalid.".format(axis), "Pick U, V or UV.")
    require_range(_act(), "Angle tolerance", tolerance, 0.0, 90.0)
    sel = _selection("UVs")
    require_kind(sel, "uv", 2, "along the line to straighten")
    _mel("texStraightenUVs", axis, float(tolerance))


@action("Straighten Shell")
def straighten_shell():
    sel = _selection("UVs")
    require_kind(sel, "uv", 2, "(an edge loop of UVs inside the shell)")
    _mel("texStraightenShell")


@action("Straighten Border")
def straighten_border(curvature=0.0, preserve_length=1.0, blend_original=0.0, gap_tolerance=5):
    require_range(_act(), "Curvature", curvature, -1.0, 1.0)
    require_range(_act(), "Preserve length", preserve_length, 0.0, 1.0)
    require_range(_act(), "Blend original", blend_original, 0.0, 1.0)
    sel = _selection("UVs")
    uvs = require_kind(sel, "uv", 2, "on a shell border")
    cmds.polyStraightenUVBorder(uvs, curvature=curvature, preserveLength=preserve_length,
                                blendOriginal=blend_original, gapTolerance=gap_tolerance)


# =========================================================================== #
# Layout (delegates to uv_layout for the full Unfold3D option set)
# =========================================================================== #
@action("Layout")
def layout(**overrides):
    from . import uv_layout as lay
    require_plugin(_act())
    sel = _selection()
    _check_has_uvs(sel.meshes)
    s = lay.make_settings(lay.load_settings(), **overrides)
    require_range(_act(), "Map size", s["map_size"], 16, 16384)
    require_range(_act(), "Shell padding", s["shell_padding"], 0.0)
    require_range(_act(), "Tile margin", s["tile_margin"], 0.0)
    require_range(_act(), "Rotate step", s["rotate_step"], 0.0, 360.0)
    if s["rotate"]:
        require(s["rotate_min"] < s["rotate_max"], _act(),
                "Rotate min ({}) is not below rotate max ({}).".format(s["rotate_min"], s["rotate_max"]),
                "Set rotate min lower than rotate max (e.g. 0 and 360).")
    if s["uv_set"]:
        missing = [c.short_name(m) for m in sel.meshes if s["uv_set"] not in c.uv_sets(m)]
        require(not missing, _act(), "UV set '{}' doesn't exist on: {}.".format(s["uv_set"], ", ".join(missing)),
                "Clear the UV set field to use each mesh's current set, or create the set first.")
    return lay.layout(settings=s)


# =========================================================================== #
# Projections
# =========================================================================== #
def _new_map_args(create_new_map, uv_set_name, sel):
    if not create_new_map:
        return {}
    require_valid_name(_act(), uv_set_name)
    clash = [c.short_name(m) for m in sel.meshes if uv_set_name in c.uv_sets(m)]
    require(not clash, _act(), "UV set '{}' already exists on: {}.".format(uv_set_name, ", ".join(clash)),
            "Type a different name, or untick 'Create new UV set' to project into the current set.")
    return dict(createNewMap=True, uvSetName=uv_set_name)


@action("Automatic Projection")
def project_automatic(planes=6, optimize_for=1, layout_mode=2, layout_method=0, percentage_space=0.2,
                      scale_mode=1, project_both_directions=False, skip_intersect=False,
                      insert_before_deformers=True, create_new_map=False, uv_set_name="uvSet1"):
    require(planes in (3, 4, 5, 6, 8, 12), _act(), "Planes = {} is not supported.".format(planes),
            "Use 3, 4, 5, 6, 8 or 12 planes.")
    require_range(_act(), "Percentage space", percentage_space, 0.0, 5.0)
    sel = _selection()
    faces = face_targets(sel)
    cmds.polyAutoProjection(faces, planes=planes, optimize=optimize_for, layout=layout_mode,
                            layoutMethod=layout_method, percentageSpace=percentage_space,
                            scaleMode=scale_mode, projectBothDirections=project_both_directions,
                            skipIntersect=skip_intersect, insertBeforeDeformers=insert_before_deformers,
                            worldSpace=True, **_new_map_args(create_new_map, uv_set_name, sel))


_PLANAR_DIRS = {"X": "x", "Y": "y", "Z": "z", "Camera": "c", "Best plane": "b"}


@action("Planar Projection")
def project_planar(direction="Best plane", keep_image_ratio=True, insert_before_deformers=True,
                   create_new_map=False, uv_set_name="uvSet1"):
    require(direction in _PLANAR_DIRS, _act(), "Direction '{}' is unknown.".format(direction),
            "Pick one of: " + ", ".join(_PLANAR_DIRS))
    sel = _selection()
    faces = face_targets(sel)
    kw = _new_map_args(create_new_map, uv_set_name, sel)
    cmds.polyProjection(faces, type="Planar", mapDirection=_PLANAR_DIRS[direction],
                        insertBeforeDeformers=insert_before_deformers,
                        keepImageRatio=keep_image_ratio, **kw)


@action("Cylindrical Projection")
def project_cylindrical(insert_before_deformers=True, create_new_map=False, uv_set_name="uvSet1"):
    sel = _selection()
    cmds.polyProjection(face_targets(sel), type="Cylindrical", insertBeforeDeformers=insert_before_deformers,
                        **_new_map_args(create_new_map, uv_set_name, sel))


@action("Spherical Projection")
def project_spherical(insert_before_deformers=True, create_new_map=False, uv_set_name="uvSet1"):
    sel = _selection()
    cmds.polyProjection(face_targets(sel), type="Spherical", insertBeforeDeformers=insert_before_deformers,
                        **_new_map_args(create_new_map, uv_set_name, sel))


@action("Normal-Based Projection")
def project_normal_based(keep_image_ratio=True, insert_before_deformers=True, create_new_map=False,
                         uv_set_name="uvSet1"):
    sel = _selection()
    new = uv_set_name if create_new_map else ""
    if create_new_map:
        _new_map_args(True, uv_set_name, sel)
    with _selected(face_targets(sel)):
        _mel("texNormalProjection", keep_image_ratio, insert_before_deformers, new)


@action("Contour Stretch Projection")
def project_contour(method=0, smoothness=0.0, reduce_shear=0.0, flip_rails=False,
                    insert_before_deformers=True, create_new_map=False, uv_set_name="uvSet1"):
    require_range(_act(), "Smoothness", smoothness, 0.0, 1.0)
    require_range(_act(), "Reduce shear", reduce_shear, 0.0, 1.0)
    sel = _selection("faces")
    faces = require_kind(sel, "face", 1, "(a four-sided patch of faces)")
    cmds.polyContourProjection(faces, method=method, smoothness0=smoothness, smoothness1=smoothness,
                               smoothness2=smoothness, smoothness3=smoothness, reduceShear=reduce_shear,
                               flipRails=flip_rails, insertBeforeDeformers=insert_before_deformers,
                               **_new_map_args(create_new_map, uv_set_name, sel))


# =========================================================================== #
# Texel density
# =========================================================================== #
@action("Get Texel Density")
def get_texel_density(map_size=2048):
    require_range(_act(), "Map size", map_size, 1, 65536)
    sel = _selection()
    _check_has_uvs(sel.meshes)
    with _selected(face_targets(sel)):
        value = _mel("texGetTexelDensity", int(map_size))
    require(value and value > 0, _act(), "Texel density came back as {}.".format(value),
            "The selected faces have zero UV or 3D area. Select faces with real UVs (not collapsed "
            "to a point) and non-degenerate geometry.")
    return value


@action("Set Texel Density")
def set_texel_density(density=10.24, map_size=2048):
    require_range(_act(), "Texel density", density, 0.0001)
    require_range(_act(), "Map size", map_size, 1, 65536)
    sel = _selection()
    with _selected(uv_targets(sel)):
        _mel("texSetTexelDensity", float(density), int(map_size))


# =========================================================================== #
# Transform
# =========================================================================== #
def _pivot(uvs, pivot):
    if pivot == "Selection center":
        return _bbox_center(uvs)
    if pivot == "UV origin (0,0)":
        return 0.0, 0.0
    if pivot == "Tile center (0.5,0.5)":
        return 0.5, 0.5
    raise UVToolError(_act(), "Pivot '{}' is unknown.".format(pivot),
                      "Pick Selection center, UV origin or Tile center.")


@action("Move UVs")
def move(u=0.0, v=0.0):
    require(u or v, _act(), "Both U and V offsets are 0, so nothing would move.",
            "Enter a non-zero U and/or V offset.")
    cmds.polyEditUV(uv_targets(), uValue=u, vValue=v, relative=True)


@action("Rotate UVs")
def rotate(angle=90.0, pivot="Selection center", each_shell=False):
    require(angle % 360 != 0, _act(), "Angle {} is a full turn, so nothing would change.".format(angle),
            "Enter an angle that isn't a multiple of 360.")
    uvs = uv_targets()
    groups = uv_shells(uvs) if each_shell else [uvs]
    for group in groups:
        pu, pv = _pivot(group, "Selection center" if each_shell else pivot)
        cmds.polyEditUV(group, angle=angle, pivotU=pu, pivotV=pv)


@action("Scale UVs")
def scale(su=1.0, sv=1.0, pivot="Selection center", each_shell=False):
    require(su != 0 and sv != 0, _act(), "A scale of 0 would collapse the UVs to a line.",
            "Use a non-zero scale. To mirror, use Flip instead, or a negative value.")
    require(not (su == 1 and sv == 1), _act(), "Scale is 1 x 1, so nothing would change.",
            "Enter a scale other than 1.")
    uvs = uv_targets()
    groups = uv_shells(uvs) if each_shell else [uvs]
    for group in groups:
        pu, pv = _pivot(group, "Selection center" if each_shell else pivot)
        cmds.polyEditUV(group, scaleU=su, scaleV=sv, pivotU=pu, pivotV=pv)


@action("Flip UVs")
def flip(axis="U", each_shell=True):
    require(axis in ("U", "V"), _act(), "Axis '{}' is not U or V.".format(axis), "Pick U or V.")
    cmds.polyFlipUV(face_targets(), flipType=0 if axis == "U" else 1, local=each_shell)


@action("Normalize")
def normalize(each_shell=False, preserve_aspect=True, center_on_tile=True, direction="Both"):
    dirs = {"Both": 0, "Horizontal (U)": 1, "Vertical (V)": 2}
    require(direction in dirs, _act(), "Direction '{}' is unknown.".format(direction),
            "Pick " + ", ".join(dirs))
    cmds.polyNormalizeUV(face_targets(), normalizeType=1 if each_shell else 0,
                         preserveAspectRatio=preserve_aspect, centerOnTile=center_on_tile,
                         normalizeDirection=dirs[direction])


@action("Unitize")
def unitize():
    cmds.polyForceUV(face_targets(), unitize=True)


# =========================================================================== #
# Align & Snap
# =========================================================================== #
ALIGN_MODES = ["minU", "avgU", "maxU", "minV", "avgV", "maxV", "linear"]
SNAP_MODES = ["topLeft", "top", "topRight", "left", "center", "right",
              "bottomLeft", "bottom", "bottomRight"]


@action("Align")
def align(mode="minU"):
    require(mode in ALIGN_MODES, _act(), "Align mode '{}' is unknown.".format(mode),
            "Pick one of " + ", ".join(ALIGN_MODES))
    sel = _selection("UVs")
    uvs = uv_targets(sel)
    if mode == "linear":
        require_kind(sel, "uv", 3, "(the two end UVs define the line)")
    else:
        require(len(cmds.ls(uvs, flatten=True)) >= 2, _act(), "Only one UV is selected.",
                "Select two or more UVs or shells to align.")
    with _selected(uvs):
        _mel("texAlignShells", mode, [], "")


@action("Snap")
def snap(position="center", min_u=0, max_u=1, min_v=0, max_v=1):
    require(position in SNAP_MODES, _act(), "Snap position '{}' is unknown.".format(position),
            "Pick one of " + ", ".join(SNAP_MODES))
    require(min_u < max_u and min_v < max_v, _act(),
            "The snap range is empty (U {}-{}, V {}-{}).".format(min_u, max_u, min_v, max_v),
            "Make each min lower than its max (default 0 to 1 = the first tile).")
    for var, val in (("polyUVsnapMinU", min_u), ("polyUVsnapMaxU", max_u),
                     ("polyUVsnapMinV", min_v), ("polyUVsnapMaxV", max_v)):
        cmds.optionVar(intValue=(var, int(val)))
    with _selected(uv_targets()):
        _mel("texSnapShells", position)


# =========================================================================== #
# Arrange
# =========================================================================== #
@action("Orient Shells")
def orient_shells():
    with _selected(uv_targets()):
        _mel("texOrientShells")


@action("Orient to Edge")
def orient_to_edge():
    sel = _selection("one edge or two UVs")
    if sel.comps["edge"]:
        items = sel.comps["edge"]
    else:
        items = require_kind(sel, "uv", 2, "(or one edge) to define the direction")
    with _selected(items):
        _mel("texOrientEdge")


@action("Stack Shells")
def stack():
    uvs = uv_targets()
    _require_shells(uvs, 2, "to stack")
    with _selected(uvs):
        _mel("texStackShells", [])


@action("Stack Similar")
def stack_similar(tolerance=0.05):
    require_range(_act(), "Tolerance", tolerance, 0.0, 1.0)
    uvs = uv_targets()
    _require_shells(uvs, 2, "to compare")
    with _selected(uvs):
        cmds.polyUVStackSimilarShells(tolerance=tolerance)


@action("Unstack")
def unstack(flip_reversed=True):
    with _selected(uv_targets()):
        _mel("texUnstackShells", flip_reversed)


@action("Distribute")
def distribute(direction="right", spacing=0.01):
    require(direction in ("up", "down", "left", "right"), _act(),
            "Direction '{}' is unknown.".format(direction), "Pick up, down, left or right.")
    require_range(_act(), "Spacing", spacing, 0.0)
    uvs = uv_targets()
    _require_shells(uvs, 2, "to distribute")
    with _selected(uvs):
        _mel("texDistributeShells", 0, float(spacing), direction, [])


@action("Gather Shells")
def gather():
    with _selected(uv_targets()):
        _mel("texGatherShells")


@action("Randomize Shells")
def randomize(translate_u=True, translate_v=True, translate=0.1, rotate_cw=True, rotate_ccw=True,
              rotate_value=15.0, scale_up=False, scale_down=False, scale_value=0.1):
    require(any((translate_u, translate_v, rotate_cw, rotate_ccw, scale_up, scale_down)), _act(),
            "Every randomize option is off, so nothing would change.",
            "Tick at least one of Translate U/V, Rotate CW/CCW or Scale up/down.")
    with _selected(uv_targets()):
        _mel("texRandomizeShells", translate_u, translate_v, float(translate), rotate_cw, rotate_ccw,
             float(rotate_value), scale_up, scale_down, float(scale_value))


# =========================================================================== #
# Selection
# =========================================================================== #
@action("Select Shell")
def select_shell(border_only=False):
    sel = _selection("a UV, face, edge or vertex")
    comps = sel.comps["uv"] + sel.comps["face"] + sel.comps["edge"] + sel.comps["vertex"]
    require(comps, _act(), "Only whole objects are selected; this tool grows a component selection.",
            "Select at least one UV or face on the shell(s) you want, then click again.")
    cmds.select(cmds.polyListComponentConversion(comps, toUV=True), replace=True)
    mel.eval("polySelectBorderShell {}".format(1 if border_only else 0))
    return len(cmds.ls(selection=True, flatten=True))


@action("Select Overlapping")
def select_overlapping():
    faces = face_targets()
    hits = cmds.polyUVOverlap(faces, overlappingComponents=True) or []
    cmds.select(hits, replace=True) if hits else cmds.select(faces, replace=True)
    return len(cmds.ls(hits, flatten=True))


@action("Select Reversed")
def select_reversed():
    sel = _selection()
    _check_has_uvs(sel.meshes)
    hits = []
    for mesh in sel.meshes:
        fn = om.MFnMesh(c.dag_path(c.get_shape(mesh)))
        uv_set = fn.currentUVSetName()
        bad = []
        for f in range(fn.numPolygons):
            try:
                n = fn.polygonVertexCount(f)
                pts = [fn.getPolygonUV(f, k, uv_set) for k in range(n)]
            except RuntimeError:
                continue  # face without UVs
            area = sum(pts[k][0] * pts[(k + 1) % n][1] - pts[(k + 1) % n][0] * pts[k][1] for k in range(n))
            if area < 0:
                bad.append(f)
        hits += c.component_ranges(mesh, "f", bad)
    cmds.select(hits, replace=True) if hits else None
    return len(cmds.ls(hits, flatten=True))


@action("Convert Selection")
def convert_selection(to="uv"):
    flags = {"uv": "toUV", "face": "toFace", "edge": "toEdge", "vertex": "toVertex"}
    require(to in flags, _act(), "Target '{}' is unknown.".format(to), "Pick uv, face, edge or vertex.")
    sel = _selection()
    items = sel.comps["uv"] + sel.comps["face"] + sel.comps["edge"] + sel.comps["vertex"]
    items += _whole(sel.objects, "face")
    out = cmds.polyListComponentConversion(items, **{flags[to]: True}) or []
    cmds.select(out, replace=True)
    return len(cmds.ls(out, flatten=True))


@action("Fix Non-Manifold")
def fix_non_manifold():
    from . import uv_layout as lay
    require_plugin(_act())
    sel = _selection("meshes")
    return lay._fix_topology(sel.meshes)


# =========================================================================== #
# Pin
# =========================================================================== #
@action("Pin UVs")
def pin():
    cmds.polyPinUV(uv_targets(), value=1.0)


@action("Unpin UVs")
def unpin():
    cmds.polyPinUV(uv_targets(), operation=1)


@action("Unpin All")
def unpin_all():
    sel = _selection("meshes")
    cmds.polyPinUV(_whole(sel.meshes, "uv"), operation=1)


# =========================================================================== #
# UV sets
# =========================================================================== #
def list_uv_sets():
    sel = Selection()
    return c.uv_sets(sel.meshes[0]) if sel.meshes else []


def _set_on_all(sel, name, verb):
    missing = [c.short_name(m) for m in sel.meshes if name not in c.uv_sets(m)]
    require(not missing, _act(), "UV set '{}' doesn't exist on: {}.".format(name, ", ".join(missing)),
            "Pick a set that exists on every selected mesh, or select only meshes that have '{}' "
            "before you {} it.".format(name, verb))


@action("Create UV Set")
def create_uv_set(name="uvSet1"):
    require_valid_name(_act(), name)
    sel = _selection("meshes")
    clash = [c.short_name(m) for m in sel.meshes if name in c.uv_sets(m)]
    require(not clash, _act(), "UV set '{}' already exists on: {}.".format(name, ", ".join(clash)),
            "Choose a new name.")
    for m in sel.meshes:
        cmds.polyUVSet(m, create=True, uvSet=name)


@action("Copy UV Set")
def copy_uv_set(source="map1", target="uvSet1"):
    require_valid_name(_act(), target, "target UV set name")
    require(source != target, _act(), "Source and target are both '{}'.".format(source),
            "Pick a different target name.")
    sel = _selection("meshes")
    _set_on_all(sel, source, "copy")
    for m in sel.meshes:
        cmds.polyCopyUV(m, uvSetNameInput=source, uvSetName=target, createNewMap=target not in c.uv_sets(m))


@action("Rename UV Set")
def rename_uv_set(old="uvSet1", new="uvSet2"):
    require_valid_name(_act(), new, "new UV set name")
    require(old != new, _act(), "The new name is the same as the old one.", "Type a different name.")
    sel = _selection("meshes")
    _set_on_all(sel, old, "rename")
    clash = [c.short_name(m) for m in sel.meshes if new in c.uv_sets(m)]
    require(not clash, _act(), "'{}' already exists on: {}.".format(new, ", ".join(clash)),
            "Delete that set first or choose another name.")
    for m in sel.meshes:
        cmds.polyUVSet(m, rename=True, uvSet=old, newUVSet=new)


@action("Delete UV Set")
def delete_uv_set(name="uvSet1"):
    sel = _selection("meshes")
    _set_on_all(sel, name, "delete")
    only = [c.short_name(m) for m in sel.meshes if len(c.uv_sets(m)) < 2]
    require(not only, _act(), "'{}' is the only UV set on: {}.".format(name, ", ".join(only)),
            "A mesh must keep at least one UV set. Create or copy another set first.")
    first = [c.short_name(m) for m in sel.meshes if c.uv_sets(m)[0] == name]
    require(not first, _act(), "'{}' is the default (first) UV set on: {}; Maya won't delete it.".format(
        name, ", ".join(first)),
        "Copy its UVs into another set and keep this one, or rename it instead.")
    for m in sel.meshes:
        cmds.polyUVSet(m, delete=True, uvSet=name)


@action("Set Current UV Set")
def set_current_uv_set(name="map1"):
    sel = _selection("meshes")
    _set_on_all(sel, name, "switch to")
    for m in sel.meshes:
        cmds.polyUVSet(m, currentUVSet=True, uvSet=name)


# =========================================================================== #
# UV Editor display
# =========================================================================== #
def uv_editor(open_if_closed=False):
    panels = cmds.getPanel(scriptType="polyTexturePlacementPanel") or []
    visible = set(cmds.getPanel(visiblePanels=True) or [])
    for p in panels:
        if p in visible and cmds.textureWindow(p, exists=True):
            return p
    if open_if_closed:
        mel.eval("TextureViewWindow")
        return uv_editor(False)
    raise UVToolError("UV Editor display", "The UV Editor isn't open.",
                      "Click 'Open UV Editor' at the top of this window "
                      "(or Windows > Modeling Editors > UV Editor), then try again.")


def set_display(**flags):
    """Edit textureWindow display flags, e.g. set_display(displayCheckered=True)."""
    editor = uv_editor()
    with maya_errors("UV Editor display"):
        cmds.textureWindow(editor, edit=True, **flags)


def get_display(flag):
    editor = uv_editor()
    return cmds.textureWindow(editor, query=True, **{flag: True})
