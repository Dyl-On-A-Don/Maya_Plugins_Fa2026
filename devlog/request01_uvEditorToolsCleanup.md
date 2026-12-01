# Request 01 - UV Editor Tools cleanup and project layout (2026-12-01)

## Requests
1. Keep only the UV Editor Tools window, with exceptions rather than errors.
2. Put the code in `core/` and `tools/` folders, ignore `__pycache__`, and add `vendor/`, `devlog/` and `assets/` folders.

## Changes
- Removed AutoUV_Tool, the tabbed toolkit UI (`ui.py`), `multi_uv_substance_prep.py` and `udim_auto_organizer.py`. They are archived in `VSCode Projects/Archive/UV_Sets_Substance_Prep_removed_2026-12-01/`.
- `uv_layout` and `checker_toggle` now raise `UVToolError(action, problem, fix)` instead of calling `cmds.warning` and returning None.
- The Layout Options window and the UV Editor menu turn every failure into a `UVToolError` and show "Problem / How to fix".
- `uvtk.show()` opens the UV Editor Tools window. `show_editor_panel` is kept as an alias.
- Layout: `core/` holds `_common`, `uv_errors`, `uv_editor_ops` and `uv_layout`. `tools/` holds `uv_editor_panel`, `uv_layout_ui` and `checker_toggle`.
- `vendor/mayaSDK` and `.env` / `.vscode` were copied from Maya_Rigging_Tools, for IDE autocomplete only.
- The installer's userSetup line now calls `UV_Sets_Substance_Prep.install_uv_editor_menu()`, so future moves won't break it. The CHK shelf button points to `tools.checker_toggle`.

## To check in Maya
- Drag `install_dragdrop.py` in again so the shelf buttons get the new module paths.
- Open the window (UVED) and run Cut / Sew / Layout with a wrong selection. Each should show a "can't run" pop-up, not a red Maya error.
