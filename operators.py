# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender Operators for MotionLayers (layers, effects, presets, shortcuts, workspace, export, templates)."""

import uuid
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, StringProperty
from bpy.types import Operator

from . import animation, effects_engine, layer_manager, properties
from .properties import (
    EFFECT_ENUM_ITEMS,
    EFFECT_LABEL_MAP,
    EXPORT_FORMAT_ITEMS,
    LAYER_TYPE_ITEMS,
    SHAPE_KIND_ITEMS,
)


# ---------------------------------------------------------------------------
# Layer Creation & Management Operators
# ---------------------------------------------------------------------------

class ML_OT_add_layer(Operator):
    """Add a new MotionLayer to the composition"""
    bl_idname = "motion_layers.add_layer"
    bl_label = "Add Layer"
    bl_options = {"REGISTER", "UNDO"}

    layer_type: EnumProperty(name="Layer Type", items=LAYER_TYPE_ITEMS, default="TEXT")
    shape_kind: EnumProperty(name="Shape", items=SHAPE_KIND_ITEMS, default="ROUNDED_RECT")
    is_3d: BoolProperty(name="Start as 3D Layer", default=False)
    name: StringProperty(name="Name", default="")

    def execute(self, context):
        kwargs = {}
        if self.layer_type == "SHAPE":
            kwargs["shape_kind"] = self.shape_kind
        layer = layer_manager.create_layer(
            context.scene,
            self.layer_type,
            name=self.name or None,
            is_3d=self.is_3d,
            **kwargs,
        )
        self.report({"INFO"}, f"Added {layer.layer_type.title()} layer '{layer.name}'")
        return {"FINISHED"}


class ML_OT_add_media_layer(Operator):
    """Import an Image or Video file as a new MotionLayer"""
    bl_idname = "motion_layers.add_media_layer"
    bl_label = "Import Media Layer"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    layer_type: EnumProperty(
        items=[("IMAGE", "Image", ""), ("VIDEO", "Video", "")],
        default="IMAGE",
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        import os
        fname = os.path.splitext(os.path.basename(self.filepath))[0] or self.layer_type.title()
        layer = layer_manager.create_layer(
            context.scene,
            self.layer_type,
            name=fname,
            media_path=self.filepath,
        )
        self.report({"INFO"}, f"Imported {self.layer_type.lower()} layer '{layer.name}'")
        return {"FINISHED"}


class ML_OT_delete_layer(Operator):
    """Delete the selected MotionLayer"""
    bl_idname = "motion_layers.delete_layer"
    bl_label = "Delete Layer"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        if layer_manager.delete_layer(context.scene, idx):
            return {"FINISHED"}
        return {"CANCELLED"}


class ML_OT_duplicate_layer(Operator):
    """Duplicate the active MotionLayer (Ctrl+D)"""
    bl_idname = "motion_layers.duplicate_layer"
    bl_label = "Duplicate Layer"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        dup = layer_manager.duplicate_layer(context.scene, idx)
        return {"FINISHED"} if dup is not None else {"CANCELLED"}


class ML_OT_move_layer(Operator):
    """Move active layer up or down in the stacking order"""
    bl_idname = "motion_layers.move_layer"
    bl_label = "Reorder Layer"
    bl_options = {"REGISTER", "UNDO"}

    direction: EnumProperty(items=[("UP", "Up", ""), ("DOWN", "Down", "")], default="UP")

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index
        target = idx - 1 if self.direction == "UP" else idx + 1
        if layer_manager.reorder_layer(context.scene, idx, target):
            return {"FINISHED"}
        return {"CANCELLED"}


class ML_OT_split_layer(Operator):
    """Split active layer at playhead (Ctrl+Shift+D)"""
    bl_idname = "motion_layers.split_layer"
    bl_label = "Split Layer at Playhead"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        ml = context.scene.motion_layers
        dup = layer_manager.split_layer_at_frame(context.scene, ml.active_layer_index)
        if dup is None:
            self.report({"WARNING"}, "Playhead must be inside the layer's In/Out range to split")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Split layer at frame {context.scene.frame_current}")
        return {"FINISHED"}


class ML_OT_edit_text_inline(Operator):
    """Live edit a Text layer's words directly from the Viewer (double-click)"""
    bl_idname = "motion_layers.edit_text_inline"
    bl_label = "Edit Text Layer"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)
    new_text: StringProperty(name="Text", default="")

    def invoke(self, context, event):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        if not (0 <= idx < len(ml.layers)) or ml.layers[idx].layer_type != "TEXT":
            return {"CANCELLED"}
        self.layer_index = idx
        self.new_text = ml.layers[idx].text_body
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        layout.label(text="Edit live text (effects, keyframes & 3D position stay intact):", icon="FONT_DATA")
        layout.prop(self, "new_text", text="")

    def execute(self, context):
        ml = context.scene.motion_layers
        if 0 <= self.layer_index < len(ml.layers):
            layer = ml.layers[self.layer_index]
            layer.text_body = self.new_text
            layer_manager.rebuild_layer_geometry(context.scene, layer)
            return {"FINISHED"}
        return {"CANCELLED"}


class ML_OT_edit_color_popup(Operator):
    """Open Blender's color wheel to edit a layer or effect color swatch"""
    bl_idname = "motion_layers.edit_color_popup"
    bl_label = "Pick Color"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)
    effect_index: IntProperty(default=-1)
    prop_name: StringProperty(default="text_color")

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=240)

    def draw(self, context):
        layout = self.layout
        ml = context.scene.motion_layers
        if self.prop_name == "gp_brush_color" and hasattr(ml, "gp_brush_color"):
            layout.label(text="Paint Brush Color", icon="BRUSH_DATA")
            layout.template_color_picker(ml, "gp_brush_color", value_slider=True)
            layout.prop(ml, "gp_brush_color", text="")
            return
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        if not (0 <= idx < len(ml.layers)):
            return
        layer = ml.layers[idx]
        if self.effect_index >= 0 and self.effect_index < len(layer.effects):
            target = layer.effects[self.effect_index]
            layout.label(text=f"{target.name} — {self.prop_name}", icon="COLOR")
        else:
            target = layer
            layout.label(text=f"{layer.name} — Color", icon="COLOR")
        if hasattr(target, self.prop_name):
            layout.template_color_picker(target, self.prop_name, value_slider=True)
            layout.prop(target, self.prop_name, text="")
            subpath = (
                animation.effect_prop_subpath(self.effect_index, self.prop_name)
                if self.effect_index >= 0
                else self.prop_name
            )
            is_at = animation.has_keyframe_at_frame(context.scene, idx, subpath, context.scene.frame_current)
            op = layout.operator(
                "motion_layers.keyframe_property",
                text="Remove Color Keyframe" if is_at else "Keyframe Color at Playhead",
                icon="KEYFRAME_HLT" if is_at else "KEYFRAME",
            )
            op.layer_index = idx
            op.prop_name = subpath

    def execute(self, context):
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Timing, Work Area & After Effects Shortcuts
# ---------------------------------------------------------------------------

class ML_OT_trim_layer(Operator):
    """Trim or align the active layer's In/Out point to the current playhead ([ / ] / Alt+[ / Alt+])"""
    bl_idname = "motion_layers.trim_layer"
    bl_label = "Trim / Move Layer Timing"
    bl_options = {"REGISTER", "UNDO"}

    action: EnumProperty(
        items=[
            ("TRIM_IN", "Trim In Point", ""),
            ("TRIM_OUT", "Trim Out Point", ""),
            ("MOVE_IN", "Move Start to Playhead", ""),
            ("MOVE_OUT", "Move End to Playhead", ""),
        ],
        default="TRIM_IN",
    )

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        cur = context.scene.frame_current
        dur = max(1, layer.out_frame - layer.in_frame)
        if self.action == "TRIM_IN":
            layer.in_frame = min(cur, layer.out_frame)
        elif self.action == "TRIM_OUT":
            layer.out_frame = max(cur, layer.in_frame)
        elif self.action == "MOVE_IN":
            layer.in_frame = cur
            layer.out_frame = cur + dur
        elif self.action == "MOVE_OUT":
            layer.out_frame = cur
            layer.in_frame = cur - dur
        layer_manager.sync_all_visibility(context.scene)
        return {"FINISHED"}


class ML_OT_set_work_area(Operator):
    """Set Blender Preview Range / Work Area start (B) or end (N) to playhead"""
    bl_idname = "motion_layers.set_work_area"
    bl_label = "Set Work Area Bound"
    bl_options = {"REGISTER", "UNDO"}

    bound: EnumProperty(items=[("START", "Start (B)", ""), ("END", "End (N)", "")], default="START")

    def execute(self, context):
        scene = context.scene
        scene.use_preview_range = True
        if self.bound == "START":
            scene.frame_preview_start = scene.frame_current
            if scene.frame_preview_end < scene.frame_preview_start:
                scene.frame_preview_end = scene.frame_end
        else:
            scene.frame_preview_end = scene.frame_current
            if scene.frame_preview_start > scene.frame_preview_end:
                scene.frame_preview_start = scene.frame_start
        return {"FINISHED"}


