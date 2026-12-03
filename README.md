# UV Editor Tools (Maya)

One window with every UV Editor tool and its settings. Every tool checks the selection and settings first and raises a readable `UVToolError` (what went wrong + how to fix it) instead of letting raw Maya errors through.

Python 3 / Maya 2022+ (PySide2 or PySide6).

## Install
Drag `src/UV_Sets_Substance_Prep/install_dragdrop.py` into a Maya viewport. It adds `src` to `sys.path` (now and in `userSetup.py`), adds **UVED** (UV Editor Tools), **CHK** (checker toggle) and **LAY** (layout options) shelf buttons, installs the **UVTK Layout** menu in the UV Editor (also at every Maya start) and opens the window.

Manual: add `...\Maya_Plugins\src` to `sys.path`, then:
```python
import UV_Sets_Substance_Prep as uvtk
uvtk.show()            # UV Editor Tools window
uvtk.show_layout()     # full Layout Options window
```

## The UV Editor Tools window (`uv_editor_panel`, `uv_editor_ops`)
Collapsible sections, most used first:

**Quick Actions** (Planar, Auto Seams, Cut, Sew, Move & Sew, Unfold, Optimize, Layout, Orient Shells, Checker) > Cut & Sew > Unfold & Optimize > Layout > Projections > Texel Density > Transform > Align & Snap > Arrange > Selection > Pin > UV Sets > UV Editor Display.

- **Filter box**: type `sew`, `density`, `flip`... to show only matching tools.
- **Exceptions, not errors**: if a tool can't run, a pop-up says what's wrong and how to fix it (e.g. *"Cut needs edges but you have 4 faces selected -> switch to Edge mode (F10)..."*). Untick *Pop-up when a tool can't run* to only log to the Output box. Unexpected failures are also shown this way, with the traceback in *Details*.
- Settings and open sections are remembered between sessions. *All Layout Options...* opens the full Layout window with the same settings.

## Per-UDIM tile resolution (`udim_texel`)
In the window's **Texel Density** section. Texel density = sqrt(UV area / 3D area) x texture resolution. Maya's *Set* scales the UVs, and scaling the mesh changes the 3D area. This tool changes the resolution of each UDIM tile instead, so density goes up without touching UVs or geometry, and without taking UV space from other shells. Substance Painter, Mari and most renderers support a different resolution for each tile.

| Control | What it does |
|---|---|
| Tile table (*Scan Tiles*) | Each tile used by the selection (or by the whole scene): its resolution (*Default* or 256-16384), shell count, and density measured at that tile's resolution. Changing a resolution takes effect immediately and is saved in the scene. |
| *Fit Tile Res* | Gives each selected tile the smallest power-of-two resolution that reaches the target density, by tile average or by its lowest shell. UVs are not changed. |
| *Boost Density* 2x / 4x | Moves the selected shells, unscaled and in their exact layout, into an empty tile at 2x or 4x the source tile's resolution. If every shell in a tile is selected, the tile's own resolution goes up instead. |
| *Set (scale)* | Classic set density that accounts for tile resolution: a shell in a 4K tile ends up half the size of the same shell in a 2K tile. |
| *Export JSON* | Writes `<scene>_udim_tiles.json` with each tile's resolution, shell count and density, for texturing setup. |

```python
import UV_Sets_Substance_Prep.core.udim_texel as ut
ut.set_tile_resolution(1002, 4096)
ut.fit_resolutions(target=20.48, default=2048)
ut.boost(factor=2)
```

## Exceptions (`uv_errors`)
Every operation, including the layout and checker functions, raises `UVToolError` with `.action`, `.problem`, `.fix` and `.details`:
```python
import UV_Sets_Substance_Prep.core.uv_editor_ops as ops
from UV_Sets_Substance_Prep import UVToolError
try:
    ops.sew()
except UVToolError as exc:
    print(exc.problem, "->", exc.fix)
```
`maya_errors(action)` turns any Maya error that still slips through into a `UVToolError` with a hint; `require`, `require_range`, `require_plugin` and `require_valid_name` are the input checks.

## Layout (`uv_layout`, `uv_layout_ui`)
Used by the window's Layout section, the **UVTK Layout** menu in the UV Editor and the **LAY** shelf button. Covers every Unfold3D layout option, plus:

| Option | What it does |
|---|---|
| Scope | Pack everything together, each object on its own, or each UDIM tile in place |
| Start UDIM / tiles U×V / distribution | Pack into any tile, or spread the shells over several tiles |
| Packing region | Presets (halves, quarters) or a custom U/V box |
| Padding | Shell padding and tile margin, in pixels (of the texture size) or UV units |
| Pre-scale / pre-rotate / fit | Off, preserve 3D (texel density) or preserve UV; orientation presets; uniform or non-uniform fit, or keep size |
| Rotation | On/off, with step, min and max |
| **Stack similar** | Threshold = largest outline deviation after alignment, in % of the shell size. Size tolerance, mirrored matches, across objects, identical topology only. *Preview* selects what would stack. |
| Self-overlap repair | Unfold, unfold then auto-project, or auto-project shells that overlap themselves |
| Verify | Counts and optionally selects faces still overlapping after the layout (intentional stacks ignored) |

```python
import UV_Sets_Substance_Prep.core.uv_layout as lay
lay.layout(stack=True, stack_threshold=0.5, map_size=4096, shell_padding=16)
lay.stack_similar(stack_threshold=2.0)   # stack only, no repack
lay.select_overlaps(self_only=True)
```

Maya's own *Stack Similar* (`polyUVStackSimilarShells`) ignores its tolerance, so this tool uses its own matcher.

## Checker (`checker_toggle`)
`toggle()` first press: saves assignments, applies an 8x checker and turns on viewport textures. Second press restores everything. `install_hotkey(key="C", alt=True)` binds Alt+Shift+C.

## Project layout
```
Maya_Plugins/
├── src/UV_Sets_Substance_Prep/
│   ├── __init__.py            show(), show_layout(), reload_all()
│   ├── install_dragdrop.py    drag-and-drop installer
│   ├── core/                  logic, no UI
│   │   ├── _common.py         selection / UV set / undo / scene-state helpers
│   │   ├── uv_errors.py       UVToolError and the validators
│   │   ├── uv_editor_ops.py   every UV operation, with input checks
│   │   ├── udim_texel.py      per-UDIM tile resolution / density
│   │   └── uv_layout.py       layout engine
│   └── tools/                 what the user runs
│       ├── uv_editor_panel.py UV Editor Tools window
│       ├── uv_layout_ui.py    Layout Options window + UV Editor menu
│       └── checker_toggle.py  checker on/off
├── vendor/mayaSDK/            IDE autocomplete stubs only (Maya doesn't use them)
├── assets/                    icons/, screenCaptures/
└── devlog/                    one note per change request
```
`.env` puts `./src` and `./vendor/mayaSDK` on `PYTHONPATH` for VS Code. `__pycache__` folders are ignored by `.gitignore`.

## Notes
- All operations are undoable as a single step.
- Checker state lives on a `uvtk_checkerState` network node, so it survives reloads and save/reopen.
- Dev: `uvtk.reload_all()` reloads every module and reopens the window.
