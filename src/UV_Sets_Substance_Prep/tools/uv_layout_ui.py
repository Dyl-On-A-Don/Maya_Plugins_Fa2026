"""Layout Options window + "UVTK Layout" menu inside Maya's UV Editor.

    import UV_Sets_Substance_Prep.tools.uv_layout_ui as lui
    lui.show()                     # options window
    lui.install_uv_editor_menu()   # adds the menu to the UV Editor (survives reopening it)
"""
import traceback
from functools import partial

import maya.cmds as cmds
import maya.mel as mel
from maya import OpenMayaUI as omui

try:
    from PySide6 import QtCore, QtWidgets
    from shiboken6 import wrapInstance
except ImportError:
    from PySide2 import QtCore, QtWidgets
    from shiboken2 import wrapInstance

from ..core import uv_layout as lay
from ..core.uv_errors import UVToolError

PANEL_TYPE = "polyTexturePlacementPanel"
MENU_SUFFIX = "_uvtkLayoutMenu"
WRAPPER_PROC = "uvtkAddTextureWindow"
MAP_SIZES = ["256", "512", "1024", "2048", "4096", "8192"]
_window = None
_install_retries = 0


def _main_window():
    ptr = omui.MQtUtil.mainWindow()
    return wrapInstance(int(ptr), QtWidgets.QWidget) if ptr else None