class ML_OT_reveal_property(Operator):
    """After Effects P / S / R / T / A / U / All shortcut to reveal transform properties in timeline"""
    bl_idname = "motion_layers.reveal_property"
    bl_label = "Reveal Layer Property"
    bl_options = {"REGISTER", "UNDO"}

    prop_key: EnumProperty(
        items=[
            ("ALL", "All Transform Properties", ""),
            ("P", "Position (P)", ""),
            ("S", "Scale (S)", ""),
            ("R", "Rotation (R)", ""),
            ("T", "Opacity (T)", ""),
            ("A", "Anchor Point (A)", ""),
            ("M", "Masks (M)", ""),
            ("F", "Mask Feather (F)", ""),
            ("E", "Effects (E)", ""),
            ("U", "Animated Properties (U)", ""),
        ],
        default="P",
    )
    additive: BoolProperty(
        name="Additive (Shift)",
        description="Toggle property alongside already visible properties instead of soloing",
        default=False,
    )

    def execute(self, context):
        ml = context.scene.motion_layers
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = ml.active_layer_index

        mapping = {
            "A": "show_anchor",
            "P": "show_position",
            "S": "show_scale",
            "R": "show_rotation",
            "T": "show_opacity",
            "M": "show_masks",
            "F": "show_masks",
            "E": "show_effects",
        }

        if self.prop_key == "F" and getattr(layer, "masks", None):
            for m in layer.masks:
                m.expanded = True

        if self.prop_key == "ALL":
            layer.expanded = True
            layer.show_animated_only = False
            for attr in mapping.values():
                setattr(layer, attr, True)
            layer.show_trim = (layer.layer_type == "SHAPE")
            layer.show_effects = (len(layer.effects) > 0)
            layer.show_masks = (len(layer.masks) > 0)
            return {"FINISHED"}

        if self.prop_key == "U":
            def _reveal_animated_on_layer(target_layer, target_idx: int) -> bool:
                subpaths = animation.get_animated_layer_subpaths(context.scene, target_idx)
                if not subpaths:
                    return False
                has_p = "position" in subpaths
                has_s = "scale" in subpaths
                has_r = "rotation" in subpaths
                has_t = "opacity" in subpaths
                has_a = "anchor_point" in subpaths
                has_tr = ("trim_end" in subpaths) or ("trim_start" in subpaths)
                has_fx = any(sp.startswith("effects[") for sp in subpaths)
                has_m = any(sp.startswith("masks[") for sp in subpaths)

                target_layer.expanded = True
                target_layer.show_animated_only = True
                target_layer.show_position = has_p
                target_layer.show_scale = has_s
                target_layer.show_rotation = has_r
                target_layer.show_opacity = has_t
                target_layer.show_anchor = has_a
                target_layer.show_trim = has_tr
                target_layer.show_effects = has_fx
                target_layer.show_masks = has_m
                return True

            from . import workspace_ui
            active_subpaths = animation.get_animated_layer_subpaths(context.scene, idx)
            if active_subpaths:
                # AE behavior: pressing U again when already showing animated-only collapses cleanly!
                if layer.expanded and getattr(layer, "show_animated_only", False):
                    layer.expanded = False
                    layer.show_animated_only = False
                    workspace_ui._UI_STATE.set_status(f"Collapsed '{layer.name}' (U)")
                else:
                    _reveal_animated_on_layer(layer, idx)
                    workspace_ui._UI_STATE.set_status(
                        f"Revealed {len(active_subpaths)} animated property(s) on '{layer.name}' (U)"
                    )
                return {"FINISHED"}

            # If active layer has no keyframes, check all other layers in the composition (AE-style!)
            animated_layers = [
                (li, lyr) for li, lyr in enumerate(ml.layers)
                if animation.layer_has_any_keyframes(context.scene, li)
            ]
            if not animated_layers:
                msg = "No keyframes yet — click any Stopwatch icon (Transform, Effect, or Text Animator) to animate"
                workspace_ui._UI_STATE.set_status(msg)
                self.report({"INFO"}, msg)
                return {"FINISHED"}

            all_already_open = all(l.expanded and getattr(l, "show_animated_only", False) for _, l in animated_layers)
            if all_already_open:
                for _, l in animated_layers:
                    l.expanded = False
                    l.show_animated_only = False
                workspace_ui._UI_STATE.set_status("Collapsed all animated layers (U)")
            else:
                for li, l in animated_layers:
                    _reveal_animated_on_layer(l, li)
                workspace_ui._UI_STATE.set_status(f"Revealed animated properties across {len(animated_layers)} layer(s) (U)")
            return {"FINISHED"}

        target_attr = mapping[self.prop_key]
        layer.show_animated_only = False
        if self.additive:
            if not layer.expanded:
                layer.expanded = True
                for attr in mapping.values():
                    setattr(layer, attr, False)
                setattr(layer, target_attr, True)
            else:
                new_state = not getattr(layer, target_attr)
                setattr(layer, target_attr, new_state)
                if not any(getattr(layer, a) for a in mapping.values()):
                    layer.expanded = False
            return {"FINISHED"}

        # Exclusive solo toggle (press once to solo, press same key again to collapse)
        already_solo = layer.expanded and getattr(layer, target_attr) and not any(
            getattr(layer, attr) for k, attr in mapping.items() if k != self.prop_key
        )
        for attr in mapping.values():
            setattr(layer, attr, False)
        layer.show_trim = False
        if already_solo:
            layer.expanded = False
        else:
            layer.expanded = True
            setattr(layer, target_attr, True)
        return {"FINISHED"}


class ML_OT_toggle_stopwatch(Operator):
    """Toggle keyframe animation stopwatch on a layer property"""
    bl_idname = "motion_layers.toggle_stopwatch"
    bl_label = "Toggle Stopwatch"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)
    prop_name: StringProperty(default="position")

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        active = animation.toggle_property_stopwatch(context.scene, idx, self.prop_name)
        state = "enabled" if active else "cleared"
        self.report({"INFO"}, f"Animation {state} on {self.prop_name}")
        return {"FINISHED"}


class ML_OT_keyframe_property(Operator):
    """Insert or remove a keyframe at the current playhead for a layer property"""
    bl_idname = "motion_layers.keyframe_property"
    bl_label = "Toggle Keyframe"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(default=-1)
    prop_name: StringProperty(default="position")

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        cur = context.scene.frame_current
        if animation.has_keyframe_at_frame(context.scene, idx, self.prop_name, cur):
            animation.delete_layer_keyframe_at_frame(context.scene, idx, self.prop_name, cur)
        else:
            animation.insert_layer_keyframe(context.scene, idx, self.prop_name, cur)
        return {"FINISHED"}


class ML_OT_easy_ease(Operator):
    """Apply smooth Easy Ease (F9) to keyframes on the active layer"""
    bl_idname = "motion_layers.easy_ease"
    bl_label = "Easy Ease (F9)"
    bl_options = {"REGISTER", "UNDO"}

    all_layers: BoolProperty(default=False)

    def execute(self, context):
        ml = context.scene.motion_layers
        idx = None if self.all_layers else ml.active_layer_index
        count = animation.apply_easy_ease(context.scene, layer_index=idx)
        self.report({"INFO"}, f"Easy Eased {count} keyframe(s)")
        return {"FINISHED"}


class ML_OT_jump_keyframe(Operator):
    """Jump playhead to Previous (J) or Next (K) keyframe"""
    bl_idname = "motion_layers.jump_keyframe"
    bl_label = "Jump to Keyframe"

    direction: IntProperty(default=1)

    def execute(self, context):
        target = animation.jump_to_adjacent_keyframe(context.scene, self.direction)
        return {"FINISHED"} if target is not None else {"CANCELLED"}


# ---------------------------------------------------------------------------
# Effects & Animation Presets Operators
# ---------------------------------------------------------------------------

class ML_OT_add_effect(Operator):
    """Add a GPU shader/compositor effect to the active layer"""
    bl_idname = "motion_layers.add_effect"
    bl_label = "Add Effect"
    bl_options = {"REGISTER", "UNDO"}

    effect_type: EnumProperty(name="Effect", items=EFFECT_ENUM_ITEMS, default="GLOW")

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            self.report({"WARNING"}, "Select a layer first")
            return {"CANCELLED"}
        eff = layer.effects.add()
        eff.uid = uuid.uuid4().hex[:8]
        eff.effect_type = self.effect_type
        eff.name = EFFECT_LABEL_MAP.get(self.effect_type, self.effect_type.title())
        properties.apply_effect_defaults(eff)
        layer.active_effect_index = len(layer.effects) - 1
        layer.effects_enabled = True
        effects_engine.rebuild_layer_material(context.scene, layer)
        self.report({"INFO"}, f"Added '{eff.name}' to '{layer.name}'")
        return {"FINISHED"}


