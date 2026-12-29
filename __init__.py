# SPDX-License-Identifier: GPL-3.0-or-later
"""MotionLayers — Layer-based 2D/3D Motion Graphics Studio inside Blender (4.2 LTS – 5.3+)."""

import importlib
import traceback
import bpy
from bpy.props import StringProperty
from bpy.types import AddonPreferences

from . import (
    ae_studio_ui,
    aep_importer,
    animation,
    comp_manager,
    compat,
    effects_engine,
    exporter,
    fx_extras,
    geometry_shapes,
    gpu_timeline,
    gpu_viewer,
    keymaps,
    layer_manager,
    masks_engine,
    operators,
    panel_layout,
    panels,
    project_folders,
    properties,
    ram_cache,
    svg_importer,
    templates,
    text_animators,
    workspace_ui,
)

_SUBMODULES = (
    compat,
    geometry_shapes,
    text_animators,
    svg_importer,
    properties,
    masks_engine,
    layer_manager,
    fx_extras,
    effects_engine,
    comp_manager,
    animation,
    exporter,
    templates,
    aep_importer,
    panel_layout,
    project_folders,
    ram_cache,
    ae_studio_ui,
    gpu_timeline,
    gpu_viewer,
    operators,
    panels,
    workspace_ui,
    keymaps,
)

_RELOADED_ONCE = False


class MotionLayersPreferences(AddonPreferences):
    bl_idname = __package__ or "motion_layers"

    default_template_folder: StringProperty(
        name="Default Template Folder",
        description="Optional folder for reusable MotionLayers project templates",
        default="",
        subtype="DIR_PATH",
    )

    def draw(self, context):
        layout = self.layout
        layout.label(text="MotionLayers v2026.12.28 — 2D/3D Motion Graphics Studio", icon="SEQUENCE")
        layout.prop(self, "default_template_folder")
        layout.label(text="Click 'Motion Studio' in the top-right corner of Blender's Top Bar to launch.", icon="INFO")


def _safe_register_class(cls):
    try:
        bpy.utils.unregister_class(cls)
    except Exception:
        pass
    bpy.utils.register_class(cls)


def register():
    global _RELOADED_ONCE
    if _RELOADED_ONCE:
        for mod in _SUBMODULES:
            try:
                importlib.reload(mod)
            except Exception:
                traceback.print_exc()
    _RELOADED_ONCE = True

    _safe_register_class(MotionLayersPreferences)
    properties.register()
    operators.register()
    panels.register()
    workspace_ui.register()
    keymaps.register()
    layer_manager.register_handlers()


def unregister():
    layer_manager.unregister_handlers()
    keymaps.unregister()
    workspace_ui.unregister()
    panels.unregister()
    operators.unregister()
    properties.unregister()
    try:
        bpy.utils.unregister_class(MotionLayersPreferences)
    except Exception:
        pass


if __name__ == "__main__":
    register()
