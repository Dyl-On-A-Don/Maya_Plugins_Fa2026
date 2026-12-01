"""Shared helpers for the UV & Texturing toolkit.

Covers selection handling, UV-set queries, undo chunks, persistent scene state
(stored as JSON on network nodes so it survives save/reload), shading
assignment capture/restore.
"""
import contextlib
import json
import re

import maya.cmds as cmds
import maya.api.OpenMaya as om

LOG_PREFIX = "[UV Tools]"
STATE_ATTR = "uvtkData"


# --------------------------------------------------------------------------- #
# Logging / undo
# --------------------------------------------------------------------------- #
def info(msg):
    print("{} {}".format(LOG_PREFIX, msg))


def warn(msg):
    cmds.warning("{} {}".format(LOG_PREFIX, msg))


@contextlib.contextmanager
def undo_chunk(name="UVToolkit"):
    cmds.undoInfo(openChunk=True, chunkName=name)
    try:
        yield
    finally:
        cmds.undoInfo(closeChunk=True)


# --------------------------------------------------------------------------- #
# Selection / naming
# --------------------------------------------------------------------------- #
def get_meshes(nodes=None, all_if_empty=False):
    """Return unique long names of mesh transforms.

    ``nodes`` defaults to the current selection (components resolve to their
    object, groups resolve to descendant meshes). If that yields no meshes
    and ``all_if_empty`` is True, every mesh in the scene is returned.
    """
    if nodes is None:
        nodes = cmds.ls(selection=True, long=True, objectsOnly=True) or []
    shapes = []
    if nodes:
        shapes = cmds.ls(nodes, dag=True, type="mesh", noIntermediate=True, long=True) or []
    if not shapes and all_if_empty:
        shapes = cmds.ls(type="mesh", noIntermediate=True, long=True) or []

    result = []
    for shape in shapes:
        parent = cmds.listRelatives(shape, parent=True, fullPath=True)
        if parent and parent[0] not in result:
            result.append(parent[0])
    return result


def get_shape(mesh):
    if cmds.nodeType(mesh) == "mesh":
        return cmds.ls(mesh, long=True)[0]
    shapes = cmds.listRelatives(mesh, shapes=True, noIntermediate=True,
                                fullPath=True, type="mesh") or []
    return shapes[0] if shapes else None


def short_name(node):
    return node.split("|")[-1].split(":")[-1]


def dag_path(node):
    sel = om.MSelectionList()
    sel.add(node)
    return sel.getDagPath(0)


def component_ranges(node, comp, indices):
    """Compress indices into compact component strings, e.g. mesh.map[0:41]."""
    out = []
    start = prev = None
    for i in sorted(set(indices)):
        if start is None:
            start = prev = i
        elif i == prev + 1:
            prev = i
        else:
            out.append("{}.{}[{}:{}]".format(node, comp, start, prev))
            start = prev = i
    if start is not None:
        out.append("{}.{}[{}:{}]".format(node, comp, start, prev))
    return out


# --------------------------------------------------------------------------- #
# UV sets
# --------------------------------------------------------------------------- #
def uv_sets(mesh):
    return cmds.polyUVSet(mesh, query=True, allUVSets=True) or []


def current_uv_set(mesh):
    current = cmds.polyUVSet(mesh, query=True, currentUVSet=True) or []
    return current[0] if current else None


@contextlib.contextmanager
def active_uv_set(meshes, uv_set):
    """Temporarily make ``uv_set`` current on ``meshes``.

    Needed because polyEditUV / u3dLayout operate on the *current* set (the
    ``uvSetName`` flag on polyEditUV is not reliable).
    """
    previous = {}
    for mesh in meshes:
        previous[mesh] = current_uv_set(mesh)
        if previous[mesh] != uv_set:
            cmds.polyUVSet(mesh, currentUVSet=True, uvSet=uv_set)
    try:
        yield
    finally:
        for mesh, name in previous.items():
            if name and name != uv_set and cmds.objExists(mesh):
                cmds.polyUVSet(mesh, currentUVSet=True, uvSet=name)


# --------------------------------------------------------------------------- #
# Persistent state (network node + JSON string attr)
# --------------------------------------------------------------------------- #
def save_state(node_name, data):
    if not cmds.objExists(node_name):
        node = cmds.createNode("network", name=node_name, skipSelect=True)
        cmds.addAttr(node, longName=STATE_ATTR, dataType="string")
    cmds.setAttr("{}.{}".format(node_name, STATE_ATTR), json.dumps(data), type="string")


def load_state(node_name):
    if not cmds.objExists(node_name):
        return None
    raw = cmds.getAttr("{}.{}".format(node_name, STATE_ATTR))
    return json.loads(raw) if raw else None


def delete_state(node_name):
    if cmds.objExists(node_name):
        cmds.delete(node_name)


# --------------------------------------------------------------------------- #
# Shading assignments
# --------------------------------------------------------------------------- #
def shading_engines(mesh):
    shape = get_shape(mesh)
    if not shape:
        return []
    sgs = cmds.listConnections(shape, type="shadingEngine") or []
    return list(dict.fromkeys(sgs))


def create_shading_group(shader, name):
    sg = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=name)
    cmds.connectAttr(shader + ".outColor", sg + ".surfaceShader", force=True)
    return sg


def capture_assignments(meshes):
    """Return {mesh: {shadingEngine: [members]}} for object- and face-level assignments."""
    data = {}
    for mesh in meshes:
        shape = get_shape(mesh)
        if not shape:
            continue
        owners = {shape, cmds.ls(mesh, long=True)[0]}
        per_sg = {}
        for sg in shading_engines(mesh):
            members = cmds.sets(sg, query=True) or []
            if not members:
                continue
            for member in cmds.ls(members, long=True) or []:
                if member.split(".")[0] in owners:
                    per_sg.setdefault(sg, []).append(member)
        data[mesh] = per_sg
    return data


def restore_assignments(data):
    """Re-apply data from capture_assignments (object-level first, then faces)."""
    object_level, face_level = {}, {}
    for per_sg in data.values():
        for sg, members in per_sg.items():
            target = sg if cmds.objExists(sg) else "initialShadingGroup"
            for member in members:
                if not cmds.objExists(member.split(".")[0]):
                    continue
                bucket = face_level if "." in member else object_level
                bucket.setdefault(target, []).append(member)
    for bucket in (object_level, face_level):
        for sg, members in bucket.items():
            try:
                cmds.sets(members, edit=True, forceElement=sg)
            except RuntimeError as exc:
                warn("Could not restore {}: {}".format(sg, exc))
