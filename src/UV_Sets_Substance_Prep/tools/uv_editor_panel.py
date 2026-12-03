"""UV Editor Tools panel: every UV Editor tool and its settings in collapsible
sections, with the most used tools at the top.

    import UV_Sets_Substance_Prep.tools.uv_editor_panel as uvp
    uvp.show()

* Quick Actions bar (one click, uses each section's settings) at the very top.
* Sections are ordered by how often they're used in a normal unwrap:
  Cut & Sew > Unfold > Layout > Projections > Texel Density > Transform >
  Align & Snap > Arrange > Selection > Pin > UV Sets > UV Editor Display.
* Type in the filter box to show only matching tools ("sew", "density"...).
* Nothing fails with a raw Maya error: every tool checks its inputs first and
  shows a pop-up saying what's wrong and how to fix it (``UVToolError``).
* Settings and which sections are open are remembered between sessions.
"""
import json
import traceback

import maya.cmds as cmds
from maya import OpenMayaUI as omui

try:
    from PySide6 import QtCore, QtWidgets
    from shiboken6 import wrapInstance
except ImportError:
    from PySide2 import QtCore, QtWidgets
    from shiboken2 import wrapInstance

from . import checker_toggle
from ..core import uv_editor_ops as ops
from ..core import udim_texel as ut
from ..core import uv_layout as lay
from ..core.uv_errors import UVToolError

WINDOW_OBJECT = "uvtkEditorPanel"
SETTINGS_VAR = "uvtkEditorPanelSettings"
MAP_SIZES = ["256", "512", "1024", "2048", "4096", "8192"]
DEFAULT_OPEN = ("cutsew", "unfold", "layout")
_window = None


def _main_window():
    ptr = omui.MQtUtil.mainWindow()
    return wrapInstance(int(ptr), QtWidgets.QWidget) if ptr else None


# --------------------------------------------------------------------------- #
# Widgets
# --------------------------------------------------------------------------- #
class NoWheelCombo(QtWidgets.QComboBox):
    """Combo that ignores the mouse wheel unless clicked into, so scrolling the
    panel over the tile table can't change tile resolutions by accident."""

    def __init__(self, parent=None):
        super(NoWheelCombo, self).__init__(parent)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

    def wheelEvent(self, event):
        if self.hasFocus():
            super(NoWheelCombo, self).wheelEvent(event)
        else:
            event.ignore()


