# SPDX-License-Identifier: GPL-3.0-or-later
"""iPhone VCam: drive a Blender camera with an iPhone (ARKit) and see the render on it.

No top-level `import bpy` here: `net/` and `core/` (except runtime) must stay
importable by plain Python (pytest). Blender-only modules are imported in register().
"""

_modules = []


def register():
    from . import prefs
    from .core import runtime
    from .ui import panel, props

    _modules[:] = [prefs, props, panel, runtime]
    for module in _modules:
        module.register()


def unregister():
    for module in reversed(_modules):
        module.unregister()
    _modules.clear()
