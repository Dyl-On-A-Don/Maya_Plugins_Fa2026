"""Drag this file into a Maya viewport to install the UV Editor Tools.

* adds the parent ``src`` folder to sys.path now and via userSetup.py
* adds "UVED" (UV Editor Tools window), "CHK" (checker toggle) and "LAY"
  (layout options) buttons to the current shelf
* adds a "UVTK Layout" menu to the UV Editor (re-added on every Maya start)
"""
import os
import sys

import maya.cmds as cmds
import maya.mel as mel

MARKER = "# UV_Sets_Substance_Prep path"
MENU_MARKER = "# UV_Sets_Substance_Prep UV Editor layout menu"


def onMayaDroppedPythonFile(*_args):
    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if src_dir not in sys.path:
        sys.path.append(src_dir)

    user_setup = os.path.join(cmds.internalVar(userScriptDir=True), "userSetup.py")
    existing = ""
    if os.path.exists(user_setup):
        with open(user_setup, "r") as handle:
            existing = handle.read()
    if MARKER not in existing:
        with open(user_setup, "a") as handle:
            handle.write("\nimport sys as _uvtk_sys  {}\n".format(MARKER))
            handle.write("_uvtk_p = r'{}'\n".format(src_dir))
            handle.write("if _uvtk_p not in _uvtk_sys.path: _uvtk_sys.path.append(_uvtk_p)\n")
    if MENU_MARKER not in existing:
        with open(user_setup, "a") as handle:
            handle.write("\nimport maya.utils as _uvtk_mu  {}\n".format(MENU_MARKER))
            handle.write("_uvtk_mu.executeDeferred('import UV_Sets_Substance_Prep as _u; _u.install_uv_editor_menu()')\n")

    shelf_top = mel.eval("$_uvtk_tmp = $gShelfTopLevel")
    shelf = cmds.tabLayout(shelf_top, query=True, selectTab=True)
    buttons = (
        ("UVED", "UV Editor Tools (every UV tool and setting)",
         "import UV_Sets_Substance_Prep as uvtk; uvtk.show()"),
        ("CHK", "Toggle UV checker",
         "import UV_Sets_Substance_Prep.tools.checker_toggle as ct; ct.toggle()"),
        ("LAY", "UVTK Layout Options",
         "import UV_Sets_Substance_Prep as uvtk; uvtk.show_layout()"),
    )
    for label, annotation, command in buttons:
        cmds.shelfButton(parent=shelf, label=label, annotation=annotation,
                         image="pythonFamily.png", imageOverlayLabel=label,
                         command=command, sourceType="python")

    import UV_Sets_Substance_Prep as uvtk
    uvtk.install_uv_editor_menu()
    uvtk.show()
    print("[UV Tools] Installed from {} (shelf: {}).".format(src_dir, shelf))