class ML_OT_remove_effect(Operator):
    """Remove an effect from the active layer"""
    bl_idname = "motion_layers.remove_effect"
    bl_label = "Remove Effect"
    bl_options = {"REGISTER", "UNDO"}

    effect_index: IntProperty(default=-1)

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = layer.active_effect_index if self.effect_index < 0 else self.effect_index
        if 0 <= idx < len(layer.effects):
            old_cnt = len(layer.effects)
            layer.effects.remove(idx)
            animation.remap_effect_fcurves_for_remove(context.scene, context.scene.motion_layers.active_layer_index, old_cnt, idx)
            layer.active_effect_index = min(idx, max(0, len(layer.effects) - 1))
            effects_engine.rebuild_layer_material(context.scene, layer)
            return {"FINISHED"}
        return {"CANCELLED"}


class ML_OT_move_effect(Operator):
    """Move an effect up or down in the effect stack"""
    bl_idname = "motion_layers.move_effect"
    bl_label = "Reorder Effect"
    bl_options = {"REGISTER", "UNDO"}

    effect_index: IntProperty(default=0)
    direction: EnumProperty(items=[("UP", "Up", ""), ("DOWN", "Down", "")], default="UP")

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = self.effect_index
        target = idx - 1 if self.direction == "UP" else idx + 1
        if 0 <= idx < len(layer.effects) and 0 <= target < len(layer.effects):
            layer.effects.move(idx, target)
            animation.remap_effect_fcurves_for_move(context.scene, context.scene.motion_layers.active_layer_index, len(layer.effects), idx, target)
            layer.active_effect_index = target
            effects_engine.rebuild_layer_material(context.scene, layer)
            return {"FINISHED"}
        return {"CANCELLED"}


class ML_OT_apply_preset(Operator):
    """Apply a one-click Animation Preset to the active layer at the current playhead"""
    bl_idname = "motion_layers.apply_preset"
    bl_label = "Apply Animation Preset"
    bl_options = {"REGISTER", "UNDO"}

    preset_id: StringProperty(default="POP_IN")
    duration: IntProperty(default=24, min=4, max=240)

    def execute(self, context):
        ml = context.scene.motion_layers
        if animation.apply_animation_preset(context.scene, ml.active_layer_index, self.preset_id, self.duration):
            self.report({"INFO"}, f"Applied preset '{self.preset_id}'")
            return {"FINISHED"}
        self.report({"WARNING"}, "Select a layer first")
        return {"CANCELLED"}


# ---------------------------------------------------------------------------
# Workspace Switcher & Keyboard Shortcuts Help
# ---------------------------------------------------------------------------

class ML_OT_switch_mode(Operator):
    """Toggle between your own Blender layout and the Motion Studio layer workspace"""
    bl_idname = "motion_layers.switch_mode"
    bl_label = "Switch Blender / Motion Studio"

    target_mode: EnumProperty(
        items=[("BLENDER", "Blender", "Restore your Blender layout"), ("STUDIO", "Motion Studio", "Open Motion Studio layer workspace")],
        default="STUDIO",
    )

    def execute(self, context):
        from . import workspace_ui
        if self.target_mode == "STUDIO":
            workspace_ui.enter_motion_studio(context)
        else:
            workspace_ui.exit_motion_studio(context)
        return {"FINISHED"}


class ML_OT_show_shortcuts(Operator):
    """Show the MotionLayers keyboard shortcuts cheat sheet"""
    bl_idname = "motion_layers.show_shortcuts"
    bl_label = "MotionLayers Keyboard Shortcuts"

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=440)

    def draw(self, context):
        layout = self.layout
        layout.label(text="MotionLayers — Keyboard Shortcuts", icon="KEYINGSET")
        layout.separator()
        shortcuts = [
            ("Ctrl + N", "New Composition"),
            ("Ctrl + K", "Composition Settings (Size, FPS, Duration, Background)"),
            ("Ctrl + M", "Add Current Composition to Render Queue"),
            ("Ctrl + Shift + C", "Pre-Compose active layer into a nested Comp"),
            ("P / S / R / T / A", "Reveal Position / Scale / Rotation / Opacity / Anchor"),
            ("U", "Reveal all animated properties on active layer"),
            ("F9", "Easy Ease keyframes on active layer"),
            ("J / K", "Jump to Previous / Next keyframe"),
            ("Ctrl + Y", "New Solid Layer"),
            ("Ctrl + Alt + Y", "New Adjustment Layer"),
            ("Ctrl + Alt + Shift + T", "New Text Layer"),
            ("Ctrl + Alt + Shift + Y", "New Null Layer"),
            ("Ctrl + Shift + D", "Split active layer at playhead"),
            ("[  /  ]", "Align layer start / end to playhead"),
            ("Alt + [  /  Alt + ]", "Trim layer In / Out to playhead"),
            ("B  /  N", "Set Work Area (Preview Range) Start / End"),
            ("Ctrl + Click Timecode", "Toggle SMPTE Timecode <-> Frame Numbers"),
            ("Double-Click Text", "Edit live text directly in Viewer"),
        ]
        for keys, desc in shortcuts:
            row = layout.row()
            row.scale_y = 0.9
            split = row.split(factor=0.38)
            split.label(text=keys)
            split.label(text=desc)

    def execute(self, context):
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Export & Templates Operators
# ---------------------------------------------------------------------------

class ML_OT_export_comp(Operator):
    """Render and export the active Composition using Blender's native Render & Output settings"""
    bl_idname = "motion_layers.export_comp"
    bl_label = "Render & Export"

    render_mode: EnumProperty(
        name="Render Mode",
        items=[
            ("AUTO", "Auto", "Use current output format mode"),
            ("FRAME", "Current Frame (F12)", "Render current frame as still image"),
            ("ANIMATION", "Animation (Ctrl+F12)", "Render frame range / work area"),
        ],
        default="AUTO",
    )

    def execute(self, context):
        from . import exporter, workspace_ui
        ok, msg = exporter.render_composition(context.scene, mode=self.render_mode, interactive=True)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_save_template(Operator):
    """Save current composition and 3D scene as a reusable project template"""
    bl_idname = "motion_layers.save_template"
    bl_label = "Save as Template"

    def execute(self, context):
        from . import templates
        ok, msg = templates.save_current_as_template(context.scene)
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_load_template(Operator):
    """Load a saved MotionLayers template as a new project"""
    bl_idname = "motion_layers.load_template"
    bl_label = "Open Template"

    template_path: StringProperty(default="")

    def execute(self, context):
        from . import templates
        ok, msg = templates.open_template(self.template_path)
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_import_aep(Operator):
    """Import an Adobe After Effects Project (.aep / .aet / .aepx) natively into MotionLayers"""
    bl_idname = "motion_layers.import_aep"
    bl_label = "Import After Effects Project (.aep / .aepx)"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.aep;*.aet;*.aepx", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.filepath:
            self.report({"WARNING"}, "No After Effects file selected")
            return {"CANCELLED"}
        from . import aep_importer, ram_cache, workspace_ui
        ram_cache.clear_all_caches()
        ok, msg, _report = aep_importer.import_aep_into_blender(context, self.filepath)
        try:
            workspace_ui._UI_STATE.set_status(msg)
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_import_svg(Operator):
    """Import a scalable SVG vector graphic / logo (.svg) as crisp 2D/3D vector curves"""
    bl_idname = "motion_layers.import_svg"
    bl_label = "Import SVG Vector Logo (.svg)"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.svg", options={"HIDDEN"})
    separate_layers: BoolProperty(
        name="Import Shapes as Separate Layers",
        description="Split each SVG shape into its own independently animatable layer (like AE 'Create Shapes from Vector Layer')",
        default=False,
    )
    fit_percent: FloatProperty(
        name="Fit to Comp %",
        description="Initial logo size relative to the composition frame",
        default=55.0,
        min=5.0,
        max=100.0,
        subtype="PERCENTAGE",
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "separate_layers")
        layout.prop(self, "fit_percent")

    def execute(self, context):
        if not self.filepath:
            self.report({"WARNING"}, "No SVG file selected")
            return {"CANCELLED"}
        from . import ram_cache, svg_importer, workspace_ui
        ram_cache.clear_all_caches()
        ok, msg, _layers = svg_importer.import_svg_into_scene(
            context.scene,
            self.filepath,
            separate_layers=bool(self.separate_layers),
            fit_fraction=max(0.05, min(1.0, float(self.fit_percent) / 100.0)),
        )
        try:
            workspace_ui._UI_STATE.set_status(msg)
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_export_aep(Operator):
    """Export MotionLayers compositions to After Effects (.aep binary, .aepx XML, or .jsx ExtendScript)"""
    bl_idname = "motion_layers.export_aep"
    bl_label = "Export After Effects Project (.aep / .aepx / .jsx)"

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.aepx;*.aep;*.jsx", options={"HIDDEN"})
    export_format: EnumProperty(
        name="Format",
        items=[
            ("AEPX", "After Effects XML (.aepx)", "XML After Effects project file"),
            ("AEP", "After Effects Binary (.aep)", "Binary RIFX After Effects project file"),
            ("JSX", "After Effects Script (.jsx)", "ExtendScript — run via File > Scripts > Run Script File in any AE version"),
        ],
        default="AEPX",
    )
    all_comps: BoolProperty(
        name="All Compositions",
        description="Export all MotionLayers compositions (including nested Pre-Comps)",
        default=True,
    )

    def invoke(self, context, event):
        ext = {"AEPX": ".aepx", "AEP": ".aep", "JSX": ".jsx"}.get(self.export_format, ".aepx")
        if not self.filepath:
            sc_name = getattr(getattr(context, "scene", None), "name", "MotionLayers")
            safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in sc_name).strip() or "MotionLayers"
            self.filepath = f"{safe}{ext}"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.filepath:
            self.report({"WARNING"}, "No export file path selected")
            return {"CANCELLED"}
        from . import aep_importer, workspace_ui
        ok, msg, _rep = aep_importer.export_blender_to_aep(
            context, self.filepath, export_format=self.export_format, all_comps=self.all_comps
        )
        try:
            workspace_ui._UI_STATE.set_status(msg)
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_new_composition(Operator):
    """Create a new After Effects-style Composition (Ctrl+N)"""
    bl_idname = "motion_layers.new_composition"
    bl_label = "New Composition"
    bl_options = {"REGISTER", "UNDO"}

    comp_name: StringProperty(name="Composition Name", default="Comp 2")
    width: IntProperty(name="Width", default=1920, min=64, max=8192)
    height: IntProperty(name="Height", default=1080, min=64, max=8192)
    fps: IntProperty(name="Frame Rate (fps)", default=30, min=1, max=120)
    duration_frames: IntProperty(name="Duration (Frames)", default=150, min=1, max=100000)

    def invoke(self, context, event):
        from . import comp_manager
        self.comp_name = comp_manager._next_comp_name("Comp")
        if context.scene is not None:
            self.width = int(context.scene.render.resolution_x)
            self.height = int(context.scene.render.resolution_y)
            self.fps = int(context.scene.render.fps)
            self.duration_frames = max(30, int(context.scene.frame_end - context.scene.frame_start + 1))
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        from . import comp_manager
        sc = comp_manager.create_composition(
            context,
            name=self.comp_name,
            width=self.width,
            height=self.height,
            fps=self.fps,
            duration_frames=self.duration_frames,
            switch=True,
        )
        self.report({"INFO"}, f"Created Composition '{sc.name}' ({self.width}x{self.height} @ {self.fps}fps)")
        return {"FINISHED"}