class Section(QtWidgets.QWidget):
    """Collapsible section: a clickable header with an arrow and a body."""
    toggled = QtCore.Signal()

    def __init__(self, key, title, subtitle, parent=None):
        super(Section, self).__init__(parent)
        self.key = key
        self.groups = []
        self.keywords = "{} {}".format(title, subtitle).lower()

        self.header = QtWidgets.QToolButton()
        self.header.setText("  " + title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.header.setArrowType(QtCore.Qt.RightArrow)
        self.header.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.header.setStyleSheet("QToolButton { font-weight: bold; padding: 5px; text-align: left; }")
        self.header.setToolTip(subtitle)
        hint = QtWidgets.QLabel(subtitle)
        hint.setStyleSheet("color: #8a8a8a;")
        hint.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.header, 1)
        top.addWidget(hint)
        top.addSpacing(6)

        self.body = QtWidgets.QWidget()
        self.body_layout = QtWidgets.QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 2, 2, 8)
        self.body.setVisible(False)

        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addLayout(top)
        col.addWidget(self.body)
        self.header.toggled.connect(self._on_toggle)

    def _on_toggle(self, on):
        self.header.setArrowType(QtCore.Qt.DownArrow if on else QtCore.Qt.RightArrow)
        self.body.setVisible(on)
        self.toggled.emit()

    def set_expanded(self, on):
        self.header.setChecked(on)

    def expanded(self):
        return self.header.isChecked()

    def group(self, title):
        box = QtWidgets.QGroupBox(title)
        box.keywords = title.lower()
        col = QtWidgets.QVBoxLayout(box)
        form = QtWidgets.QFormLayout()
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        grid = QtWidgets.QGridLayout()
        col.addLayout(form)
        col.addLayout(grid)
        box.form, box.grid = form, grid
        self.body_layout.addWidget(box)
        self.groups.append(box)
        return box


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
class UVEditorPanel(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super(UVEditorPanel, self).__init__(parent or _main_window())
        self.setObjectName(WINDOW_OBJECT)
        self.setWindowTitle("UV Editor Tools")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.Tool)
        self.resize(500, 860)
        self.fields = {}
        self.sections = []
        self._job = None
        self._loading = True
        self.last_ok = True
        self._filtering = False

        # ---- header: filter, expand/collapse, status
        self.filter = QtWidgets.QLineEdit()
        self.filter.setPlaceholderText("Filter tools...  (e.g. sew, density, flip, uv set)")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        expand = QtWidgets.QPushButton("Expand All")
        expand.clicked.connect(lambda: [s.set_expanded(True) for s in self.sections if s.isVisible()])
        collapse = QtWidgets.QPushButton("Collapse All")
        collapse.clicked.connect(lambda: [s.set_expanded(False) for s in self.sections])
        open_uv = QtWidgets.QPushButton("Open UV Editor")
        open_uv.clicked.connect(lambda: self._run(lambda: ops.uv_editor(open_if_closed=True), "Open UV Editor"))
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(self.filter, 1)
        bar.addWidget(expand)
        bar.addWidget(collapse)
        bar.addWidget(open_uv)

        self.status = QtWidgets.QLabel()
        self.status.setStyleSheet("color: #9fc3e8;")
        self.popups = QtWidgets.QCheckBox("Pop-up when a tool can't run")
        self.popups.setChecked(True)
        self.popups.setToolTip("Off = problems are only written to the Output box and Script Editor.")
        status_row = QtWidgets.QHBoxLayout()
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.popups)

        # ---- body
        body = QtWidgets.QWidget()
        self.col = QtWidgets.QVBoxLayout(body)
        self.col.setSpacing(2)
        self.col.addWidget(self._quick_actions())
        self._build_cut_sew()
        self._build_unfold()
        self._build_layout()
        self._build_projections()
        self._build_texel_density()
        self._build_transform()
        self._build_align_snap()
        self._build_arrange()
        self._build_selection()
        self._build_pin()
        self._build_uv_sets()
        self._build_display()
        self.col.addStretch()
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)
        self.log.setPlaceholderText("Output")

        root = QtWidgets.QVBoxLayout(self)
        root.addLayout(bar)
        root.addLayout(status_row)
        root.addWidget(scroll, 1)
        root.addWidget(self.log)

        self._load()
        self._loading = False
        for s in self.sections:
            s.toggled.connect(self._save)
        self._refresh_selection()
        self._job = cmds.scriptJob(event=["SelectionChanged", self._refresh_selection])

    # ================================================================ helpers
    def _field(self, form, key, widget, get, set_, label, tip=""):
        self.fields[key] = (get, set_)
        if tip:
            widget.setToolTip(tip)
        if label is None:
            form.addRow(widget)
        else:
            lab = QtWidgets.QLabel(label)
            lab.setToolTip(tip)
            form.addRow(lab, widget)
        box = form.parentWidget()
        if box is not None and hasattr(box, "keywords"):
            box.keywords += " " + (label or getattr(widget, "text", lambda: "")()).lower()
        return widget

    def dspin(self, box, key, label, value, lo, hi, decimals=3, step=0.1, tip="", suffix=""):
        w = QtWidgets.QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setDecimals(decimals)
        w.setSingleStep(step)
        w.setValue(value)
        if suffix:
            w.setSuffix(suffix)
        return self._field(box.form, key, w, w.value, w.setValue, label, tip)

    def ispin(self, box, key, label, value, lo, hi, tip="", suffix=""):
        w = QtWidgets.QSpinBox()
        w.setRange(lo, hi)
        w.setValue(value)
        if suffix:
            w.setSuffix(suffix)
        return self._field(box.form, key, w, w.value, w.setValue, label, tip)

    def check(self, box, key, label, value, tip=""):
        w = QtWidgets.QCheckBox(label)
        w.setChecked(value)
        return self._field(box.form, key, w, w.isChecked, w.setChecked, None, tip)

    def choice(self, box, key, label, pairs, value=None, tip=""):
        w = QtWidgets.QComboBox()
        for item in pairs:
            text, data = item if isinstance(item, (tuple, list)) else (item, item)
            w.addItem(str(text), data)

        def set_(v):
            w.setCurrentIndex(max(w.findData(v), 0))
        if value is not None:
            set_(value)
        return self._field(box.form, key, w, w.currentData, set_, label, tip)

    def text(self, box, key, label, value, tip="", editable_combo=False):
        if editable_combo:
            w = QtWidgets.QComboBox()
            w.setEditable(True)
            w.setCurrentText(value)
            return self._field(box.form, key, w, lambda: w.currentText().strip(), w.setCurrentText, label, tip)
        w = QtWidgets.QLineEdit(value)
        return self._field(box.form, key, w, lambda: w.text().strip(), w.setText, label, tip)

    def map_size(self, box, key, label="Map size", value=2048, tip="Texture resolution in pixels."):
        w = QtWidgets.QComboBox()
        w.setEditable(True)
        w.addItems(MAP_SIZES)
        w.setCurrentText(str(value))

        def get():
            try:
                return int(w.currentText())
            except ValueError:
                raise UVToolError(label, "'{}' is not a whole number.".format(w.currentText()),
                                  "Pick a map size from the list (e.g. 2048) or type a number.")
        return self._field(box.form, key, w, get, lambda v: w.setCurrentText(str(v)), label, tip)

    def buttons(self, box, specs, per_row=3):
        """specs: (label, tooltip, callback). Callbacks run through _run."""
        start = box.grid.count()
        for i, (label, tip, fn) in enumerate(specs):
            b = QtWidgets.QPushButton(label)
            b.setToolTip(tip)
            b.setMinimumHeight(26)
            b.clicked.connect(lambda _=False, f=fn, n=label: self._run(f, n))
            row, col = divmod(start + i, per_row)
            box.grid.addWidget(b, row, col)
            box.keywords += " " + label.lower() + " " + tip.lower()

    def v(self, key):
        return self.fields[key][0]()

    def section(self, key, title, subtitle):
        s = Section(key, title, subtitle)
        self.sections.append(s)
        self.col.addWidget(s)
        return s

    # ================================================================ running
    def _write(self, text):
        self.log.appendPlainText(text)

    def _run(self, fn, label):
        """Run ``fn``; UVToolError -> explanation pop-up, never a raw error."""
        self.last_ok = False
        try:
            result = fn()
        except UVToolError as exc:
            self._report(exc)
            return None
        except Exception as exc:  # anything unforeseen still gets explained
            tb = traceback.format_exc()
            print(tb)
            self._report(UVToolError(label, "Unexpected {}: {}".format(type(exc).__name__, exc),
                                     "This is a bug in the tool rather than in your scene. The full "
                                     "traceback is in the Script Editor and in Details below.", tb))
            return None
        self.last_ok = True
        msg = "{}: done".format(label)
        if result not in (None, True, False):
            msg += " ({})".format(result)
        self._write(msg)
        self._save()
        self._refresh_selection()
        return result

    def _report(self, exc):
        self._write("[!] " + exc.one_line())
        cmds.warning("[UV Tools] " + exc.one_line())
        if not self.popups.isChecked():
            return
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle("{} - can't run".format(exc.action))
        box.setTextFormat(QtCore.Qt.RichText)
        box.setText("<b>{}</b> can't run.<br><br><b>Problem</b><br>{}".format(
            exc.action, exc.problem.replace("\n", "<br>")))
        box.setInformativeText("<b>How to fix</b><br>{}".format(exc.fix.replace("\n", "<br>")))
        if exc.details:
            box.setDetailedText(exc.details)
        box.exec_() if hasattr(box, "exec_") else box.exec()

    # ========================================================== quick actions
    def _quick_actions(self):
        box = QtWidgets.QGroupBox("Quick Actions  (most used, with the settings below)")
        grid = QtWidgets.QGridLayout(box)
        specs = [
            ("Planar", "Planar projection (direction from Projections).", self._planar),
            ("Auto Seams", "Unfold3D auto seams on the selected meshes.", self._auto_seams),
            ("Cut", "Cut selected edges. Needs: edges.", ops.cut),
            ("Sew", "Sew selected seam edges. Needs: edges on a UV border.", ops.sew),
            ("Move && Sew", "Move the smaller shell and sew. Needs: seam edges.", self._move_sew),
            ("Unfold", "Unfold3D unfold. Needs: meshes, faces or UVs.", self._unfold),
            ("Optimize", "Unfold3D optimize (reduces distortion).", self._optimize),
            ("Layout", "Pack shells into 0-1 (settings in Layout).", self._layout),
            ("Orient Shells", "Rotate shells to their best orientation.", ops.orient_shells),
            ("Checker", "Toggle a checker material in the viewport.", lambda: checker_toggle.toggle()),
        ]
        for i, (label, tip, fn) in enumerate(specs):
            b = QtWidgets.QPushButton(label)
            b.setToolTip(tip)
            b.setMinimumHeight(30)
            b.clicked.connect(lambda _=False, f=fn, n=label.replace("&&", "&"): self._run(f, n))
            grid.addWidget(b, i // 5, i % 5)
        return box

    # ============================================================ 1 Cut & Sew
    def _build_cut_sew(self):
        s = self.section("cutsew", "Cut & Sew", "seams, cut, sew, stitch, split, merge")
        g = s.group("Cut / Sew")
        self.check(g, "mvsew_limit", "Limit piece size (Move and Sew)", False,
                   "Only move pieces up to the number of faces below.")
        self.ispin(g, "mvsew_faces", "Max faces to move", 10, 1, 100000)
        self.buttons(g, [
            ("Cut", "Cut UVs along the selected edges. Needs: edges.", ops.cut),
            ("Sew", "Sew the selected seam edges. Needs: edges on a UV border.", ops.sew),
            ("Move and Sew", "Move one shell onto the other and sew. Needs: seam edges.", self._move_sew),
            ("Split", "Separate each selected UV per face. Needs: UVs.", ops.split),
            ("Create Shell", "Cut the selected faces out as their own shell. Needs: faces.", ops.create_shell),
        ])
        g = s.group("Auto Seams")
        self.dspin(g, "seam_split", "Split shells", 0.0, 0.0, 1.0, 2, 0.05,
                   "0 = fewest shells, 1 = more, smaller shells.")
        self.check(g, "seam_pipes", "Cut pipes", True, "Cut tube-like parts open along their length.")
        self.buttons(g, [("Auto Seams", "Unfold3D auto seams. Needs: meshes or faces.", self._auto_seams)])
        g = s.group("Stitch / Merge")
        self.choice(g, "stitch_order", "Stitch order", [("Smaller shells to larger", True),
                                                        ("Larger shells to smaller", False)])
        self.dspin(g, "merge_dist", "Merge distance", 0.001, 0.0, 1.0, 4, 0.001,
                   "UVs closer than this (in UV units) merge.")
        self.buttons(g, [
            ("Stitch Together", "Move, rotate and scale shells together along shared edges. Needs: seam edges.",
             lambda: ops.stitch_together(self.v("stitch_order"))),
            ("Merge UVs", "Merge selected UVs within the distance. Needs: 2+ UVs.",
             lambda: ops.merge(self.v("merge_dist"))),
        ])

    def _move_sew(self):
        return ops.move_and_sew(self.v("mvsew_limit"), self.v("mvsew_faces"))

    def _auto_seams(self):
        return ops.auto_seams(self.v("seam_split"), self.v("seam_pipes"))

    # =============================================================== 2 Unfold
    def _build_unfold(self):
        s = self.section("unfold", "Unfold & Optimize", "unfold, optimize, straighten")
        g = s.group("Unfold")
        self.ispin(g, "unf_iter", "Iterations", 1, 0, 100)
        self.check(g, "unf_pack", "Pack after unfolding", False)
        self.check(g, "unf_bi", "Prevent self border intersections", True)
        self.check(g, "unf_tf", "Prevent triangle flips", True)
        self.map_size(g, "unf_ms", value=1024)
        self.ispin(g, "unf_rs", "Room space", 2, 0, 1000, suffix=" px",
                   tip="Space kept between shells when packing.")
        self.buttons(g, [
            ("Unfold", "Unfold3D unfold. Needs: meshes, faces or UVs.", self._unfold),
            ("Unfold Along U", "Unfold only horizontally.", lambda: ops.unfold_along("U")),
            ("Unfold Along V", "Unfold only vertically.", lambda: ops.unfold_along("V")),
        ])
        g = s.group("Optimize")
        self.ispin(g, "opt_iter", "Iterations", 1, 1, 100)
        self.ispin(g, "opt_pow", "Power", 100, 1, 100)
        self.dspin(g, "opt_sa", "Surface angle", 1.0, 0.0, 1.0, 2, 0.05,
                   "0 = preserve angles, 1 = preserve surface (area).")
        self.buttons(g, [("Optimize", "Reduce distortion. Needs: meshes, faces or UVs.", self._optimize)])
        g = s.group("Straighten")
        self.choice(g, "str_axis", "Axis", ["UV", "U", "V"])
        self.dspin(g, "str_tol", "Angle tolerance", 30.0, 0.0, 90.0, 1, 5.0, suffix=" deg")
        self.dspin(g, "brd_curv", "Border curvature", 0.0, -1.0, 1.0, 2, 0.1)
        self.dspin(g, "brd_len", "Border preserve length", 1.0, 0.0, 1.0, 2, 0.1)
        self.dspin(g, "brd_blend", "Border blend original", 0.0, 0.0, 1.0, 2, 0.1)
        self.ispin(g, "brd_gap", "Border gap tolerance", 5, 0, 100)
        self.buttons(g, [
            ("Straighten UVs", "Straighten edges within the angle tolerance. Needs: UVs.",
             lambda: ops.straighten_uvs(self.v("str_axis"), self.v("str_tol"))),
            ("Straighten Shell", "Straighten the shell along a selected UV loop. Needs: UVs.",
             ops.straighten_shell),
            ("Straighten Border", "Straighten selected border UVs. Needs: border UVs.",
             lambda: ops.straighten_border(self.v("brd_curv"), self.v("brd_len"), self.v("brd_blend"),
                                           self.v("brd_gap"))),
        ])

    def _unfold(self):
        return ops.unfold(self.v("unf_iter"), self.v("unf_pack"), self.v("unf_bi"), self.v("unf_tf"),
                          self.v("unf_ms"), self.v("unf_rs"))

    def _optimize(self):
        return ops.optimize(self.v("opt_iter"), self.v("opt_pow"), self.v("opt_sa"), self.v("unf_bi"),
                            self.v("unf_tf"), self.v("unf_ms"), self.v("unf_rs"))

    # =============================================================== 3 Layout
    def _build_layout(self):
        s = self.section("layout", "Layout", "pack, padding, rotation, stacking")
        g = s.group("Layout")
        d = lay.load_settings()
        self.choice(g, "lay_scope", "Scope", lay.SCOPES, d["scope"])
        self.map_size(g, "lay_ms", value=d["map_size"])
        self.dspin(g, "lay_pad", "Shell padding", d["shell_padding"], 0.0, 1024.0, 1, 1.0, suffix=" px")
        self.dspin(g, "lay_margin", "Tile margin", d["tile_margin"], 0.0, 1024.0, 1, 1.0, suffix=" px")
        self.choice(g, "lay_prescale", "Pre-scale", lay.PRE_SCALE, d["pre_scale"])
        self.choice(g, "lay_scale", "Fit to region", lay.SCALE_MODES, d["scale_mode"])
        self.check(g, "lay_rot", "Allow rotation", d["rotate"])
        self.dspin(g, "lay_step", "Rotate step", d["rotate_step"], 0.0, 360.0, 1, 15.0, suffix=" deg")
        self.check(g, "lay_stack", "Stack similar shells", d["stack"])
        self.dspin(g, "lay_thresh", "Stack threshold", d["stack_threshold"], 0.0, 50.0, 2, 0.25, suffix=" %",
                   tip="Largest outline difference (percent of shell size) that still counts as a match.")
        self.buttons(g, [
            ("Layout", "Pack shells. Needs: meshes, faces or UVs.", self._layout),
            ("All Layout Options...", "Open the full Layout Options window (regions, UDIMs, presets).",
             self._open_layout_window),
        ], per_row=2)

    def _layout_overrides(self):
        return dict(scope=self.v("lay_scope"), map_size=self.v("lay_ms"), padding_units="px",
                    shell_padding=self.v("lay_pad"), tile_margin=self.v("lay_margin"),
                    pre_scale=self.v("lay_prescale"), scale_mode=self.v("lay_scale"),
                    rotate=self.v("lay_rot"), rotate_step=self.v("lay_step"),
                    stack=self.v("lay_stack"), stack_threshold=self.v("lay_thresh"))

    def _layout(self):
        report = ops.layout(**self._layout_overrides())
        if report:
            return "{} mesh(es), {} shell(s)".format(report.get("meshes", "?"), report.get("shells", "?"))

    def _open_layout_window(self):
        from . import uv_layout_ui
        lay.save_settings(lay.make_settings(lay.load_settings(), **self._layout_overrides()))
        uv_layout_ui.show()

    # ========================================================== 4 Projections
    def _build_projections(self):
        s = self.section("project", "Projections", "planar, automatic, cylindrical, spherical, normal, contour")
        g = s.group("Common")
        self.check(g, "prj_new", "Create new UV set", False, "Project into a new UV set instead of the current one.")
        self.text(g, "prj_set", "New UV set name", "uvSet1")
        self.check(g, "prj_ibd", "Insert before deformers", True,
                   "Keep the projection under skin/blendshape deformers so UVs don't swim.")
        g = s.group("Planar")
        self.choice(g, "prj_dir", "Project from", ["Best plane", "X", "Y", "Z", "Camera"])
        self.check(g, "prj_ratio", "Keep image width/height ratio", True)
        self.buttons(g, [("Planar", "Planar projection. Needs: meshes or faces.", self._planar)])
        g = s.group("Automatic")
        self.choice(g, "auto_planes", "Planes", [3, 4, 5, 6, 8, 12], 6)
        self.choice(g, "auto_opt", "Optimize for", [("Fewer pieces", 0), ("Less distortion", 1)], 1)
        self.choice(g, "auto_layout", "Shell layout", [("Overlap", 0), ("Along U", 1), ("Into square", 2),
                                                       ("Tile", 3)], 2)
        self.choice(g, "auto_method", "Layout method", [("Block stacking", 0), ("Shape stacking", 1)], 0)
        self.choice(g, "auto_scale", "Scale mode", [("None", 0), ("Uniform", 1), ("Stretch to square", 2)], 1)
        self.dspin(g, "auto_space", "Spacing", 0.2, 0.0, 5.0, 2, 0.1, suffix=" %")
        self.check(g, "auto_both", "Project both directions", False)
        self.check(g, "auto_skip", "Skip intersecting faces", False)
        self.buttons(g, [("Automatic", "Automatic (multi-plane) projection. Needs: meshes or faces.",
                          self._automatic)])
        g = s.group("Other projections")
        self.choice(g, "ctr_method", "Contour method", [("Walk contours", 0), ("NURBS", 1)], 0)
        self.dspin(g, "ctr_smooth", "Contour smoothness", 0.0, 0.0, 1.0, 2, 0.1)
        self.dspin(g, "ctr_shear", "Contour reduce shear", 0.0, 0.0, 1.0, 2, 0.1)
        self.check(g, "ctr_flip", "Contour flip rails", False)
        self.buttons(g, [
            ("Cylindrical", "Cylindrical projection. Needs: meshes or faces.",
             lambda: ops.project_cylindrical(self.v("prj_ibd"), self.v("prj_new"), self.v("prj_set"))),
            ("Spherical", "Spherical projection. Needs: meshes or faces.",
             lambda: ops.project_spherical(self.v("prj_ibd"), self.v("prj_new"), self.v("prj_set"))),
            ("Normal-Based", "Project along the average normal. Needs: meshes or faces.",
             lambda: ops.project_normal_based(self.v("prj_ratio"), self.v("prj_ibd"), self.v("prj_new"),
                                              self.v("prj_set"))),
            ("Contour Stretch", "Stretch a 4-sided face patch to a square. Needs: faces.",
             lambda: ops.project_contour(self.v("ctr_method"), self.v("ctr_smooth"), self.v("ctr_shear"),
                                         self.v("ctr_flip"), self.v("prj_ibd"), self.v("prj_new"),
                                         self.v("prj_set"))),
        ], per_row=2)

    def _planar(self):
        return ops.project_planar(self.v("prj_dir"), self.v("prj_ratio"), self.v("prj_ibd"), self.v("prj_new"),
                                  self.v("prj_set"))

    def _automatic(self):
        return ops.project_automatic(self.v("auto_planes"), self.v("auto_opt"), self.v("auto_layout"),
                                     self.v("auto_method"), self.v("auto_space"), self.v("auto_scale"),
                                     self.v("auto_both"), self.v("auto_skip"), self.v("prj_ibd"),
                                     self.v("prj_new"), self.v("prj_set"))

    # ======================================================== 5 Texel density
    def _build_texel_density(self):
        s = self.section("texel", "Texel Density", "get, set, per-UDIM tile resolution")
        g = s.group("Texel density (px per scene unit)")
        self.map_size(g, "td_ms", value=2048)
        self.dspin(g, "td_value", "Density", 10.24, 0.0001, 1e6, 4, 1.0, tip="Pixels per scene unit (cm by default).")
        self.buttons(g, [
            ("Get", "Measure the selection's density and put it in the field. Needs: meshes or faces.",
             self._get_td),
            ("Set", "Scale each selected shell to this density. Needs: meshes, faces or UVs.",
             lambda: ops.set_texel_density(self.v("td_value"), self.v("td_ms"))),
        ], per_row=2)

        # ---- per-UDIM tile resolution: more pixels per tile instead of bigger shells
        g = s.group("Per-UDIM tile resolution  (raise density with pixels, not scale)")
        info = QtWidgets.QLabel(
            "Each UDIM tile can have its own texture size. A 4K tile has twice the texel density of a "
            "2K tile with the same UVs, so density goes up without scaling shells or the mesh. Tiles "
            "left on 'Default' use the map size above. Stored in the scene.")
        info.setWordWrap(True)
        info.setStyleSheet("color: #8a8a8a;")
        g.form.addRow(info)
        self.tile_table = QtWidgets.QTableWidget(0, 5)
        self.tile_table.setHorizontalHeaderLabels(["Tile", "Resolution", "Shells", "Density", "Min - Max"])
        self.tile_table.verticalHeader().setVisible(False)
        self.tile_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tile_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tile_table.horizontalHeader().setStretchLastSection(True)
        self.tile_table.setMinimumHeight(150)
        self.tile_table.setToolTip("Density is px per scene unit, measured at each tile's own resolution.")
        g.form.addRow(self.tile_table)
        self.buttons(g, [
            ("Scan Tiles", "List the tiles used by the selection (whole scene if nothing is selected) "
             "with their resolution and density.", self._scan_tiles),
            ("Clear All", "Put every tile back on the default map size.", self._clear_tiles),
            ("Export JSON", "Write tile -> resolution next to the scene file (<scene>_udim_tiles.json) "
             "for Substance / Mari setup.", lambda: ut.export_manifest("", self.v("td_ms"))),
        ])

        g = s.group("Tile-aware density")
        self.dspin(g, "tdt_value", "Target density", 20.48, 0.0001, 1e6, 4, 1.0,
                   tip="Pixels per scene unit, counting each tile's own resolution.")
        self.choice(g, "tdt_use", "Fit tiles by", [("Average of the tile's shells", "average"),
                                                    ("Lowest shell (all reach it)", "lowest")])
        self.choice(g, "tdt_max", "Max tile resolution", [(str(r), r) for r in ut.RESOLUTIONS[2:]], 8192)
        self.buttons(g, [
            ("Get", "Selection's density, each shell at its tile's resolution.", self._get_tile_td),
            ("Fit Tile Res", "Pick the smallest resolution per tile that reaches the target. UVs and "
             "geometry are not changed. Needs: meshes, faces or UVs.", self._fit_tiles),
            ("Set (scale)", "Scale each shell to the target at its tile's resolution (shells in a 4K tile "
             "end up half the size of those in a 2K tile).",
             lambda: ut.set_density(self.v("tdt_value"), self.v("td_ms"))),
        ])

        g = s.group("Boost selected shells")
        self.choice(g, "tdb_factor", "Boost", [("2x density", 2), ("4x density", 4)])
        self.ispin(g, "tdb_tile", "Target tile", 0, 0, 1999,
                   tip="0 = next free tile. Must be empty.")
        self.buttons(g, [
            ("Boost Density", "Move the selected shells, unscaled and keeping their layout, into a free "
             "tile at 2x / 4x the resolution of the tile they came from. If you selected every shell in a "
             "tile, that tile's own resolution goes up instead.", self._boost),
        ], per_row=1)

    def _get_td(self):
        value = ops.get_texel_density(self.v("td_ms"))
        self.fields["td_value"][1](value)
        return "{:.4f} px/unit".format(value)

    # ---- per-tile helpers
    def _scan_tiles(self):
        tiles = ut.measure_tiles(self.v("td_ms"))
        t = self.tile_table
        t.setRowCount(0)
        default = self.v("td_ms")
        for row, (tile, d) in enumerate(tiles.items()):
            t.insertRow(row)
            label = str(tile) + ("  (crosses: {})".format(d["crossing"]) if d["crossing"] else "")
            t.setItem(row, 0, QtWidgets.QTableWidgetItem(label))
            combo = NoWheelCombo()
            combo.addItem("Default ({})".format(default), 0)
            for r in ut.RESOLUTIONS:
                combo.addItem(str(r), r)
            combo.setCurrentIndex(max(combo.findData(d["resolution"] if d["override"] else 0), 0))
            combo.currentIndexChanged.connect(lambda _=0, tl=tile, cb=combo: self._set_tile_res(tl, cb))
            t.setCellWidget(row, 1, combo)
            t.setItem(row, 2, QtWidgets.QTableWidgetItem(str(d["shells"])))
            t.setItem(row, 3, QtWidgets.QTableWidgetItem("{:.2f}".format(d["density"])))
            t.setItem(row, 4, QtWidgets.QTableWidgetItem("{:.2f} - {:.2f}".format(d["min"], d["max"])))
        t.resizeColumnsToContents()
        return "{} tile(s)".format(len(tiles))

    def _set_tile_res(self, tile, combo):
        self._run(lambda: ut.set_tile_resolution(tile, combo.currentData()), "Set Tile Resolution")
        # rebuild after this signal returns: the table owns the combo that's emitting it
        QtCore.QTimer.singleShot(0, self._refresh_tiles)

    def _refresh_tiles(self):
        """Re-scan after a change; a failed scan (e.g. empty scene) just clears the table."""
        try:
            self._scan_tiles()
        except UVToolError:
            self.tile_table.setRowCount(0)

    def _clear_tiles(self):
        ut.clear_tile_resolutions()
        self._refresh_tiles()

    def _get_tile_td(self):
        value = ut.get_density(self.v("td_ms"))
        self.fields["tdt_value"][1](value)
        return "{:.4f} px/unit".format(value)

    def _fit_tiles(self):
        result = ut.fit_resolutions(self.v("tdt_value"), self.v("td_ms"), self.v("tdt_use"), self.v("tdt_max"))
        self._refresh_tiles()
        return result

    def _boost(self):
        result = ut.boost(self.v("tdb_factor"), self.v("td_ms"), self.v("tdb_tile"))
        self._refresh_tiles()
        return result

    # ============================================================ 6 Transform
    def _build_transform(self):
        s = self.section("transform", "Transform", "move, rotate, scale, flip, normalize")
        pivots = ["Selection center", "UV origin (0,0)", "Tile center (0.5,0.5)"]
        g = s.group("Move / Rotate / Scale")
        self.dspin(g, "tr_u", "Move U", 1.0, -100.0, 100.0, 4, 0.1)
        self.dspin(g, "tr_v", "Move V", 0.0, -100.0, 100.0, 4, 0.1)
        self.dspin(g, "tr_angle", "Rotate angle", 90.0, -360.0, 360.0, 2, 15.0, suffix=" deg",
                   tip="Positive = counter-clockwise.")
        self.dspin(g, "tr_su", "Scale U", 1.0, -100.0, 100.0, 4, 0.1)
        self.dspin(g, "tr_sv", "Scale V", 1.0, -100.0, 100.0, 4, 0.1)
        self.choice(g, "tr_pivot", "Pivot", pivots)
        self.check(g, "tr_each", "Each shell around its own center", False)
        self.buttons(g, [
            ("Move", "Offset UVs by Move U / V. Needs: meshes, faces or UVs.",
             lambda: ops.move(self.v("tr_u"), self.v("tr_v"))),
            ("Rotate", "Rotate UVs by the angle.",
             lambda: ops.rotate(self.v("tr_angle"), self.v("tr_pivot"), self.v("tr_each"))),
            ("Scale", "Scale UVs by Scale U / V.",
             lambda: ops.scale(self.v("tr_su"), self.v("tr_sv"), self.v("tr_pivot"), self.v("tr_each"))),
            ("Rotate 90 CCW", "Rotate 90 degrees counter-clockwise.",
             lambda: ops.rotate(90.0, self.v("tr_pivot"), self.v("tr_each"))),
            ("Rotate 90 CW", "Rotate 90 degrees clockwise.",
             lambda: ops.rotate(-90.0, self.v("tr_pivot"), self.v("tr_each"))),
        ])
        g = s.group("Flip")
        self.check(g, "flip_each", "Flip each shell in place", True)
        self.buttons(g, [
            ("Flip U", "Mirror horizontally. Needs: meshes or faces.", lambda: ops.flip("U", self.v("flip_each"))),
            ("Flip V", "Mirror vertically.", lambda: ops.flip("V", self.v("flip_each"))),
        ], per_row=2)
        g = s.group("Normalize / Unitize")
        self.check(g, "nrm_each", "Normalize each shell separately", False)
        self.check(g, "nrm_aspect", "Preserve aspect ratio", True)
        self.check(g, "nrm_center", "Center on tile", True)
        self.choice(g, "nrm_dir", "Direction", ["Both", "Horizontal (U)", "Vertical (V)"])
        self.buttons(g, [
            ("Normalize", "Scale to fill 0-1. Needs: meshes or faces.",
             lambda: ops.normalize(self.v("nrm_each"), self.v("nrm_aspect"), self.v("nrm_center"),
                                   self.v("nrm_dir"))),
            ("Unitize", "Give every face the full 0-1 square. Needs: meshes or faces.", ops.unitize),
        ], per_row=2)

    # ========================================================= 7 Align & Snap
    def _build_align_snap(self):
        s = self.section("align", "Align & Snap", "align min/max/avg, linear, snap to tile")
        g = s.group("Align")
        labels = {"minU": "Min U", "avgU": "Avg U", "maxU": "Max U", "minV": "Min V", "avgV": "Avg V",
                  "maxV": "Max V", "linear": "Linear"}
        self.buttons(g, [(labels[m], "Align selected UVs/shells to {}. Needs: 2+ UVs.".format(labels[m]),
                          lambda m=m: ops.align(m)) for m in ops.ALIGN_MODES])
        g = s.group("Snap to range")
        self.ispin(g, "snap_minu", "Min U", 0, -100, 100)
        self.ispin(g, "snap_maxu", "Max U", 1, -100, 100)
        self.ispin(g, "snap_minv", "Min V", 0, -100, 100)
        self.ispin(g, "snap_maxv", "Max V", 1, -100, 100)
        names = {"topLeft": "Top Left", "top": "Top", "topRight": "Top Right", "left": "Left",
                 "center": "Center", "right": "Right", "bottomLeft": "Bottom Left", "bottom": "Bottom",
                 "bottomRight": "Bottom Right"}
        self.buttons(g, [(names[p], "Snap the selection's bounding box to the range's {}.".format(names[p]),
                          lambda p=p: ops.snap(p, self.v("snap_minu"), self.v("snap_maxu"),
                                               self.v("snap_minv"), self.v("snap_maxv")))
                         for p in ops.SNAP_MODES])

    # ============================================================= 8 Arrange
    def _build_arrange(self):
        s = self.section("arrange", "Arrange", "orient, stack, unstack, distribute, gather, randomize")
        g = s.group("Orient / Stack")
        self.dspin(g, "stk_tol", "Stack similar tolerance", 0.05, 0.0, 1.0, 3, 0.01,
                   "Maya's polyUVStackSimilarShells tolerance. For a stricter match use the Layout "
                   "section's 'Stack similar shells' option.")
        self.check(g, "unstk_flip", "Unstack: flip reversed shells", True)
        self.buttons(g, [
            ("Orient Shells", "Rotate shells so they line up with U or V.", ops.orient_shells),
            ("Orient to Edge", "Rotate the shell so the selected edge is straight. Needs: 1 edge or 2 UVs.",
             ops.orient_to_edge),
            ("Stack", "Stack selected shells on top of each other. Needs: 2+ shells.", ops.stack),
            ("Stack Similar", "Stack shells with matching shapes. Needs: 2+ shells.",
             lambda: ops.stack_similar(self.v("stk_tol"))),
            ("Unstack", "Separate overlapping shells.", lambda: ops.unstack(self.v("unstk_flip"))),
            ("Gather", "Move shells back into the 0-1 tile.", ops.gather),
        ])
        g = s.group("Distribute")
        self.choice(g, "dist_dir", "Direction", ["right", "left", "up", "down"])
        self.dspin(g, "dist_space", "Spacing", 0.01, 0.0, 10.0, 4, 0.01, suffix=" UV")
        self.buttons(g, [("Distribute", "Line shells up next to each other. Needs: 2+ shells.",
                          lambda: ops.distribute(self.v("dist_dir"), self.v("dist_space")))])
        g = s.group("Randomize")
        self.check(g, "rnd_tu", "Translate U", True)
        self.check(g, "rnd_tv", "Translate V", True)
        self.dspin(g, "rnd_t", "Translate amount", 0.1, 0.0, 10.0, 3, 0.05)
        self.check(g, "rnd_cw", "Rotate CW", True)
        self.check(g, "rnd_ccw", "Rotate CCW", True)
        self.dspin(g, "rnd_r", "Rotate amount", 15.0, 0.0, 360.0, 1, 5.0, suffix=" deg")
        self.check(g, "rnd_su", "Scale up", False)
        self.check(g, "rnd_sd", "Scale down", False)
        self.dspin(g, "rnd_s", "Scale amount", 0.1, 0.0, 10.0, 3, 0.05)
        self.buttons(g, [("Randomize", "Randomly offset/rotate/scale shells.", lambda: ops.randomize(
            self.v("rnd_tu"), self.v("rnd_tv"), self.v("rnd_t"), self.v("rnd_cw"), self.v("rnd_ccw"),
            self.v("rnd_r"), self.v("rnd_su"), self.v("rnd_sd"), self.v("rnd_s")))])

    # =========================================================== 9 Selection
    def _build_selection(self):
        s = self.section("select", "Selection", "shells, borders, overlaps, reversed, convert")
        g = s.group("Select")
        self.buttons(g, [
            ("Select Shell", "Grow the component selection to whole shells.", lambda: ops.select_shell(False)),
            ("Shell Border", "Select the border UVs of the selected shells.", lambda: ops.select_shell(True)),
            ("Overlapping", "Select faces whose UVs overlap.", ops.select_overlapping),
            ("Reversed (flipped)", "Select faces whose UVs are mirrored (wound backwards).",
             ops.select_reversed),
            ("Fix Non-Manifold", "Repair topology Unfold3D can't solve.", ops.fix_non_manifold),
        ])
        g = s.group("Convert selection to")
        self.buttons(g, [(k.title() + "s" if k != "vertex" else "Vertices",
                          "Convert the selection to {}.".format(k), lambda k=k: ops.convert_selection(k))
                         for k in ("uv", "edge", "face", "vertex")], per_row=4)

    # ================================================================= 10 Pin
    def _build_pin(self):
        s = self.section("pin", "Pin", "pin, unpin")
        g = s.group("Pin")
        self.buttons(g, [
            ("Pin", "Pin selected UVs so Unfold/Optimize keep them in place.", ops.pin),
            ("Unpin", "Unpin selected UVs.", ops.unpin),
            ("Unpin All", "Unpin every UV on the selected meshes.", ops.unpin_all),
        ])

    # ============================================================ 11 UV Sets
    def _build_uv_sets(self):
        s = self.section("uvsets", "UV Sets", "create, copy, rename, delete, set current")
        g = s.group("UV sets (on every selected mesh)")
        self.set_combo = self.text(g, "set_name", "UV set", "map1", "Pick from the first selected mesh's sets or type a name.",
                  editable_combo=True)
        self.text(g, "set_other", "New / target name", "uvSet1")
        self.buttons(g, [
            ("Set Current", "Make 'UV set' the current set.", lambda: ops.set_current_uv_set(self.v("set_name"))),
            ("Create", "Create an empty set called 'New / target name'.",
             lambda: ops.create_uv_set(self.v("set_other"))),
            ("Copy", "Copy 'UV set' into 'New / target name'.",
             lambda: ops.copy_uv_set(self.v("set_name"), self.v("set_other"))),
            ("Rename", "Rename 'UV set' to 'New / target name'.",
             lambda: ops.rename_uv_set(self.v("set_name"), self.v("set_other"))),
            ("Delete", "Delete 'UV set'.", lambda: ops.delete_uv_set(self.v("set_name"))),
        ])

    # ============================================================ 12 Display
    def _build_display(self):
        s = self.section("display", "UV Editor Display", "checker, distortion, grid, image, HUD")
        self.display_boxes = {}
        groups = (
            ("Shading", (("displayCheckered", "Checker"), ("displayDistortion", "Distortion"),
                         ("displaySolidMap", "Shell colors"), ("checkerDrawTileLabels", "Checker tile labels"))),
            ("Grid / image", (("displayGridLines", "Grid"), ("tileLabels", "UDIM tile labels"),
                              ("imageDisplay", "Show image"), ("imageDim", "Dim image"),
                              ("imageUnfiltered", "Unfiltered image"), ("displayTextureBorder", "Texture borders"))),
            ("Heads-up display", (("displayUVStatisticsHUD", "UV statistics"),
                                  ("displayUVShellCountHUD", "Shell count"),
                                  ("displayOverlappingUVCountHUD", "Overlapping UV count"),
                                  ("displayReversedUVCountHUD", "Reversed UV count"),
                                  ("displayUsedPercentageHUD", "Used space %"),
                                  ("displayUVPositionHUD", "UV position"))),
        )
        for title, flags in groups:
            g = s.group(title)
            grid = QtWidgets.QGridLayout()
            g.form.addRow(grid)
            for i, (flag, label) in enumerate(flags):
                w = QtWidgets.QCheckBox(label)
                w.toggled.connect(lambda on, f=flag, cb=w: self._display_toggle(f, on, cb))
                grid.addWidget(w, i // 2, i % 2)
                self.display_boxes[flag] = w
                g.keywords += " " + label.lower()
        g = s.group("Values")
        self.ispin(g, "disp_cd", "Checker density", 16, 1, 1024)
        self.dspin(g, "disp_exp", "Exposure", 0.0, -10.0, 10.0, 2, 0.1)
        self.dspin(g, "disp_gamma", "Gamma", 1.0, 0.01, 4.0, 2, 0.1)
        self.buttons(g, [
            ("Apply Values", "Send checker density / exposure / gamma to the UV Editor.",
             lambda: ops.set_display(checkerDensity=self.v("disp_cd"), exposure=self.v("disp_exp"),
                                     gamma=self.v("disp_gamma"))),
            ("Read From Editor", "Update these checkboxes from the open UV Editor.", self._read_display),
            ("Frame All", "Frame all UVs.", lambda: ops.set_display(frameAll=True)),
            ("Frame Selected", "Frame the selected UVs.", lambda: ops.set_display(frameSelected=True)),
            ("Checker Material", "Toggle a checker material on the selection (viewport).",
             lambda: checker_toggle.toggle()),
        ])

    def _display_toggle(self, flag, on, box):
        if self._loading:
            return
        self._run(lambda: ops.set_display(**{flag: on}), "Display " + box.text())
        if not self.last_ok:  # editor closed etc. -> put the checkbox back
            box.blockSignals(True)
            box.setChecked(not on)
            box.blockSignals(False)

    def _read_display(self):
        for flag, box in self.display_boxes.items():
            try:
                value = ops.get_display(flag)
            except RuntimeError:
                continue
            box.blockSignals(True)
            box.setChecked(bool(value))
            box.blockSignals(False)
        return "read {} settings".format(len(self.display_boxes))

    # ============================================================== filter
    def _apply_filter(self, text):
        self._filtering = True
        try:
            self._filter_sections(text.lower().split())
        finally:
            self._filtering = False

    def _filter_sections(self, words):
        for s in self.sections:
            if not words:
                s.setVisible(True)
                for g in s.groups:
                    g.setVisible(True)
                s.set_expanded(self._expanded.get(s.key, s.key in DEFAULT_OPEN))
                continue
            whole = all(w in s.keywords for w in words)
            hits = [g for g in s.groups if all(w in s.keywords + " " + g.keywords for w in words)]
            for g in s.groups:
                g.setVisible(whole or g in hits)
            s.setVisible(bool(whole or hits))
            if whole or hits:
                s.header.blockSignals(True)
                s.set_expanded(True)
                s._on_toggle(True)
                s.header.blockSignals(False)

    # ====================================================== selection status
    def _refresh_selection(self):
        try:
            self.status.setText(ops.selection_summary())
            combo = self.set_combo
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(ops.list_uv_sets())
            combo.setCurrentText(current)
            combo.blockSignals(False)
        except Exception:  # noqa - status line must never break the UI
            pass

    # ============================================================ settings
    def _save(self):
        if self._loading:
            return
        if not self.filter.text() and not self._filtering:
            self._expanded = {s.key: s.expanded() for s in self.sections}
        values = {}
        for key, (get, _) in self.fields.items():
            try:
                values[key] = get()
            except UVToolError:
                pass
        data = {"fields": values, "expanded": self._expanded, "popups": self.popups.isChecked()}
        cmds.optionVar(stringValue=(SETTINGS_VAR, json.dumps(data)))

    def _load(self):
        data = {}
        if cmds.optionVar(exists=SETTINGS_VAR):
            try:
                data = json.loads(cmds.optionVar(query=SETTINGS_VAR))
            except ValueError:
                data = {}
        for key, value in data.get("fields", {}).items():
            if key in self.fields:
                try:
                    self.fields[key][1](value)
                except Exception:  # noqa - ignore stale/invalid saved values
                    pass
        self._expanded = data.get("expanded", {})
        for s in self.sections:
            s.set_expanded(self._expanded.get(s.key, s.key in DEFAULT_OPEN))
        self.popups.setChecked(data.get("popups", True))

    def closeEvent(self, event):
        self._save()
        if self._job and cmds.scriptJob(exists=self._job):
            cmds.scriptJob(kill=self._job, force=True)
        self._job = None
        super(UVEditorPanel, self).closeEvent(event)


def show():
    global _window
    if _window is not None:
        try:
            _window.close()
            _window.deleteLater()
        except RuntimeError:
            pass
    _window = UVEditorPanel()
    _window.show()
    return _window
