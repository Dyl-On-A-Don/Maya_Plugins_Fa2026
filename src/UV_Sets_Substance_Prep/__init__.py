"""UV Editor Tools for Maya: one window with every UV tool and its settings.

    import UV_Sets_Substance_Prep as uvtk
    uvtk.show()                      # UV Editor Tools window
    uvtk.show_layout()               # full Layout Options window
    uvtk.uv_layout.layout()          # lay out the selection with saved settings
    uvtk.checker_toggle.toggle()     # hotkey-friendly checker on/off

Operations raise ``UVToolError`` (``uv_errors``) with a problem and a fix
instead of letting raw Maya errors through.
"""
__version__ = "2.0.0"

from .core import _common, uv_errors, uv_layout, uv_editor_ops, udim_texel  # noqa: F401
from .core.uv_errors import UVToolError  # noqa: F401
from .tools import checker_toggle  # noqa: F401


def show():
    """Open the UV Editor Tools window."""
    from .tools import uv_editor_panel
    return uv_editor_panel.show()


show_editor_panel = show  # old name, kept for existing shelf buttons


def show_layout():
    from .tools import uv_layout_ui
    return uv_layout_ui.show()


def install_uv_editor_menu():
    from .tools import uv_layout_ui
    return uv_layout_ui.install_uv_editor_menu()


def reload_all():
    """Developer helper: reload every module after editing, then reopen the window."""
    import importlib
    from .tools import uv_layout_ui, uv_editor_panel
    for module in (_common, uv_errors, uv_layout, checker_toggle, uv_editor_ops, udim_texel,
                   uv_layout_ui, uv_editor_panel):
        importlib.reload(module)
    uv_layout_ui.install_uv_editor_menu()
    return uv_editor_panel.show()