class ML_OT_precompose_layer(Operator):
    """Pre-Compose the active layer into a nested Composition (Ctrl+Shift+C)"""
    bl_idname = "motion_layers.precompose_layer"
    bl_label = "Pre-Compose Layer"
    bl_options = {"REGISTER", "UNDO"}

    comp_name: StringProperty(name="New Composition Name", default="Pre-Comp 1")
    open_new_comp: BoolProperty(name="Open New Composition", default=False)

    def invoke(self, context, event):
        from . import comp_manager
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            self.report({"WARNING"}, "Select a layer to Pre-Compose first")
            return {"CANCELLED"}
        self.comp_name = comp_manager._next_comp_name(f"{layer.name} Comp")
        return context.window_manager.invoke_props_dialog(self, width=340)

    def execute(self, context):
        from . import comp_manager
        pre_layer, child_scene, msg = comp_manager.precompose_active_layer(
            context,
            name=self.comp_name,
            open_new_comp=self.open_new_comp,
        )
        self.report({"INFO"} if pre_layer is not None else {"WARNING"}, msg)
        return {"FINISHED"} if pre_layer is not None else {"CANCELLED"}


_COMP_PRESET_DIMS = {
    "HD_1080": (1920, 1080),
    "UHD_4K": (3840, 2160),
    "VERTICAL": (1080, 1920),
    "SQUARE": (1080, 1080),
    "HD_720": (1280, 720),
}


def _on_comp_preset_update(self, context):
    dims = _COMP_PRESET_DIMS.get(self.preset)
    if dims is not None:
        self.width, self.height = dims


class ML_OT_comp_settings(Operator):
    """Edit the active Composition's Name, Resolution, Frame Rate, Duration & Background Color (Ctrl+K)"""
    bl_idname = "motion_layers.comp_settings"
    bl_label = "Composition Settings"
    bl_options = {"REGISTER", "UNDO"}

    comp_name: StringProperty(name="Composition Name", default="Comp 1")
    preset: EnumProperty(
        name="Preset",
        items=[
            ("CUSTOM", "Custom", "Custom pixel dimensions"),
            ("HD_1080", "HDTV 1080 (1920 x 1080)", "Standard 16:9 Full HD"),
            ("UHD_4K", "4K UHD (3840 x 2160)", "Ultra HD 16:9 4K"),
            ("VERTICAL", "Vertical 9:16 (1080 x 1920)", "Reels / Shorts / TikTok vertical"),
            ("SQUARE", "Square 1:1 (1080 x 1080)", "Square social feed"),
            ("HD_720", "HD 720p (1280 x 720)", "Compact 16:9 HD"),
        ],
        default="HD_1080",
        update=_on_comp_preset_update,
    )
    width: IntProperty(name="Width", default=1920, min=64, max=8192, subtype="PIXEL")
    height: IntProperty(name="Height", default=1080, min=64, max=8192, subtype="PIXEL")
    fps: IntProperty(name="Frame Rate (fps)", default=30, min=1, max=120)
    start_frame: IntProperty(name="Start Frame", default=1, min=-100000, max=100000)
    duration_frames: IntProperty(name="Duration (Frames)", default=120, min=1, max=100000)
    bg_color: FloatVectorProperty(
        name="Background Color",
        subtype="COLOR",
        size=3,
        min=0.0,
        max=1.0,
        default=(0.015, 0.016, 0.022),
    )
    transparent_bg: BoolProperty(name="Transparent Background (Alpha)", default=False)
    color_depth_bpc: EnumProperty(
        name="Color Depth",
        items=properties.COLOR_DEPTH_BPC_ITEMS,
        default="8",
    )

    def invoke(self, context, event):
        from . import comp_manager, exporter
        scene = context.scene
        if scene is not None:
            self.comp_name = scene.name
            w = int(scene.render.resolution_x)
            h = int(scene.render.resolution_y)
            matched = "CUSTOM"
            for pid, (pw, ph) in _COMP_PRESET_DIMS.items():
                if w == pw and h == ph:
                    matched = pid
                    break
            self.preset = matched
            self.width = w
            self.height = h
            self.fps = max(1, int(scene.render.fps))
            self.start_frame = int(scene.frame_start)
            self.duration_frames = max(1, int(scene.frame_end - scene.frame_start + 1))
            self.bg_color = comp_manager.get_comp_background_color(scene)
            self.transparent_bg = bool(scene.render.film_transparent)
            self.color_depth_bpc = exporter.get_project_bpc(scene)
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        from . import ae_studio_ui
        layout = self.layout
        layout.prop(self, "comp_name")
        layout.separator()
        layout.prop(self, "preset")
        row = layout.row(align=True)
        row.prop(self, "width")
        row.prop(self, "height")
        layout.prop(self, "fps")
        layout.separator()
        row2 = layout.row(align=True)
        row2.prop(self, "start_frame")
        row2.prop(self, "duration_frames")
        dur_sec = float(self.duration_frames) / max(1, int(self.fps))
        tc = ae_studio_ui.format_timecode(self.duration_frames, self.fps)
        layout.label(text=f"Duration: {tc}  ({dur_sec:.2f}s · Frames {self.start_frame}–{self.start_frame + self.duration_frames - 1})", icon="TIME")
        layout.separator()
        row3 = layout.row(align=True)
        row3.prop(self, "bg_color")
        layout.prop(self, "transparent_bg")
        layout.prop(self, "color_depth_bpc")

    def execute(self, context):
        from . import comp_manager, workspace_ui
        msg = comp_manager.apply_comp_settings(
            context.scene,
            name=self.comp_name,
            width=self.width,
            height=self.height,
            fps=self.fps,
            start_frame=self.start_frame,
            duration_frames=self.duration_frames,
            bg_color=tuple(self.bg_color),
            transparent_bg=self.transparent_bg,
            color_depth_bpc=self.color_depth_bpc,
        )
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class ML_OT_add_to_render_queue(Operator):
    """Send the active Composition to the After Effects-style Render Queue (Ctrl+M)"""
    bl_idname = "motion_layers.add_to_render_queue"
    bl_label = "Add to Render Queue"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from . import exporter, workspace_ui
        item, msg = exporter.add_comp_to_render_queue(context.scene, open_queue=True)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"} if item is not None else {"WARNING"}, msg)
        return {"FINISHED"} if item is not None else {"CANCELLED"}


