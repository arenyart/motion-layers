# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style keyboard shortcuts registered cleanly for MotionLayers."""

import bpy

_ADDON_KEYMAPS: list[tuple[bpy.types.KeyMap, bpy.types.KeyMapItem]] = []


def register():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon if wm is not None else None
    if kc is None:
        return

    km = kc.keymaps.new(name="3D View", space_type="VIEW_3D")

    def add_kmi(op_id: str, key: str, value="PRESS", ctrl=False, alt=False, shift=False, **props):
        kmi = km.keymap_items.new(op_id, key, value, ctrl=ctrl, alt=alt, shift=shift)
        for k, v in props.items():
            setattr(kmi.properties, k, v)
        _ADDON_KEYMAPS.append((km, kmi))

    # Composition & Render Queue shortcuts (After Effects native!)
    add_kmi("motion_layers.comp_settings", "K", ctrl=True)
    add_kmi("motion_layers.add_to_render_queue", "M", ctrl=True)

    # Creation shortcuts
    add_kmi("motion_layers.add_layer", "Y", ctrl=True, layer_type="SOLID")
    add_kmi("motion_layers.add_layer", "Y", ctrl=True, alt=True, layer_type="ADJUSTMENT")
    add_kmi("motion_layers.add_layer", "T", ctrl=True, alt=True, shift=True, layer_type="TEXT")
    add_kmi("motion_layers.add_layer", "Y", ctrl=True, alt=True, shift=True, layer_type="NULL")

    # Split & timing
    add_kmi("motion_layers.split_layer", "D", ctrl=True, shift=True)
    add_kmi("motion_layers.trim_layer", "LEFT_BRACKET", action="MOVE_IN")
    add_kmi("motion_layers.trim_layer", "RIGHT_BRACKET", action="MOVE_OUT")
    add_kmi("motion_layers.trim_layer", "LEFT_BRACKET", alt=True, action="TRIM_IN")
    add_kmi("motion_layers.trim_layer", "RIGHT_BRACKET", alt=True, action="TRIM_OUT")

    # Easy Ease & Keyframe navigation
    add_kmi("motion_layers.easy_ease", "F9")
    add_kmi("motion_layers.jump_keyframe", "J", direction=-1)
    add_kmi("motion_layers.jump_keyframe", "K", direction=1)

    # Work area (Alt+B / Alt+N to avoid clashing with Blender Box Select B)
    add_kmi("motion_layers.set_work_area", "B", alt=True, bound="START")
    add_kmi("motion_layers.set_work_area", "N", alt=True, bound="END")

    # Property reveal shortcuts (Alt+Shift+P/S/R/T/A/U globally in 3D View; bare P/S/R/T/A/U also handled inside Motion Studio modal!)
    for key in ("P", "S", "R", "T", "A", "U"):
        add_kmi("motion_layers.reveal_property", key, alt=True, shift=True, prop_key=key)


def unregister():
    for km, kmi in _ADDON_KEYMAPS:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _ADDON_KEYMAPS.clear()
