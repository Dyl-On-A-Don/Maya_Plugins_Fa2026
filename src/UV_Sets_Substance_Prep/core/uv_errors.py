"""Readable exceptions for UV tools.

Every UV operation checks its inputs *before* calling Maya. When something is
wrong it raises ``UVToolError`` instead of letting Maya fail with a vague
"RuntimeError: ... # Error: ...". The exception says what was attempted, what
the problem is and how to fix it:

    try:
        ops.cut()
    except UVToolError as exc:
        print(exc.problem, exc.fix)

``maya_errors(action)`` converts any Maya error that still slips through into
a ``UVToolError`` with a hint based on the message.
"""
import contextlib
import re

import maya.cmds as cmds


class UVToolError(Exception):
    """A UV operation couldn't run. Carries ``action``, ``problem``, ``fix``
    and optional ``details`` (the raw Maya message, lists of bad items...)."""

    def __init__(self, action, problem, fix, details=""):
        self.action = action
        self.problem = problem
        self.fix = fix
        self.details = details
        super(UVToolError, self).__init__(self.message())

    def message(self):
        text = "{} can't run.\nProblem: {}\nHow to fix: {}".format(
            self.action, self.problem, self.fix)
        if self.details:
            text += "\nDetails: {}".format(self.details)
        return text

    def one_line(self):
        return "{}: {} -> {}".format(self.action, self.problem, self.fix)


# --------------------------------------------------------------------------- #
# Maya message -> hint
# --------------------------------------------------------------------------- #
_HINTS = (
    (r"non.?manifold|manifold",
     "The mesh has non-manifold geometry. Run 'Fix non-manifold' in the Selection "
     "section (or Mesh > Cleanup with 'Nonmanifold geometry' on), then try again."),
    (r"no (valid )?(uv|map)s?|has no uv|uv set .* does not exist|invalid uv set",
     "The mesh has no UVs in the current UV set. Create some first with a "
     "projection (Projections section), or switch to a UV set that has UVs."),
    (r"plug-?in|unknown command|cannot find procedure",
     "A Maya plug-in or script isn't available. Check that Unfold3D is loaded "
     "(Windows > Settings/Preferences > Plug-in Manager)."),
    (r"locked|read.?only|reference",
     "The node is locked or comes from a referenced file. Unlock it, or edit it "
     "in the source file, or import the reference."),
    (r"nothing selected|no (objects|components) selected|selection",
     "Check the selection: select the meshes, faces, edges or UVs the tool needs."),
    (r"construction history|history",
     "The mesh history may be broken. Try Edit > Delete by Type > History on the mesh."),
)


def hint_for(maya_message):
    text = maya_message.lower()
    for pattern, hint in _HINTS:
        if re.search(pattern, text):
            return hint
    return ("Maya rejected the command. Check the Script Editor for the full message, "
            "then check the selection and the settings for this tool.")


@contextlib.contextmanager
def maya_errors(action):
    """Re-raise Maya RuntimeErrors / bad values as UVToolError with a hint."""
    try:
        yield
    except UVToolError:
        raise
    except (RuntimeError, ValueError, TypeError) as exc:
        msg = str(exc).strip() or exc.__class__.__name__
        raise UVToolError(action, "Maya reported: " + msg.splitlines()[0], hint_for(msg), msg)


# --------------------------------------------------------------------------- #
# Validators (each raises UVToolError with a specific fix)
# --------------------------------------------------------------------------- #
def require(condition, action, problem, fix, details=""):
    if not condition:
        raise UVToolError(action, problem, fix, details)


def require_range(action, label, value, lo=None, hi=None):
    if lo is not None and value < lo or hi is not None and value > hi:
        bounds = "between {} and {}".format(lo, hi) if lo is not None and hi is not None else (
            "at least {}".format(lo) if lo is not None else "at most {}".format(hi))
        raise UVToolError(action, "{} is {}, which is out of range.".format(label, value),
                          "Set {} to a value {}.".format(label, bounds))


def require_plugin(action, plugin="Unfold3D"):
    if cmds.pluginInfo(plugin, query=True, loaded=True):
        return
    try:
        cmds.loadPlugin(plugin, quiet=True)
    except RuntimeError as exc:
        raise UVToolError(action, "The '{}' plug-in is not loaded and could not be loaded.".format(plugin),
                          "Open Windows > Settings/Preferences > Plug-in Manager, find {0}.mll and tick "
                          "'Loaded' (and 'Auto load').".format(plugin), str(exc))


def require_valid_name(action, name, what="UV set name"):
    require(bool(name), action, "The {} is empty.".format(what), "Type a name in the field.")
    require(re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name) is not None, action,
            "'{}' is not a valid {}.".format(name, what),
            "Use only letters, numbers and underscores, and don't start with a number "
            "(e.g. 'lightmap' or 'uv_2').")