def draw_blender_render_controls(layout, scene, show_presets: bool = True, show_render_actions: bool = False):
    """Draw Blender's full native Render, Output, FFmpeg, Film, and Color Management controls."""
    if scene is None:
        return
    rd = scene.render
    img = rd.image_settings

    if show_presets:
        pbox = layout.box()
        pbox.label(text="Quick AE Output Presets (Populates Blender Settings Below)", icon="PRESET")
        prow = pbox.row(align=True)
        for pid, plbl in (
            ("MP4", "H.264 MP4"),
            ("PRORES_MOV", "ProRes MOV"),
            ("PNG_SEQ", "PNG Seq"),
            ("EXR_SEQ", "EXR Seq"),
        ):
            op = prow.operator("motion_layers.apply_render_preset", text=plbl)
            op.preset_id = pid
            op.comp_name = scene.name

    # 1. Render Engine & Sampling
    ebox = layout.box()
    ebox.label(text="Render Engine & Quality", icon="SCENE")
    ebox.prop(rd, "engine", text="Engine")
    eng = str(getattr(rd, "engine", ""))
    if "EEVEE" in eng and hasattr(scene, "eevee"):
        row = ebox.row(align=True)
        if hasattr(scene.eevee, "taa_render_samples"):
            row.prop(scene.eevee, "taa_render_samples", text="Render Samples")
        if hasattr(scene.eevee, "use_raytracing"):
            row.prop(scene.eevee, "use_raytracing", text="Raytracing", toggle=True)
    elif eng == "CYCLES" and hasattr(scene, "cycles"):
        row = ebox.row(align=True)
        if hasattr(scene.cycles, "device"):
            row.prop(scene.cycles, "device", text="Device")
        if hasattr(scene.cycles, "samples"):
            row.prop(scene.cycles, "samples", text="Samples")
        if hasattr(scene.cycles, "use_denoising"):
            ebox.prop(scene.cycles, "use_denoising", text="Denoise")
    mb_row = ebox.row(align=True)
    if hasattr(rd, "use_motion_blur"):
        mb_row.prop(rd, "use_motion_blur", text="Motion Blur")
        if rd.use_motion_blur and hasattr(rd, "motion_blur_shutter"):
            mb_row.prop(rd, "motion_blur_shutter", text="Shutter")

    # 2. Format, Resolution & Frame Range
    dbox = layout.box()
    dbox.label(text="Dimensions & Frame Range", icon="OUTPUT")
    r_res = dbox.row(align=True)
    r_res.prop(rd, "resolution_x", text="Width")
    r_res.prop(rd, "resolution_y", text="Height")
    r_res.prop(rd, "resolution_percentage", text="%")
    r_fps = dbox.row(align=True)
    r_fps.prop(rd, "fps", text="FPS")
    if hasattr(rd, "fps_base"):
        r_fps.prop(rd, "fps_base", text="Base")
    r_rng = dbox.row(align=True)
    r_rng.prop(scene, "frame_start", text="Start")
    r_rng.prop(scene, "frame_end", text="End")
    r_rng.prop(scene, "frame_step", text="Step")
    if hasattr(scene, "use_preview_range"):
        r_wa = dbox.row(align=True)
        r_wa.prop(scene, "use_preview_range", text="Work Area Only")
        if scene.use_preview_range:
            r_wa.prop(scene, "frame_preview_start", text="In")
            r_wa.prop(scene, "frame_preview_end", text="Out")

    # 3. Output Path & Native Blender File Format / Codec
    obox = layout.box()
    obox.label(text="Output File & Encoding (Blender Native)", icon="FILE_MOVIE")
    obox.prop(rd, "filepath", text="Output Path")
    r_ext = obox.row(align=True)
    if hasattr(rd, "use_file_extension"):
        r_ext.prop(rd, "use_file_extension", text="File Extensions")
    if hasattr(rd, "use_overwrite"):
        r_ext.prop(rd, "use_overwrite", text="Overwrite")
    if hasattr(img, "media_type"):
        obox.prop(img, "media_type", text="Media Type")
    obox.prop(img, "file_format", text="File Format")
    r_cm = obox.row(align=True)
    if hasattr(img, "color_mode"):
        r_cm.prop(img, "color_mode", text="Color")
    if hasattr(img, "color_depth"):
        r_cm.prop(img, "color_depth", text="Depth")

    ff = str(getattr(img, "file_format", ""))
    if ff == "PNG" and hasattr(img, "compression"):
        obox.prop(img, "compression", text="Compression")
    elif ff in ("JPEG", "JPEG2000", "WEBP") and hasattr(img, "quality"):
        obox.prop(img, "quality", text="Quality")
    elif ff in ("OPEN_EXR", "OPEN_EXR_MULTILAYER") and hasattr(img, "exr_codec"):
        obox.prop(img, "exr_codec", text="EXR Codec")
    elif ff == "TIFF" and hasattr(img, "tiff_codec"):
        obox.prop(img, "tiff_codec", text="TIFF Codec")
    elif ff == "FFMPEG" and hasattr(rd, "ffmpeg"):
        ffm = rd.ffmpeg
        obox.prop(ffm, "format", text="Container")
        obox.prop(ffm, "codec", text="Video Codec")
        r_q = obox.row(align=True)
        if hasattr(ffm, "constant_rate_factor"):
            r_q.prop(ffm, "constant_rate_factor", text="Quality")
        if hasattr(ffm, "ffmpeg_preset"):
            r_q.prop(ffm, "ffmpeg_preset", text="Speed")
        if hasattr(ffm, "audio_codec"):
            r_aud = obox.row(align=True)
            r_aud.prop(ffm, "audio_codec", text="Audio")
            if str(getattr(ffm, "audio_codec", "NONE")) != "NONE" and hasattr(ffm, "audio_bitrate"):
                r_aud.prop(ffm, "audio_bitrate", text="Bitrate")

    # 4. Film, Compositor & Color Management
    cbox = layout.box()
    cbox.label(text="Film, Precision & Color Management", icon="COLOR")
    ml = getattr(scene, "motion_layers", None)
    if ml is not None and hasattr(ml, "color_depth_bpc"):
        r_bpc = cbox.row(align=True)
        r_bpc.prop(ml, "color_depth_bpc", text="Project Depth")
        if hasattr(rd, "compositor_precision"):
            r_bpc.prop(rd, "compositor_precision", text="Comp Precision")
    r_f = cbox.row(align=True)
    r_f.prop(rd, "film_transparent", text="Transparent Background")
    if hasattr(rd, "use_compositing"):
        r_f.prop(rd, "use_compositing", text="Compositing (Adj FX)")
    if hasattr(scene, "view_settings"):
        vs = scene.view_settings
        r_cm1 = cbox.row(align=True)
        if hasattr(vs, "view_transform"):
            r_cm1.prop(vs, "view_transform", text="Transform")
        if hasattr(vs, "look"):
            r_cm1.prop(vs, "look", text="Look")
        r_cm2 = cbox.row(align=True)
        if hasattr(vs, "exposure"):
            r_cm2.prop(vs, "exposure", text="Exposure")
        if hasattr(vs, "gamma"):
            r_cm2.prop(vs, "gamma", text="Gamma")

    if show_render_actions:
        abox = layout.row(align=True)
        abox.scale_y = 1.2
        op_f = abox.operator("motion_layers.export_comp", text="Render Frame (F12)", icon="RENDER_STILL")
        op_f.render_mode = "FRAME"
        op_a = abox.operator("motion_layers.export_comp", text="Render Animation (Ctrl+F12)", icon="RENDER_ANIMATION")
        op_a.render_mode = "ANIMATION"
        abox.operator("motion_layers.add_to_render_queue", text="+ Queue (Ctrl+M)", icon="ADD")


class ML_OT_apply_render_preset(Operator):
    """Populate Blender's native Render & Output Properties from an AE-style Output Module preset"""
    bl_idname = "motion_layers.apply_render_preset"
    bl_label = "Apply AE Output Preset"
    bl_options = {"REGISTER", "UNDO"}

    preset_id: StringProperty(name="Preset", default="MP4")
    comp_name: StringProperty(name="Composition", default="")

    def execute(self, context):
        from . import exporter, workspace_ui
        target = bpy.data.scenes.get(self.comp_name) if self.comp_name else context.scene
        if target is None:
            target = context.scene
        msg = exporter.apply_output_preset_to_scene(target, self.preset_id)
        if hasattr(target, "motion_layers"):
            target.motion_layers.export_format = "BLENDER"
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class ML_OT_blender_render_settings(Operator):
    """Open Blender's full built-in Render, Output, FFmpeg & Color Management controls inside Motion Studio"""
    bl_idname = "motion_layers.blender_render_settings"
    bl_label = "Render & Output Settings (Blender Native)"
    bl_options = {"REGISTER", "UNDO"}

    comp_name: StringProperty(name="Composition", default="")

    def invoke(self, context, event):
        if not self.comp_name and context.scene is not None:
            self.comp_name = context.scene.name
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        target = bpy.data.scenes.get(self.comp_name) if self.comp_name else context.scene
        if target is None:
            target = context.scene
        draw_blender_render_controls(self.layout, target, show_presets=True, show_render_actions=True)

    def execute(self, context):
        from . import exporter, workspace_ui
        target = bpy.data.scenes.get(self.comp_name) if self.comp_name else context.scene
        if target is None:
            target = context.scene
        summary = exporter.describe_scene_render_summary(target)
        workspace_ui._UI_STATE.set_status(f"Render Settings updated: {summary}")
        workspace_ui._tag_redraw_all()
        return {"FINISHED"}


