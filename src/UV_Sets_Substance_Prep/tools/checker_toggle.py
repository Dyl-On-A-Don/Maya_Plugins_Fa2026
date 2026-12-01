"""Checker Map Toggle.

First call: stores every affected mesh's shading assignments (object and
per-face) on a scene node, assigns a high-contrast checker and turns on
viewport textures. Second call: restores everything and deletes the checker
nodes. State lives in the scene, so it survives script reloads and save/reopen.

Acts on the selection, or on every mesh in the scene if nothing is selected.
"""
import maya.cmds as cmds

from ..core import _common as c
from ..core.uv_errors import UVToolError

STATE_NODE = "uvtk_checkerState"
SHADER = "uvtk_checker_MAT"
SG = "uvtk_checker_SG"
TEXTURE = "uvtk_checker_TEX"
PLACE = "uvtk_checker_P2D"
RUNTIME_COMMAND = "UVToolkit_CheckerToggle"

_PLACE_ATTRS = ("coverage", "translateFrame", "rotateFrame", "mirrorU", "mirrorV",
                "stagger", "wrapU", "wrapV", "repeatUV", "offset", "rotateUV",
                "noiseUV", "vertexUvOne", "vertexUvTwo", "vertexUvThree",
                "vertexCameraOne")


def is_active():
    return cmds.objExists(STATE_NODE)


def _delete_checker_nodes():
    existing = [n for n in (SG, SHADER, TEXTURE, PLACE) if cmds.objExists(n)]
    if existing:
        cmds.delete(existing)


def _build_checker(repeats, color1, color2):
    _delete_checker_nodes()
    shader = cmds.shadingNode("surfaceShader", asShader=True, name=SHADER)
    texture = cmds.shadingNode("checker", asTexture=True, name=TEXTURE)
    place = cmds.shadingNode("place2dTexture", asUtility=True, name=PLACE)
    for attr in _PLACE_ATTRS:  # procedural textures only expose some of these
        if cmds.attributeQuery(attr, node=texture, exists=True):
            cmds.connectAttr("{}.{}".format(place, attr), "{}.{}".format(texture, attr),
                             force=True)
    cmds.connectAttr(place + ".outUV", texture + ".uvCoord", force=True)
    cmds.connectAttr(place + ".outUvFilterSize", texture + ".uvFilterSize", force=True)
    cmds.connectAttr(texture + ".outColor", shader + ".outColor", force=True)
    cmds.setAttr(place + ".repeatU", repeats)
    cmds.setAttr(place + ".repeatV", repeats)
    cmds.setAttr(texture + ".color1", *color1, type="double3")
    cmds.setAttr(texture + ".color2", *color2, type="double3")
    return c.create_shading_group(shader, SG)


def _model_panels():
    return cmds.getPanel(type="modelPanel") or []


def apply(repeats=8, nodes=None, color1=(1.0, 1.0, 1.0), color2=(0.05, 0.05, 0.05)):
    if is_active():
        raise UVToolError("Checker on", "The checker is already on.",
                          "Toggle it again (or call restore()) to turn it off first.")
    meshes = c.get_meshes(nodes, all_if_empty=True)
    if not meshes:
        raise UVToolError("Checker on", "There are no polygon meshes in the scene or selection.",
                          "Select the meshes to check, or create a mesh first.")

    with c.undo_chunk("UVTK Checker On"):
        viewport = {}
        for panel in _model_panels():
            viewport[panel] = cmds.modelEditor(panel, query=True, displayTextures=True)
            cmds.modelEditor(panel, edit=True, displayTextures=True)
        state = {"assignments": c.capture_assignments(meshes), "viewport": viewport}
        sg = _build_checker(repeats, color1, color2)
        cmds.sets(meshes, edit=True, forceElement=sg)
        c.save_state(STATE_NODE, state)
    c.info("Checker ON for {} mesh(es).".format(len(meshes)))
    return True


def restore():
    state = c.load_state(STATE_NODE)
    if state is None:
        raise UVToolError("Checker off", "The checker isn't on, so there is nothing to restore.",
                          "Turn the checker on first with toggle().")
    with c.undo_chunk("UVTK Checker Off"):
        c.restore_assignments(state.get("assignments", {}))
        panels = set(_model_panels())
        for panel, was_on in state.get("viewport", {}).items():
            if panel in panels:
                cmds.modelEditor(panel, edit=True, displayTextures=was_on)
        c.delete_state(STATE_NODE)
        _delete_checker_nodes()
    c.info("Checker OFF - original materials restored.")
    return True


def toggle(repeats=8, nodes=None):
    """Hotkey entry point. Returns True if the checker is now on."""
    if is_active():
        restore()
        return False
    return apply(repeats, nodes)


def set_repeats(repeats):
    """Change tiling while the checker is active."""
    if cmds.objExists(PLACE):
        cmds.setAttr(PLACE + ".repeatU", repeats)
        cmds.setAttr(PLACE + ".repeatV", repeats)


def install_hotkey(key="C", ctrl=False, alt=True, hotkey_set="UVToolkit"):
    """Bind toggle() to a hotkey (default Alt+Shift+C).

    Maya treats an uppercase letter as Shift+letter. If the current hotkey set
    is the locked Maya_Default, a copy named ``hotkey_set`` is created/used.
    """
    if cmds.about(batch=True):
        raise UVToolError("Install hotkey", "Maya is running in batch mode (no UI).",
                          "Run install_hotkey() from an interactive Maya session.")
    command = ("import UV_Sets_Substance_Prep.tools.checker_toggle as uvtk_ct; "
               "uvtk_ct.toggle()")
    if cmds.runTimeCommand(RUNTIME_COMMAND, exists=True):
        cmds.runTimeCommand(RUNTIME_COMMAND, edit=True, delete=True)
    cmds.runTimeCommand(RUNTIME_COMMAND, annotation="Toggle UV checker override",
                        category="Custom Scripts", commandLanguage="python",
                        command=command)
    name_command = cmds.nameCommand(RUNTIME_COMMAND + "NameCommand",
                                    annotation="Toggle UV checker override",
                                    sourceType="mel", command=RUNTIME_COMMAND)

    if cmds.hotkeySet(query=True, current=True) == "Maya_Default":
        if cmds.hotkeySet(hotkey_set, exists=True):
            cmds.hotkeySet(hotkey_set, edit=True, current=True)
        else:
            cmds.hotkeySet(hotkey_set, source="Maya_Default", current=True)

    cmds.hotkey(keyShortcut=key, ctrlModifier=ctrl, altModifier=alt, name=name_command)
    cmds.savePrefs(hotkeys=True)
    combo = "+".join([m for m, on in (("Ctrl", ctrl), ("Alt", alt)) if on] +
                     (["Shift"] if key.isalpha() and key.isupper() else []) + [key.upper()])
    c.info("Checker toggle bound to {} (hotkey set: {}).".format(
        combo, cmds.hotkeySet(query=True, current=True)))
    return combo