# --------------------------------------------------------------------------- #
# Small widget helpers (each returns (widget, getter, setter))
# --------------------------------------------------------------------------- #
def _dspin(lo, hi, decimals=2, step=1.0, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(decimals)
    w.setSingleStep(step)
    if suffix:
        w.setSuffix(suffix)
    return w, w.value, w.setValue


def _ispin(lo, hi, suffix=""):
    w = QtWidgets.QSpinBox()
    w.setRange(lo, hi)
    if suffix:
        w.setSuffix(suffix)
    return w, w.value, w.setValue


def _check(label):
    w = QtWidgets.QCheckBox(label)
    return w, w.isChecked, w.setChecked


def _choice(pairs):
    """Combo over (label, value) pairs."""
    w = QtWidgets.QComboBox()
    for label, value in pairs:
        w.addItem(label, value)

    def get():
        return w.currentData()

    def set_(value):
        i = w.findData(value)
        w.setCurrentIndex(max(i, 0))
    return w, get, set_


def _line():
    w = QtWidgets.QLineEdit()
    return w, lambda: w.text().strip(), w.setText


def _map_size():
    w = QtWidgets.QComboBox()
    w.setEditable(True)
    w.addItems(MAP_SIZES)

    def get():
        try:
            return max(1, int(w.currentText()))
        except ValueError:
            return 2048
    return w, get, lambda v: w.setCurrentText(str(v))


class LayoutOptionsWindow(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super(LayoutOptionsWindow, self).__init__(parent or _main_window())
        self.setObjectName("uvtkLayoutOptions")
        self.setWindowTitle("UVTK Layout Options")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.Tool)
        self.resize(520, 820)
        self.fields = {}

        body = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(body)
        col.addWidget(self._presets_box())
        col.addWidget(self._target_box())
        col.addWidget(self._region_box())
        col.addWidget(self._padding_box())
        col.addWidget(self._transform_box())
        col.addWidget(self._stack_box())
        col.addWidget(self._repair_box())
        col.addStretch()
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)

        run = QtWidgets.QPushButton("Layout Selected")
        run.setMinimumHeight(34)
        run.clicked.connect(self._on_layout)
        save = QtWidgets.QPushButton("Save Settings")
        save.clicked.connect(self._on_save)
        reset = QtWidgets.QPushButton("Reset")
        reset.clicked.connect(lambda: self.set_settings(lay.make_settings()))
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(run, 2)
        buttons.addWidget(save, 1)
        buttons.addWidget(reset, 1)

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)

        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(scroll)
        root.addLayout(buttons)
        root.addWidget(self.log)
        self.set_settings(lay.load_settings())

    # ------------------------------------------------------------ building
    def _add(self, form, key, triple, label=""):
        widget, get, set_ = triple
        self.fields[key] = (widget, get, set_)
        if label is None:
            form.addRow(widget)
        else:
            form.addRow(label, widget)
        return widget

    def _presets_box(self):
        box = QtWidgets.QGroupBox("Presets")
        row = QtWidgets.QHBoxLayout(box)
        self.preset = QtWidgets.QComboBox()
        self._refresh_presets()
        load = QtWidgets.QPushButton("Load")
        load.clicked.connect(self._on_load_preset)
        save = QtWidgets.QPushButton("Save As...")
        save.clicked.connect(self._on_save_preset)
        delete = QtWidgets.QPushButton("Delete")
        delete.clicked.connect(self._on_delete_preset)
        row.addWidget(self.preset, 1)
        for b in (load, save, delete):
            row.addWidget(b)
        return box

    def _target_box(self):
        box = QtWidgets.QGroupBox("Target")
        form = QtWidgets.QFormLayout(box)
        w = self._add(form, "uv_set", _line(), "UV set")
        w.setPlaceholderText("blank = each mesh's current UV set")
        self._add(form, "scope", _choice(lay.SCOPES), "Scope")
        self._add(form, "start_udim", _ispin(1001, 1999), "Start UDIM tile")
        tiles = QtWidgets.QHBoxLayout()
        for key in ("tiles_u", "tiles_v"):
            triple = _ispin(1, 10)
            self.fields[key] = triple
            tiles.addWidget(QtWidgets.QLabel("U" if key == "tiles_u" else "V"))
            tiles.addWidget(triple[0])
        form.addRow("Tiles to fill", tiles)
        self._add(form, "distribution", _choice(lay.DISTRIBUTION), "Shell distribution")
        return box

    def _region_box(self):
        box = QtWidgets.QGroupBox("Packing region (inside each tile)")
        form = QtWidgets.QFormLayout(box)
        regions = [(k, k) for k in lay.PACK_REGIONS]
        self._add(form, "region", _choice(regions), "Region")
        self.region_fields = []
        grid = QtWidgets.QGridLayout()
        for i, label in enumerate(("U min", "U max", "V min", "V max")):
            w, get, set_ = _dspin(-100.0, 100.0, 3, 0.05)
            self.region_fields.append((w, get, set_))
            grid.addWidget(QtWidgets.QLabel(label), i // 2, (i % 2) * 2)
            grid.addWidget(w, i // 2, (i % 2) * 2 + 1)
        form.addRow(grid)
        self.fields["region"][0].currentIndexChanged.connect(self._sync_region)
        return box

    def _padding_box(self):
        box = QtWidgets.QGroupBox("Texture size, padding & packer quality")
        form = QtWidgets.QFormLayout(box)
        self._add(form, "map_size", _map_size(), "Texture map size")
        self._add(form, "padding_units", _choice([("Pixels", "px"), ("UV units", "uv")]), "Padding units")
        self._add(form, "shell_padding", _dspin(0.0, 1024.0, 4, 1.0), "Shell padding")
        self._add(form, "tile_margin", _dspin(0.0, 1024.0, 4, 1.0), "Tile margin")
        w = self._add(form, "pack_resolution", _ispin(64, 8192), "Packer resolution")
        w.setToolTip("Raster grid the packer works on. Higher = tighter and safer "
                     "for small shells, slower. Keep it >= texture size / 2.")
        self._add(form, "mutations", _ispin(1, 50), "Packing iterations")
        return box

    def _transform_box(self):
        box = QtWidgets.QGroupBox("Shell transform")
        form = QtWidgets.QFormLayout(box)
        self._add(form, "pre_scale", _choice(lay.PRE_SCALE), "Pre-scale")
        self._add(form, "pre_rotate", _choice(lay.PRE_ROTATE), "Pre-rotate")
        self._add(form, "scale_mode", _choice(lay.SCALE_MODES), "Fit to region")
        self._add(form, "translate", _check("Translate shells"), None)
        self._add(form, "rotate", _check("Rotate shells while packing"), None)
        rot = QtWidgets.QHBoxLayout()
        for key, label in (("rotate_step", "step"), ("rotate_min", "min"), ("rotate_max", "max")):
            triple = _dspin(-360.0, 360.0, 1, 5.0, " deg")
            self.fields[key] = triple
            rot.addWidget(QtWidgets.QLabel(label))
            rot.addWidget(triple[0])
        form.addRow("Rotation", rot)
        self.fields["rotate"][0].toggled.connect(self._sync_enabled)
        return box

    def _stack_box(self):
        box = QtWidgets.QGroupBox("Stack similar shells")
        form = QtWidgets.QFormLayout(box)
        self._add(form, "stack", _check("Stack similar shells (pack one, stack the copies on it)"), None)
        w = self._add(form, "stack_threshold", _dspin(0.0, 100.0, 3, 0.1, " %"), "Shape threshold")
        w.setToolTip("Largest outline deviation allowed after best alignment, in % of the shell's "
                     "size (sqrt of its UV area). 0.1 = near-identical only, 1 = default, "
                     "5+ = loose.")
        w = self._add(form, "stack_size_tolerance", _dspin(0.0, 100.0, 2, 0.5, " %"), "Size tolerance")
        w.setToolTip("Largest size difference allowed. Matched copies are scaled to the packed shell.")
        self._add(form, "stack_mirrored", _check("Allow mirrored matches (flips the copy's UVs)"), None)
        self._add(form, "stack_across_objects", _check("Stack across different objects"), None)
        self._add(form, "stack_same_topology", _check("Only identical topology (same UV/face count)"), None)
        self._add(form, "stack_samples", _ispin(16, 1024), "Outline samples")
        preview = QtWidgets.QPushButton("Preview: select shells that would stack")
        preview.clicked.connect(lambda: self._call("Preview stacks", lay.preview_stacks))
        stack_only = QtWidgets.QPushButton("Stack now (no repack)")
        stack_only.clicked.connect(lambda: self._call("Stack similar", lay.stack_similar))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(preview)
        row.addWidget(stack_only)
        form.addRow(row)
        self.fields["stack"][0].toggled.connect(self._sync_enabled)
        return box

    def _repair_box(self):
        box = QtWidgets.QGroupBox("Overlap repair & checks")
        form = QtWidgets.QFormLayout(box)
        self._add(form, "fix_topology", _check("Fix non-manifold topology first (Maya's fixer)"), None)
        self._add(form, "fix_self_overlap", _choice(lay.OVERLAP_FIX), "Self-overlapping shells")
        self._add(form, "unfold_iterations", _ispin(1, 20), "Unfold iterations")
        self._add(form, "verify", _check("Check for overlaps after layout"), None)
        self._add(form, "select_overlaps", _check("Select faces that still overlap"), None)
        row = QtWidgets.QHBoxLayout()
        for label, fn in (("Select overlaps", partial(lay.select_overlaps, self_only=False)),
                          ("Select self-overlapping", partial(lay.select_overlaps, self_only=True)),
                          ("Fix self-overlaps", lay.fix_overlaps)):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(partial(self._call, label, fn))
            row.addWidget(b)
        form.addRow(row)
        return box

    # ------------------------------------------------------------ state
    def settings(self):
        s = lay.make_settings()
        for key, (_, get, _set) in self.fields.items():
            s[key] = get()
        s["region_box"] = [get() for _, get, _ in self.region_fields]
        return s

    def set_settings(self, s):
        for key, (_, _get, set_) in self.fields.items():
            if key in s:
                set_(s[key])
        box = lay.PACK_REGIONS.get(s["region"]) or s["region_box"]
        for (_, _, set_), v in zip(self.region_fields, box):
            set_(v)
        self._sync_region()
        self._sync_enabled()

    def _sync_region(self, *_):
        name = self.fields["region"][1]()
        box = lay.PACK_REGIONS.get(name)
        for (w, _, set_), i in zip(self.region_fields, range(4)):
            w.setEnabled(box is None)
            if box is not None:
                set_(box[i])

    def _sync_enabled(self, *_):
        rot = self.fields["rotate"][1]()
        for key in ("rotate_step", "rotate_min", "rotate_max"):
            self.fields[key][0].setEnabled(rot)
        st = self.fields["stack"][1]()
        for key in ("stack_mirrored", "stack_across_objects", "stack_same_topology", "stack_samples"):
            self.fields[key][0].setEnabled(st)

    def _refresh_presets(self, select=None):
        self.preset.clear()
        user = lay.user_presets()
        for name in lay.all_presets():
            self.preset.addItem(name + ("  (user)" if name in user else ""), name)
        if select:
            self.preset.setCurrentIndex(max(self.preset.findData(select), 0))

    # ------------------------------------------------------------ actions
    def _write(self, text):
        self.log.appendPlainText(text)

    def _call(self, label, fn, *_):
        try:
            result = fn(settings=self.settings())
        except Exception as exc:
            err = _as_tool_error(label, exc)
            self._write("[!] " + err.one_line())
            cmds.warning("[UV Tools] " + err.one_line())
            return None
        self._write("{}: done (details in Script Editor)".format(label))
        return result

    def _on_layout(self):
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            r = self._call("Layout", lay.layout)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if r:
            self._write("  {} shells, {} stacked, self-overlaps fixed {}/{}, overlapping faces: {}".format(
                r.get("shells", 0), r.get("stacked_shells", 0), r.get("self_overlaps_fixed", 0),
                r.get("self_overlaps_found", 0), r.get("overlapping_faces", "n/a")))

    def _on_save(self):
        lay.save_settings(self.settings())
        self._write("Settings saved (used by the UV Editor menu and lay.layout()).")

    def _on_load_preset(self):
        name = self.preset.currentData()
        if name:
            self.set_settings(lay.all_presets()[name])
            self._write("Loaded preset '{}' (Save Settings to make it the default).".format(name))

    def _on_save_preset(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Save preset", "Preset name:")
        name = name.strip()
        if not ok or not name:
            return
        if name in lay.BUILTIN_PRESETS:
            self._write("'{}' is a built-in preset; pick another name.".format(name))
            return
        lay.save_user_preset(name, self.settings())
        self._refresh_presets(select=name)
        self._write("Preset '{}' saved.".format(name))

    def _on_delete_preset(self):
        name = self.preset.currentData()
        if lay.delete_user_preset(name):
            self._refresh_presets()
            self._write("Preset '{}' deleted.".format(name))
        else:
            self._write("Only user presets can be deleted.")


def show():
    global _window
    if _window is not None:
        try:
            _window.close()
            _window.deleteLater()
        except RuntimeError:
            pass
    _window = LayoutOptionsWindow()
    _window.show()
    return _window


# --------------------------------------------------------------------------- #
# UV Editor menu
# --------------------------------------------------------------------------- #
def _as_tool_error(label, exc):
    """Any exception -> UVToolError (unexpected ones are flagged as tool bugs)."""
    if isinstance(exc, UVToolError):
        return exc
    tb = traceback.format_exc()
    print(tb)
    return UVToolError(label, "Unexpected {}: {}".format(type(exc).__name__, exc),
                       "This is a bug in the tool rather than in your scene. The full "
                       "traceback is in the Script Editor.", tb)


def _safe(label, fn, *args, **kwargs):
    """Menu entry point: run ``fn``; on failure explain the problem and the fix."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        err = _as_tool_error(label, exc)
        cmds.warning("[UV Tools] " + err.one_line())
        cmds.confirmDialog(title="{} - can't run".format(err.action),
                           message="Problem: {}\n\nHow to fix: {}".format(err.problem, err.fix),
                           button=["OK"], icon="warning")
        return None


def _show_editor_panel(*_):
    from . import uv_editor_panel
    uv_editor_panel.show()


def _build_menu(menu, *_):
    cmds.menu(menu, edit=True, deleteAllItems=True)
    cmds.setParent(menu, menu=True)
    cmds.menuItem(label="UV Editor Tools Panel...", command=_show_editor_panel)
    cmds.menuItem(divider=True)
    cmds.menuItem(label="Layout (saved settings)",
                  command=lambda *_: _safe("Layout", lay.layout))
    cmds.menuItem(optionBox=True, command=lambda *_: show())
    cmds.menuItem(label="Layout Options...", command=lambda *_: show())
    cmds.menuItem(divider=True, dividerLabel="Presets")
    for name, settings in lay.all_presets().items():
        cmds.menuItem(label=name, command=partial(lambda s, *_: _safe("Layout", lay.layout, settings=s), settings))
    cmds.menuItem(divider=True, dividerLabel="Stacking")
    cmds.menuItem(label="Stack Similar (saved threshold)",
                  command=lambda *_: _safe("Stack", lay.stack_similar))
    cmds.menuItem(label="Preview Stack Matches",
                  command=lambda *_: _safe("Preview", lay.preview_stacks))
    cmds.menuItem(label="Unstack (layout, no stacking)",
                  command=lambda *_: _safe("Layout", lay.layout, stack=False))
    cmds.menuItem(divider=True, dividerLabel="Overlaps")
    cmds.menuItem(label="Select Overlapping Faces",
                  command=lambda *_: _safe("Select overlaps", lay.select_overlaps))
    cmds.menuItem(label="Select Self-Overlapping Shells",
                  command=lambda *_: _safe("Select overlaps", lay.select_overlaps, self_only=True))
    cmds.menuItem(label="Fix Self-Overlapping Shells",
                  command=lambda *_: _safe("Fix overlaps", lay.fix_overlaps))


def add_menu(panel):
    """Add the UVTK Layout menu to one UV Editor panel's menu bar."""
    name = panel + MENU_SUFFIX
    if cmds.menu(name, exists=True):
        cmds.deleteUI(name, menu=True)
    try:
        menu = cmds.menu(name, label="UVTK Layout", parent=panel, tearOff=True)
    except RuntimeError:
        return None  # panel has no UI right now; the add-callback hook adds it on open
    cmds.menu(menu, edit=True, postMenuCommand=partial(_build_menu, menu))
    return menu


def install_uv_editor_menu():
    """Add the menu to open UV Editors and hook the panel so it comes back every
    time the UV Editor is (re)opened (Maya rebuilds its menu bar on open)."""
    if cmds.about(batch=True):
        return False
    if cmds.scriptedPanelType(PANEL_TYPE, exists=True):
        current = cmds.scriptedPanelType(PANEL_TYPE, query=True, addCallback=True) or "addTextureWindow"
        if current != WRAPPER_PROC:
            mel.eval(
                'global proc {wrap}(string $panel) {{\n'
                '    {orig}($panel);\n'
                '    python("import UV_Sets_Substance_Prep.tools.uv_layout_ui as _l; _l.add_menu(\'" + $panel + "\')");\n'
                '}}'.format(wrap=WRAPPER_PROC, orig=current))
            cmds.scriptedPanelType(PANEL_TYPE, edit=True, addCallback=WRAPPER_PROC)
    else:
        # The UV Editor type is registered lazily; retry a few times once Maya is idle.
        global _install_retries
        _install_retries += 1
        if _install_retries <= 20:
            cmds.evalDeferred("import UV_Sets_Substance_Prep.tools.uv_layout_ui as _l; "
                              "_l.install_uv_editor_menu()", lowestPriority=True)
        return False
    for panel in cmds.getPanel(scriptType=PANEL_TYPE) or []:
        add_menu(panel)
    return True