class ML_OT_render_queue_run(Operator):
    """Render all enabled compositions in the Render Queue sequentially"""
    bl_idname = "motion_layers.render_queue_run"
    bl_label = "Render Queue"

    def execute(self, context):
        from . import exporter, workspace_ui
        ok_cnt, err_cnt, msg = exporter.render_all_queued(context, context.scene)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"} if err_cnt == 0 and ok_cnt > 0 else {"WARNING"}, msg)
        return {"FINISHED"}


class ML_OT_render_queue_edit_item(Operator):
    """Edit AE Render Settings, Output Module, Engine, Scale & Output Path for a Render Queue item"""
    bl_idname = "motion_layers.render_queue_edit_item"
    bl_label = "Render Queue Output Module & Settings"
    bl_options = {"REGISTER", "UNDO"}

    item_index: IntProperty(name="Item Index", default=0, min=0)
    output_format: EnumProperty(name="Output Module", items=EXPORT_FORMAT_ITEMS, default="BLENDER")
    render_engine_override: EnumProperty(
        name="Render Engine",
        items=[
            ("SCENE", "Scene Engine", "Use Composition's active Blender Render Engine"),
            ("EEVEE", "EEVEE", "Fast GPU real-time EEVEE renderer"),
            ("CYCLES", "Cycles", "Path-traced Cycles renderer"),
            ("WORKBENCH", "Workbench", "Fast viewport preview renderer"),
        ],
        default="SCENE",
    )
    render_scale: IntProperty(name="Resolution %", default=100, min=10, max=200, subtype="PERCENTAGE")
    output_path: StringProperty(name="Output To", default="//renders/Comp", subtype="FILE_PATH")
    transparent: BoolProperty(name="Transparent Background (RGBA)", default=False)
    use_work_area: BoolProperty(name="Work Area Only", default=False)
    reset_to_queued: BoolProperty(name="Reset Status to Queued", default=True)

    def invoke(self, context, event):
        ml = context.scene.motion_layers
        rq = ml.render_queue
        if not (0 <= self.item_index < len(rq)):
            return {"CANCELLED"}
        item = rq[self.item_index]
        self.output_format = item.output_format
        self.render_engine_override = getattr(item, "render_engine_override", "SCENE")
        self.render_scale = int(getattr(item, "render_scale", 100))
        self.output_path = item.output_path
        self.transparent = bool(item.transparent)
        self.use_work_area = bool(item.use_work_area)
        self.reset_to_queued = (item.status != "QUEUED")
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        layout = self.layout
        ml = context.scene.motion_layers
        rq = ml.render_queue
        item = rq[self.item_index] if (0 <= self.item_index < len(rq)) else None

        layout.prop(self, "output_format")
        row = layout.row(align=True)
        row.prop(self, "render_engine_override")
        row.prop(self, "render_scale")
        layout.prop(self, "output_path")
        row2 = layout.row(align=True)
        row2.prop(self, "transparent")
        row2.prop(self, "use_work_area")
        layout.prop(self, "reset_to_queued")

        if item is not None:
            layout.separator()
            target_sc = bpy.data.scenes.get(item.comp_name)
            if target_sc is not None:
                op = layout.operator(
                    "motion_layers.blender_render_settings",
                    text=f"Open Full Blender Render & Output Settings ({target_sc.name})...",
                    icon="PREFERENCES",
                )
                op.comp_name = target_sc.name
                if item.status == "ERROR" and item.status_message:
                    layout.label(text=f"Last Error: {item.status_message[:68]}", icon="ERROR")

    def execute(self, context):
        from . import exporter, workspace_ui
        ml = context.scene.motion_layers
        rq = ml.render_queue
        if not (0 <= self.item_index < len(rq)):
            return {"CANCELLED"}
        item = rq[self.item_index]
        item.output_format = self.output_format
        if hasattr(item, "render_engine_override"):
            item.render_engine_override = self.render_engine_override
        if hasattr(item, "render_scale"):
            item.render_scale = int(self.render_scale)
        item.output_path = self.output_path.strip() or item.output_path
        item.transparent = bool(self.transparent)
        item.use_work_area = bool(self.use_work_area)
        if self.reset_to_queued:
            item.status = "QUEUED"
            item.status_message = ""
        exporter.sync_render_queue_across_scenes(context.scene)
        workspace_ui._UI_STATE.set_status(f"Updated Render Queue '{item.comp_name}' -> {item.output_path}")
        workspace_ui._tag_redraw_all()
        return {"FINISHED"}


class ML_OT_render_queue_remove(Operator):
    """Remove an item from the Render Queue"""
    bl_idname = "motion_layers.render_queue_remove"
    bl_label = "Remove Render Queue Item"
    bl_options = {"REGISTER", "UNDO"}

    item_index: IntProperty(name="Item Index", default=0, min=0)

    def execute(self, context):
        from . import exporter, workspace_ui
        ok = exporter.remove_render_queue_item(context.scene, self.item_index)
        workspace_ui._tag_redraw_all()
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_render_queue_clear_done(Operator):
    """Clear all completed items from the Render Queue"""
    bl_idname = "motion_layers.render_queue_clear_done"
    bl_label = "Clear Finished Items"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from . import exporter, workspace_ui
        cnt = exporter.clear_done_render_queue(context.scene)
        workspace_ui._UI_STATE.set_status(f"Cleared {cnt} finished item(s) from Render Queue")
        workspace_ui._tag_redraw_all()
        return {"FINISHED"}


class ML_OT_project_folder_rename(Operator):
    """Rename a custom folder in the Project Panel"""
    bl_idname = "motion_layers.project_folder_rename"
    bl_label = "Rename Project Folder"
    bl_options = {"REGISTER", "UNDO"}

    folder_id: StringProperty(name="Folder ID", default="")
    folder_name: StringProperty(name="Folder Name", default="Folder")

    def invoke(self, context, event):
        from . import project_folders
        tree = project_folders.load_tree(context.scene)
        fld = project_folders.get_folder(tree, self.folder_id)
        if fld is None:
            return {"CANCELLED"}
        self.folder_name = fld["name"]
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        from . import project_folders, workspace_ui
        ok, msg = project_folders.rename_folder(context.scene, self.folder_id, self.folder_name)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"} if ok else {"WARNING"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_add_mask(Operator):
    """Add an animated vector mask to the active layer"""
    bl_idname = "motion_layers.add_mask"
    bl_label = "Add Animated Mask"
    bl_options = {"REGISTER", "UNDO"}

    shape_type: EnumProperty(name="Shape", items=properties.MASK_SHAPE_ITEMS, default="RECT")

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            self.report({"WARNING"}, "Select a layer first")
            return {"CANCELLED"}
        from . import masks_engine
        m = masks_engine.add_mask(context.scene, layer, shape_type=self.shape_type)
        self.report({"INFO"}, f"Added '{m.name}' to '{layer.name}'")
        return {"FINISHED"}


class ML_OT_remove_mask(Operator):
    """Remove an animated mask from the active layer"""
    bl_idname = "motion_layers.remove_mask"
    bl_label = "Remove Mask"
    bl_options = {"REGISTER", "UNDO"}

    mask_index: IntProperty(default=-1)

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = layer.active_mask_index if self.mask_index < 0 else self.mask_index
        from . import masks_engine
        ok = masks_engine.remove_mask(context.scene, layer, idx)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_convert_mask_to_freeform(Operator):
    """Convert a parametric mask into an editable Freeform Path mask"""
    bl_idname = "motion_layers.convert_mask_to_freeform"
    bl_label = "Convert Mask to Freeform Path"
    bl_options = {"REGISTER", "UNDO"}

    mask_index: IntProperty(default=-1)

    def execute(self, context):
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = layer.active_mask_index if self.mask_index < 0 else self.mask_index
        from . import masks_engine
        ok = masks_engine.convert_mask_to_custom(context.scene, layer, idx)
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_keyframe_mask_path(Operator):
    """Keyframe the current Freeform Mask Path vertices at the playhead"""
    bl_idname = "motion_layers.keyframe_mask_path"
    bl_label = "Keyframe Mask Path"
    bl_options = {"REGISTER", "UNDO"}

    mask_index: IntProperty(default=-1)

    def execute(self, context):
        ml = context.scene.motion_layers
        layer = layer_manager.get_active_layer(context.scene)
        if layer is None:
            return {"CANCELLED"}
        idx = layer.active_mask_index if self.mask_index < 0 else self.mask_index
        from . import masks_engine
        ok = masks_engine.set_path_keyframe(context.scene, ml.active_layer_index, idx, context.scene.frame_current)
        if ok:
            self.report({"INFO"}, f"Keyframed Mask Path at frame {context.scene.frame_current}")
        return {"FINISHED"} if ok else {"CANCELLED"}


class ML_OT_set_color_depth(Operator):
    """Set project color bit depth (8 / 16 / 32 bpc) across Blender render & compositor settings"""
    bl_idname = "motion_layers.set_color_depth"
    bl_label = "Set Project Color Depth (bpc)"
    bl_options = {"REGISTER", "UNDO"}

    bpc: EnumProperty(
        name="Color Depth",
        items=properties.COLOR_DEPTH_BPC_ITEMS,
        default="8",
    )
    cycle: BoolProperty(name="Cycle Depth", default=False)

    def execute(self, context):
        from . import exporter, workspace_ui
        if self.cycle:
            msg = exporter.cycle_project_color_depth(context.scene, sync_all_comps=True)
        else:
            msg = exporter.apply_project_color_depth(context.scene, self.bpc, sync_all_comps=True)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class ML_OT_load_font(Operator):
    """Open Blender's File Browser to load a TrueType/OpenType font file (.ttf, .otf, .ttc) onto the active Text layer"""
    bl_idname = "motion_layers.load_font"
    bl_label = "Load Font File"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.ttf;*.otf;*.ttc;*.woff;*.pfb", options={"HIDDEN"})
    layer_index: IntProperty(name="Layer Index", default=-1)
    font_slot: EnumProperty(
        name="Font Slot",
        items=[
            ("REGULAR", "Regular", "Primary Regular font"),
            ("BOLD", "Bold", "Bold style font"),
            ("ITALIC", "Italic", "Italic style font"),
            ("BOLD_ITALIC", "Bold Italic", "Bold Italic style font"),
        ],
        default="REGULAR",
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import workspace_ui
        scene = context.scene
        ml = scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        if not (0 <= idx < len(ml.layers)) or ml.layers[idx].layer_type != "TEXT":
            self.report({"WARNING"}, "Select a Text layer first")
            return {"CANCELLED"}
        msg = layer_manager.apply_font_to_layer(scene, ml.layers[idx], self.filepath, slot=self.font_slot)
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        self.report({"INFO"}, msg)
        return {"FINISHED"}


def draw_blender_text_controls(layout, scene, layer):
    """Draw Blender's full native TextCurve font slots, styles, spacing, alignment, wrap box, and 3D bevel controls."""
    if layer is None or layer.layer_type != "TEXT":
        layout.label(text="Select a Text layer to edit Blender Font & Text features.", icon="INFO")
        return

    obj = getattr(layer, "object_ref", None)
    cdata = obj.data if (obj is not None and getattr(obj, "type", "") == "FONT") else None
    ml = getattr(scene, "motion_layers", None)
    idx = ml.active_layer_index if ml is not None else -1

    # 1. Text Body & Color
    tbox = layout.box()
    tbox.label(text="Text Content & Fill", icon="FONT_DATA")
    tbox.prop(layer, "text_body", text="Text")
    r_top = tbox.row(align=True)
    r_top.prop(layer, "text_color", text="Color")
    r_top.prop(layer, "text_fill_mode", text="Fill")

    # 2. Native Blender Font Slots (Regular, Bold, Italic, Bold Italic)
    fbox = layout.box()
    fbox.label(text="Fonts (Blender Native VectorFonts)", icon="FILE_FONT")
    for slot_id, slot_lbl, c_attr, l_attr in (
        ("REGULAR", "Regular", "font", "font_path"),
        ("BOLD", "Bold", "font_bold", "font_bold_path"),
        ("ITALIC", "Italic", "font_italic", "font_italic_path"),
        ("BOLD_ITALIC", "Bold Italic", "font_bold_italic", "font_bold_italic_path"),
    ):
        row = fbox.row(align=True)
        if cdata is not None and hasattr(cdata, c_attr):
            row.prop(cdata, c_attr, text=slot_lbl)
        else:
            row.prop(layer, l_attr, text=slot_lbl)
        op = row.operator("motion_layers.load_font", text="", icon="FILE_FOLDER")
        op.layer_index = idx
        op.font_slot = slot_id

    # 3. Character Styles (Bold / Italic / Underline / All Caps / Small Caps / Shear / Weight)
    sbox = layout.box()
    sbox.label(text="Styles & Transform", icon="BOLD")
    st_row = sbox.row(align=True)
    st_row.prop(layer, "text_bold", text="Bold", toggle=True)
    st_row.prop(layer, "text_italic", text="Italic", toggle=True)
    st_row.prop(layer, "text_underline", text="Underline", toggle=True)
    st_row.prop(layer, "text_all_caps", text="ALL CAPS", toggle=True)
    st_row.prop(layer, "text_small_caps", text="Small Caps", toggle=True)

    r_sh = sbox.row(align=True)
    r_sh.prop(layer, "font_size", text="Size")
    r_sh.prop(layer, "text_shear", text="Shear / Slant")
    r_sh.prop(layer, "text_offset", text="Weight / Offset")

    if layer.text_small_caps:
        sbox.prop(layer, "text_small_caps_scale", text="Small Caps Scale")
    if cdata is not None and layer.text_underline:
        r_ul = sbox.row(align=True)
        if hasattr(cdata, "underline_position"):
            r_ul.prop(cdata, "underline_position", text="Underline Pos")
        if hasattr(cdata, "underline_height"):
            r_ul.prop(cdata, "underline_height", text="Underline Thickness")

    # 4. Paragraph Spacing, Alignment & Text Box Wrapping
    pbox = layout.box()
    pbox.label(text="Paragraph, Spacing & Text Box", icon="ALIGN_CENTER")
    r_al = pbox.row(align=True)
    r_al.prop(layer, "text_align_x", text="Align X")
    r_al.prop(layer, "text_align_y", text="Align Y")
    r_sp = pbox.row(align=True)
    r_sp.prop(layer, "letter_spacing", text="Tracking")
    r_sp.prop(layer, "word_spacing", text="Word")
    r_sp.prop(layer, "line_spacing", text="Line")
    r_wrap = pbox.row(align=True)
    r_wrap.prop(layer, "text_box_width", text="Wrap Width")
    if cdata is not None and hasattr(cdata, "overflow"):
        r_wrap.prop(cdata, "overflow", text="Overflow")

    # 5. 3D Geometry, Bevel & Curve Quality
    gbox = layout.box()
    gbox.label(text="3D Geometry & Curve Resolution", icon="MOD_SOLIDIFY")
    r_g1 = gbox.row(align=True)
    r_g1.prop(layer, "text_extrude", text="Extrude")
    r_g1.prop(layer, "text_bevel", text="Bevel Depth")
    r_g2 = gbox.row(align=True)
    r_g2.prop(layer, "text_bevel_resolution", text="Bevel Res")
    r_g2.prop(layer, "text_resolution", text="Curve Res")


class ML_OT_blender_text_settings(Operator):
    """Open Blender's full native Font, Typography, Paragraph, Style & 3D Text Geometry controls"""
    bl_idname = "motion_layers.blender_text_settings"
    bl_label = "Blender Font & Text Settings"
    bl_options = {"REGISTER", "UNDO"}

    layer_index: IntProperty(name="Layer Index", default=-1)

    def invoke(self, context, event):
        ml = context.scene.motion_layers
        if self.layer_index < 0:
            self.layer_index = ml.active_layer_index
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        layer = ml.layers[idx] if (0 <= idx < len(ml.layers)) else None
        draw_blender_text_controls(self.layout, context.scene, layer)

    def execute(self, context):
        from . import workspace_ui
        ml = context.scene.motion_layers
        idx = ml.active_layer_index if self.layer_index < 0 else self.layer_index
        if 0 <= idx < len(ml.layers) and ml.layers[idx].layer_type == "TEXT":
            layer_manager.rebuild_layer_geometry(context.scene, ml.layers[idx])
            workspace_ui._UI_STATE.set_status(
                f"Updated Text '{ml.layers[idx].name}' ({layer_manager.get_layer_font_display_name(ml.layers[idx])})"
            )
            workspace_ui._tag_redraw_all()
        return {"FINISHED"}


class ML_OT_studio_menu_action(Operator):
    bl_idname = "motion_layers.studio_menu_action"
    bl_label = "Motion Studio Action"
    bl_description = "Execute a Motion Studio menu command from Blender's native Top Bar menus"
    bl_options = {"REGISTER"}

    action: StringProperty(name="Action", default="")
    param: StringProperty(name="Parameter", default="")

    def execute(self, context):
        from . import ae_studio_ui, comp_manager, gpu_viewer, panel_layout, workspace_ui

        scene = context.scene
        ml = scene.motion_layers
        act = str(self.action or "").upper()
        param = str(self.param or "")
        state = workspace_ui._UI_STATE

        if act == "SAFE_UNDO":
            workspace_ui.request_safe_undo(redo=False)
            return {"FINISHED"}
        if act == "SAFE_REDO":
            workspace_ui.request_safe_undo(redo=True)
            return {"FINISHED"}

        def _push_undo(label: str):
            try:
                ed = getattr(getattr(bpy, "ops", None), "ed", None)
                if ed is not None and hasattr(ed, "undo_push") and not getattr(bpy.app, "background", False):
                    ed.undo_push(message=label)
            except Exception:
                pass

        if act == "COMP_RES_PRESET":
            presets = {
                "1080P_30": (1920, 1080, 30, "1080p 30fps"),
                "4K_30": (3840, 2160, 30, "4K 30fps"),
                "VERTICAL_30": (1080, 1920, 30, "Vertical 9:16"),
                "SQUARE_30": (1080, 1080, 30, "Square 1:1"),
                "1080P_60": (1920, 1080, 60, "1080p 60fps"),
            }
            spec = presets.get(param.upper())
            if spec is not None:
                rx_p, ry_p, fps_p, lbl = spec
                scene.render.resolution_x = rx_p
                scene.render.resolution_y = ry_p
                scene.render.fps = fps_p
                gpu_viewer.request_camera_fit(4)
                state.set_status(f"Comp Settings -> {lbl}")
                _push_undo(f"Motion Studio: Comp {lbl}")
        elif act == "DELETE_COMP":
            _ok, msg = comp_manager.delete_composition(context, scene)
            state.set_status(msg)
        elif act == "RAM_PREVIEW":
            from . import ram_cache
            _ok, msg = ram_cache.toggle_ram_preview(context)
            state.set_status(msg)
        elif act == "PURGE_RAM_CACHE":
            from . import ram_cache
            ram_cache.clear_scene_cache(scene.name)
            state.set_status("Purged RAM Preview cache")
        elif act == "FIT_VIEWER":
            gpu_viewer.request_camera_fit(4)
            state.set_status("Fitted Composition to Viewer")
        elif act == "ALIGN_CENTER":
            ok_h = ae_studio_ui.align_layer_to_comp(scene, ml.active_layer_index, "HCENTER")
            ok_v = ae_studio_ui.align_layer_to_comp(scene, ml.active_layer_index, "VCENTER")
            if ok_h or ok_v:
                state.set_status("Centered layer in composition")
                _push_undo("Motion Studio: Center Layer")
            else:
                state.set_status("Select a layer to align")
        elif act == "RESET_TRANSFORM":
            if ae_studio_ui.reset_layer_transform(scene, ml.active_layer_index):
                state.set_status("Reset Transform to defaults")
                _push_undo("Motion Studio: Reset Transform")
            else:
                state.set_status("Select a layer to reset transform")
        elif act == "TOGGLE_GUIDES":
            ml.show_safe_guides = not ml.show_safe_guides
            state.set_status(f"Safe Guides: {'ON' if ml.show_safe_guides else 'OFF'}")
        elif act == "TOGGLE_HANDLES":
            ml.show_viewer_hud = not ml.show_viewer_hud
            state.set_status(f"Layer Controls: {'ON' if ml.show_viewer_hud else 'OFF'}")
        elif act == "TOGGLE_TRANSPARENCY":
            ml.show_transparency_grid = not ml.show_transparency_grid
            if hasattr(scene.render, "film_transparent"):
                scene.render.film_transparent = ml.show_transparency_grid
            state.set_status(f"Transparency Grid: {'ON' if ml.show_transparency_grid else 'OFF'}")
        elif act == "TOGGLE_ORBIT":
            ml.viewer_orbit_mode = not ml.viewer_orbit_mode
            workspace_ui.sync_viewer_camera_mode(context)
            if not ml.viewer_orbit_mode:
                gpu_viewer.request_camera_fit(3)
            state.set_status(f"3D Orbit Preview: {'ON' if ml.viewer_orbit_mode else 'OFF'}")
        elif act == "SET_WORKSPACE":
            ws_id = param.upper() or "DEFAULT"
            ae_studio_ui.apply_ae_workspace(scene, ws_id, state)
        elif act == "RESET_LAYOUT":
            ae_studio_ui.apply_ae_workspace(scene, ml.active_workspace, state)
        elif act == "TOGGLE_PANEL":
            pid = param.upper()
            if pid in panel_layout.PANEL_SPECS:
                lay = panel_layout.load_layout(scene)
                _reg, fr = panel_layout.find_panel(lay, pid)
                plbl = panel_layout.PANEL_SPECS[pid]["label"]
                if fr is not None and fr.get("active") == pid:
                    panel_layout.save_layout(scene, panel_layout.close_panel(lay, pid))
                    state.set_status(f"Closed panel '{plbl}'")
                else:
                    panel_layout.save_layout(scene, panel_layout.open_or_focus_panel(lay, pid))
                    state.set_status(f"Opened panel '{plbl}'")
                gpu_viewer.request_camera_fit(3)

        workspace_ui._tag_redraw_all()
        return {"FINISHED"}


class ML_OT_gp_enter_native_draw(Operator):
    """Switch to Blender's native Grease Pencil Draw Mode on the active Paint layer (or sync native strokes)"""
    bl_idname = "motion_layers.gp_enter_native_draw"
    bl_label = "Native Grease Pencil Draw Mode"
    bl_options = {"REGISTER", "UNDO"}

    sync_only: BoolProperty(name="Sync Native Strokes Only", default=False)

    def execute(self, context):
        from . import gp_paint, workspace_ui
        scene = context.scene
        ml = scene.motion_layers
        layer = layer_manager.get_active_layer(scene)
        if layer is None or layer.layer_type != "GREASE_PENCIL":
            layer = layer_manager.create_layer(scene, "GREASE_PENCIL", name="Paint Layer")
        if self.sync_only:
            cnt = gp_paint.sync_from_native_gp(scene, layer)
            msg = f"Synced {cnt} native GP stroke(s) into '{layer.name}'"
            workspace_ui._UI_STATE.set_status(msg)
            self.report({"INFO"}, msg)
            return {"FINISHED"}
        obj = layer.object_ref
        if obj is not None:
            try:
                for o in scene.objects:
                    o.select_set(False)
                obj.select_set(True)
                context.view_layer.objects.active = obj
                # Exit Motion Studio modal cleanly so Blender's native GP Draw Mode receives full tablet/brush input
                if ml.is_studio_mode:
                    bpy.ops.motion_layers.switch_mode(target_mode="BLENDER")
                mode_id = "PAINT_GREASE_PENCIL" if getattr(obj, "type", "") == "GREASEPENCIL" else "PAINT_GPENCIL"
                bpy.ops.object.mode_set(mode=mode_id)
                self.report({"INFO"}, f"Entered native Grease Pencil Draw Mode on '{layer.name}' — switch back to Motion Studio & click Sync when done")
            except Exception as exc:
                self.report({"WARNING"}, f"Could not enter native GP Draw Mode: {exc}")
        return {"FINISHED"}


CLASSES = (
    ML_OT_add_layer,
    ML_OT_add_media_layer,
    ML_OT_delete_layer,
    ML_OT_duplicate_layer,
    ML_OT_move_layer,
    ML_OT_split_layer,
    ML_OT_edit_text_inline,
    ML_OT_edit_color_popup,
    ML_OT_trim_layer,
    ML_OT_set_work_area,
    ML_OT_reveal_property,
    ML_OT_toggle_stopwatch,
    ML_OT_keyframe_property,
    ML_OT_easy_ease,
    ML_OT_jump_keyframe,
    ML_OT_add_effect,
    ML_OT_remove_effect,
    ML_OT_move_effect,
    ML_OT_add_mask,
    ML_OT_remove_mask,
    ML_OT_convert_mask_to_freeform,
    ML_OT_keyframe_mask_path,
    ML_OT_apply_preset,
    ML_OT_switch_mode,
    ML_OT_show_shortcuts,
    ML_OT_export_comp,
    ML_OT_apply_render_preset,
    ML_OT_blender_render_settings,
    ML_OT_set_color_depth,
    ML_OT_load_font,
    ML_OT_blender_text_settings,
    ML_OT_save_template,
    ML_OT_load_template,
    ML_OT_import_aep,
    ML_OT_import_svg,
    ML_OT_export_aep,
    ML_OT_new_composition,
    ML_OT_precompose_layer,
    ML_OT_comp_settings,
    ML_OT_add_to_render_queue,
    ML_OT_render_queue_run,
    ML_OT_render_queue_edit_item,
    ML_OT_render_queue_remove,
    ML_OT_render_queue_clear_done,
    ML_OT_project_folder_rename,
    ML_OT_studio_menu_action,
    ML_OT_gp_enter_native_draw,
)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
