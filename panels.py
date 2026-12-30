# SPDX-License-Identifier: GPL-3.0-or-later
"""Sidebar Panels (N-Panel 'MotionLayers'): Layer Stack, Inspector, Effect Controls, Presets, Export & Templates."""

import bpy
from bpy.types import Panel, UIList

from . import animation, layer_manager
from .properties import EFFECT_TYPE_ITEMS


# ---------------------------------------------------------------------------
# Layer Stack UIList (Full Native Fallback & Complement to GPU Timeline)
# ---------------------------------------------------------------------------

class ML_UL_layer_list(UIList):
    """After Effects-style layer stack list with Eye, Solo, Lock, 3D Cube, and Blend controls."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layer = item
        row = layout.row(align=True)
        row.prop(layer, "visible", text="", icon="HIDE_OFF" if layer.visible else "HIDE_ON", emboss=False)
        row.prop(layer, "solo", text="", icon="SOLO_ON" if layer.solo else "SOLO_OFF", emboss=False)
        row.prop(layer, "locked", text="", icon="LOCKED" if layer.locked else "UNLOCKED", emboss=False)

        type_icons = {
            "TEXT": "FONT_DATA",
            "SHAPE": "MESH_CIRCLE",
            "SOLID": "MESH_PLANE",
            "IMAGE": "IMAGE_DATA",
            "VIDEO": "FILE_MOVIE",
            "NULL": "EMPTY_AXIS",
            "ADJUSTMENT": "SHADERFX",
            "REFLECTIVE_FLOOR": "MOD_MIRROR",
        }
        row.prop(layer, "name", text="", emboss=False, icon=type_icons.get(layer.layer_type, "DOT"))

        # Effects & 3D Cube switches
        sub = row.row(align=True)
        sub.scale_x = 0.9
        sub.prop(layer, "effects_enabled", text="", icon="SHADERFX", toggle=True)
        sub.prop(layer, "is_3d", text="", icon="MESH_CUBE", toggle=True)


# ---------------------------------------------------------------------------
# Helper: Property Row with Clickable Stopwatch
# ---------------------------------------------------------------------------

def _draw_animated_prop(layout, scene, layer_idx: int, layer, prop_name: str, label: str):
    row = layout.row(align=True)
    is_anim = animation.has_property_keyframes(scene, layer_idx, prop_name)
    is_at = animation.has_keyframe_at_frame(scene, layer_idx, prop_name, scene.frame_current)

    op_sw = row.operator(
        "motion_layers.toggle_stopwatch",
        text="",
        icon="KEYTYPE_KEYFRAME_VEC" if is_anim else "DECORATE_KEYFRAME",
        depress=is_anim,
    )
    op_sw.layer_index = layer_idx
    op_sw.prop_name = prop_name

    if is_anim:
        op_k = row.operator(
            "motion_layers.keyframe_property",
            text="",
            icon="KEYFRAME_HLT" if is_at else "KEYFRAME",
        )
        op_k.layer_index = layer_idx
        op_k.prop_name = prop_name

    row.prop(layer, prop_name, text=label)


# ---------------------------------------------------------------------------
# Panel 1: Composition & Layers
# ---------------------------------------------------------------------------

class ML_PT_layers(Panel):
    bl_label = "MotionLayers — Comp & Layers"
    bl_idname = "ML_PT_layers"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MotionLayers"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        ml = scene.motion_layers

        # Mode Switcher quick bar
        mode_row = layout.row(align=True)
        mode_row.scale_y = 1.15
        op1 = mode_row.operator("motion_layers.switch_mode", text="Blender", icon="BLENDER", depress=(not ml.is_studio_mode))
        op1.target_mode = "BLENDER"
        op2 = mode_row.operator("motion_layers.switch_mode", text="Motion Studio", icon="SEQUENCE", depress=ml.is_studio_mode)
        op2.target_mode = "STUDIO"

        comp_row = layout.row(align=True)
        comp_row.operator("motion_layers.comp_settings", text="Comp Settings", icon="PREFERENCES")
        comp_row.operator("motion_layers.add_to_render_queue", text="Queue Render", icon="RENDER_ANIMATION")

        # Add Layer Palette (2 crisp rows of all 8 layer types)
        box = layout.box()
        box.label(text="New Layer", icon="ADD")
        r1 = box.row(align=True)
        for ltype, lbl, ico in (
            ("TEXT", "Text", "FONT_DATA"),
            ("SHAPE", "Shape", "MESH_CIRCLE"),
            ("SOLID", "Solid", "MESH_PLANE"),
            ("NULL", "Null", "EMPTY_AXIS"),
        ):
            op = r1.operator("motion_layers.add_layer", text=lbl, icon=ico)
            op.layer_type = ltype

        r2 = box.row(align=True)
        op_img = r2.operator("motion_layers.add_media_layer", text="Image", icon="IMAGE_DATA")
        op_img.layer_type = "IMAGE"
        op_vid = r2.operator("motion_layers.add_media_layer", text="Video", icon="FILE_MOVIE")
        op_vid.layer_type = "VIDEO"
        op_adj = r2.operator("motion_layers.add_layer", text="Adjust", icon="SHADERFX")
        op_adj.layer_type = "ADJUSTMENT"
        op_flr = r2.operator("motion_layers.add_layer", text="Floor", icon="MOD_MIRROR")
        op_flr.layer_type = "REFLECTIVE_FLOOR"

        # Layer Stack List + Action Buttons
        row = layout.row()
        row.template_list("ML_UL_layer_list", "", ml, "layers", ml, "active_layer_index", rows=5)
        col = row.column(align=True)
        op_up = col.operator("motion_layers.move_layer", icon="TRIA_UP", text="")
        op_up.direction = "UP"
        op_dn = col.operator("motion_layers.move_layer", icon="TRIA_DOWN", text="")
        op_dn.direction = "DOWN"
        col.separator()
        col.operator("motion_layers.duplicate_layer", icon="DUPLICATE", text="")
        col.operator("motion_layers.split_layer", icon="MOD_EXPLODE", text="")
        col.operator("motion_layers.delete_layer", icon="TRASH", text="")

        # HUD & Timeline Toggles
        trow = layout.row(align=True)
        trow.prop(ml, "show_timeline_overlay", text="Timeline", toggle=True, icon="TIME")
        trow.prop(ml, "show_viewer_hud", text="Handles", toggle=True, icon="GIZMO")
        trow.prop(ml, "show_safe_guides", text="Guides", toggle=True, icon="VIEW_CAMERA")


# ---------------------------------------------------------------------------
# Panel 2: Active Layer Inspector (Transform, Parenting, Text Animator, Shape Trim, Floor)
# ---------------------------------------------------------------------------

class ML_PT_inspector(Panel):
    bl_label = "Layer Controls & Transform"
    bl_idname = "ML_PT_inspector"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MotionLayers"

    @classmethod
    def poll(cls, context):
        return layer_manager.get_active_layer(context.scene) is not None

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        ml = scene.motion_layers
        idx = ml.active_layer_index
        layer = ml.layers[idx]

        # Compositing Bar (3D Switch, Blend Mode, Track Matte, Parent)
        comp_box = layout.box()
        top = comp_box.row(align=True)
        top.prop(layer, "is_3d", text="3D Scene Layer", icon="MESH_CUBE", toggle=True)
        top.prop(layer, "label_color", text="")
        comp_box.prop(layer, "blend_mode", text="Blend")
        comp_box.prop(layer, "track_matte_type", text="Matte")
        comp_box.prop(layer, "parent_object", text="Parent")

        # Timing (In/Out)
        tr = comp_box.row(align=True)
        tr.prop(layer, "in_frame", text="In")
        tr.prop(layer, "out_frame", text="Out")

        # Keyframeable Transform Properties
        tbox = layout.box()
        hdr = tbox.row()
        hdr.label(text="Transform (Unified Blender Keyframes)", icon="ORIENTATION_GIMBAL")
        hdr.operator("motion_layers.easy_ease", text="F9 Ease", icon="IPO_BEZIER")

        _draw_animated_prop(tbox, scene, idx, layer, "position", "Position")
        _draw_animated_prop(tbox, scene, idx, layer, "scale", "Scale %")
        _draw_animated_prop(tbox, scene, idx, layer, "rotation", "Rotation")
        _draw_animated_prop(tbox, scene, idx, layer, "opacity", "Opacity")
        _draw_animated_prop(tbox, scene, idx, layer, "anchor_point", "Anchor")

        # --- Type-Specific Controls ---
        ltype = layer.layer_type
        if ltype == "TEXT":
            box = layout.box()
            box.label(text="Typography (Blender Text)", icon="FONT_DATA")
            box.prop(layer, "text_body", text="")
            f_row = box.row(align=True)
            obj_t = getattr(layer, "object_ref", None)
            if obj_t is not None and getattr(obj_t, "type", "") == "FONT" and getattr(obj_t, "data", None) is not None:
                f_row.prop(obj_t.data, "font", text="Font")
            else:
                f_row.prop(layer, "font_path", text="Font")
            op_lf = f_row.operator("motion_layers.load_font", text="", icon="FILE_FOLDER")
            op_lf.layer_index = idx
            op_lf.font_slot = "REGULAR"

            st_row = box.row(align=True)
            st_row.prop(layer, "text_bold", text="B", toggle=True)
            st_row.prop(layer, "text_italic", text="I", toggle=True)
            st_row.prop(layer, "text_underline", text="U", toggle=True)
            st_row.prop(layer, "text_all_caps", text="TT", toggle=True)
            st_row.prop(layer, "text_small_caps", text="Tt", toggle=True)

            row = box.row(align=True)
            row.prop(layer, "text_color", text="")
            row.prop(layer, "font_size", text="Size")
            row.prop(layer, "text_align_x", text="")
            r2 = box.row(align=True)
            r2.prop(layer, "letter_spacing", text="Track")
            r2.prop(layer, "word_spacing", text="Word")
            r2.prop(layer, "line_spacing", text="Lead")
            r2b = box.row(align=True)
            r2b.prop(layer, "text_shear", text="Shear")
            r2b.prop(layer, "text_offset", text="Weight")
            r3 = box.row(align=True)
            r3.prop(layer, "text_extrude", text="Extrude")
            r3.prop(layer, "text_bevel", text="Bevel")
            op_ts = box.operator("motion_layers.blender_text_settings", text="All Blender Font & Text Settings...", icon="PREFERENCES")
            op_ts.layer_index = idx

            # Per-Character Text Animator
            abox = layout.box()
            anim = layer.text_animator
            ah = abox.row()
            ah.prop(anim, "enabled", text="Per-Character Text Animator", icon="OUTLINER_OB_FONT")
            if anim.enabled:
                abox.prop(anim, "preset", text="Motion")
                abox.prop(anim, "ease_type", text="Ease")
                ar = abox.row(align=True)
                ar.prop(anim, "start_frame", text="Start")
                ar.prop(anim, "duration_frames", text="Dur")
                abox.prop(anim, "stagger", text="Stagger", slider=True)
                abox.prop(anim, "amplitude", text="Strength")
                rr = abox.row(align=True)
                rr.prop(anim, "range_start", text="Rng 0")
                rr.prop(anim, "range_end", text="Rng 1")
                rr.prop(anim, "range_offset", text="Off")

        elif ltype == "SHAPE":
            box = layout.box()
            box.label(text="Shape & Stroke Trim", icon="MESH_CIRCLE")
            box.prop(layer, "shape_kind", text="Kind")
            r = box.row(align=True)
            r.prop(layer, "shape_width", text="W")
            r.prop(layer, "shape_height", text="H")
            if layer.shape_kind == "ROUNDED_RECT":
                box.prop(layer, "corner_radius")
            elif layer.shape_kind in ("POLYGON", "STAR"):
                box.prop(layer, "polygon_sides")
                if layer.shape_kind == "STAR":
                    box.prop(layer, "star_inner_ratio")

            rf = box.row(align=True)
            rf.prop(layer, "fill_enabled", text="Fill", toggle=True)
            if layer.fill_enabled:
                rf.prop(layer, "fill_color", text="")

            rs = box.row(align=True)
            rs.prop(layer, "stroke_enabled", text="Stroke", toggle=True)
            if layer.stroke_enabled:
                rs.prop(layer, "stroke_color", text="")
                box.prop(layer, "stroke_width", text="Stroke Width")
                _draw_animated_prop(box, scene, idx, layer, "trim_start", "Trim Start")
                _draw_animated_prop(box, scene, idx, layer, "trim_end", "Trim End")
                box.prop(layer, "trim_offset", text="Trim Offset")

        elif ltype == "SOLID":
            box = layout.box()
            box.label(text="Solid Settings", icon="MESH_PLANE")
            box.prop(layer, "solid_color", text="Color")
            r = box.row(align=True)
            r.prop(layer, "solid_width", text="W")
            r.prop(layer, "solid_height", text="H")

        elif ltype in ("IMAGE", "VIDEO"):
            box = layout.box()
            box.label(text="Media Source", icon="IMAGE_DATA")
            box.prop(layer, "media_path", text="File")
            box.prop(layer, "image_ref", text="Data")
            if ltype == "VIDEO":
                r = box.row(align=True)
                r.prop(layer, "video_start_frame", text="Start")
                r.prop(layer, "video_loop", text="Loop", toggle=True)

        elif ltype == "REFLECTIVE_FLOOR":
            box = layout.box()
            box.label(text="Reflective Floor", icon="MOD_MIRROR")
            box.prop(layer, "floor_color", text="Tint")
            box.prop(layer, "floor_size", text="Size")
            box.prop(layer, "floor_reflectivity", slider=True)
            box.prop(layer, "floor_roughness", slider=True)
            box.prop(layer, "floor_gloss_blur", slider=True)
            box.prop(layer, "floor_streaks", slider=True)
            box.prop(layer, "floor_falloff", slider=True)
            r = box.row(align=True)
            r.prop(layer, "floor_breakup_strength", text="Breakup", slider=True)
            r.prop(layer, "floor_breakup_scale", text="Scale")


# ---------------------------------------------------------------------------
# Panel 3: Effect Controls (30 GPU Effects + Searchable Browser)
# ---------------------------------------------------------------------------

class ML_PT_effects(Panel):
    bl_label = "Effect Controls (30 GPU Effects)"
    bl_idname = "ML_PT_effects"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MotionLayers"

    @classmethod
    def poll(cls, context):
        return layer_manager.get_active_layer(context.scene) is not None

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        ml = scene.motion_layers
        layer = layer_manager.get_active_layer(scene)

        # Active Layer's Stacked Effects
        if len(layer.effects) == 0:
            layout.label(text="No effects on this layer yet.", icon="INFO")
        else:
            for e_idx, eff in enumerate(layer.effects):
                box = layout.box()
                hdr = box.row(align=True)
                hdr.prop(eff, "expanded", text="", icon="TRIA_DOWN" if eff.expanded else "TRIA_RIGHT", emboss=False)
                hdr.prop(eff, "enabled", text="", icon="CHECKBOX_HLT" if eff.enabled else "CHECKBOX_DEHLT")
                hdr.label(text=eff.name)
                op_u = hdr.operator("motion_layers.move_effect", text="", icon="TRIA_UP")
                op_u.effect_index = e_idx
                op_u.direction = "UP"
                op_d = hdr.operator("motion_layers.move_effect", text="", icon="TRIA_DOWN")
                op_d.effect_index = e_idx
                op_d.direction = "DOWN"
                op_rm = hdr.operator("motion_layers.remove_effect", text="", icon="X")
                op_rm.effect_index = e_idx

                if eff.expanded:
                    _draw_effect_params(box, eff)

        # Animated Masks Section
        layout.separator()
        mbox = layout.box()
        mhdr = mbox.row(align=True)
        mhdr.label(text=f"Animated Masks ({len(layer.masks)})", icon="MOD_MASK")
        for stype, lbl in (("RECT", "+Rect"), ("ELLIPSE", "+Ellip"), ("STAR", "+Star"), ("CUSTOM", "+Path")):
            op_m = mhdr.operator("motion_layers.add_mask", text=lbl)
            op_m.shape_type = stype
        for m_idx, m in enumerate(layer.masks):
            sub = mbox.box()
            r1 = sub.row(align=True)
            r1.prop(m, "expanded", text="", icon="TRIA_DOWN" if m.expanded else "TRIA_RIGHT", emboss=False)
            r1.prop(m, "enabled", text="")
            r1.prop(m, "name", text="")
            r1.prop(m, "mode", text="")
            r1.prop(m, "inverted", text="Inv", toggle=True)
            op_rm = r1.operator("motion_layers.remove_mask", text="", icon="X")
            op_rm.mask_index = m_idx
            if m.expanded:
                r2 = sub.row(align=True)
                r2.prop(m, "shape_type", text="Shape")
                if m.shape_type != "CUSTOM":
                    op_cv = r2.operator("motion_layers.convert_mask_to_freeform", text="To Path")
                    op_cv.mask_index = m_idx
                else:
                    op_kp = r2.operator("motion_layers.keyframe_mask_path", text="Key Path", icon="KEY_HLT")
                    op_kp.mask_index = m_idx
                if m.shape_type != "CUSTOM":
                    sub.prop(m, "position", text="Position")
                    sub.prop(m, "size", text="Size")
                    sub.prop(m, "rotation", text="Rotation")
                    if m.shape_type in ("RECT", "STAR"):
                        sub.prop(m, "roundness", text="Roundness" if m.shape_type == "RECT" else "Inner Ratio")
                    if m.shape_type in ("POLYGON", "STAR"):
                        sub.prop(m, "sides", text="Sides")
                r3 = sub.row(align=True)
                r3.prop(m, "feather", text="Feather")
                r3.prop(m, "expansion", text="Expansion")
                sub.prop(m, "opacity", text="Opacity")

        # Searchable Effect Browser
        layout.separator()
        browser = layout.box()
        browser.label(text="Add GPU Effect", icon="SHADERFX")
        browser.prop(ml, "effect_search", text="", icon="VIEWZOOM")
        q = ml.effect_search.strip().lower()

        grid = browser.grid_flow(columns=2, even_columns=True, align=True)
        shown = 0
        for eid, label, _desc, cat in EFFECT_TYPE_ITEMS:
            if q and (q not in label.lower() and q not in cat.lower()):
                continue
            op = grid.operator("motion_layers.add_effect", text=label)
            op.effect_type = eid
            shown += 1
            if not q and shown >= 12:
                break
        if not q and shown < len(EFFECT_TYPE_ITEMS):
            browser.label(text=f"Type above to filter all {len(EFFECT_TYPE_ITEMS)} effects (blur, neon, glitch, film...)", icon="INFO")


def _draw_effect_params(layout, eff):
    et = eff.effect_type
    if et in ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR", "SHARPEN"):
        layout.prop(eff, "radius", text="Radius")
        if et == "DIRECTIONAL_BLUR":
            layout.prop(eff, "angle", text="Direction")
        if et == "SHARPEN":
            layout.prop(eff, "amount", text="Strength")
    elif et in ("GLOW", "NEON_GLOW"):
        layout.prop(eff, "intensity", text="Glow Intensity")
        layout.prop(eff, "color_a", text="Glow Color")
        if et == "NEON_GLOW":
            layout.prop(eff, "color_b", text="Core Color")
            layout.prop(eff, "softness", text="Core Width")
            layout.prop(eff, "speed", text="Flicker Speed")
            layout.prop(eff, "amount", text="Flicker Amt")
        else:
            layout.prop(eff, "amount", text="Tint Boost")
    elif et == "DROP_SHADOW":
        layout.prop(eff, "color_a", text="Shadow Color")
        r = layout.row(align=True)
        r.prop(eff, "offset_x", text="X")
        r.prop(eff, "offset_y", text="Y")
        layout.prop(eff, "intensity", text="Opacity")
        layout.prop(eff, "softness", text="Softness")
    elif et == "GRADIENT_RAMP":
        layout.prop(eff, "mode", text="Ramp Shape")
        r_st = layout.row(align=True)
        r_st.prop(eff, "offset_x", text="Start X")
        r_st.prop(eff, "offset_y", text="Start Y")
        r_en = layout.row(align=True)
        r_en.prop(eff, "end_x", text="End X")
        r_en.prop(eff, "end_y", text="End Y")
        r = layout.row(align=True)
        r.prop(eff, "color_a", text="Start")
        r.prop(eff, "color_b", text="End")
    elif et == "FOUR_COLOR_GRADIENT":
        r1 = layout.row(align=True)
        r1.prop(eff, "color_a", text="")
        r1.prop(eff, "color_b", text="")
        r2 = layout.row(align=True)
        r2.prop(eff, "color_c", text="")
        r2.prop(eff, "color_d", text="")
    elif et in ("FILL_COLOR", "STROKE_OUTLINE"):
        layout.prop(eff, "color_a", text="Color")
        if et == "STROKE_OUTLINE":
            layout.prop(eff, "radius", text="Edge Width")
    elif et == "CHECKER_GRID":
        layout.prop(eff, "color_a", text="Grid Color")
        r_g = layout.row(align=True)
        r_g.prop(eff, "scale", text="Size X")
        r_g.prop(eff, "scale_y", text="Size Y")
        layout.prop(eff, "radius", text="Line Width")
    elif et == "NOISE_PLASMA":
        layout.prop(eff, "scale", text="Scale")
        r = layout.row(align=True)
        r.prop(eff, "color_a", text="")
        r.prop(eff, "color_b", text="")
        layout.prop(eff, "color_c", text="Highlight")
        layout.prop(eff, "speed", text="Evolution")
        layout.prop(eff, "amount", text="Swirl")
    elif et == "BRIGHT_CONTRAST":
        layout.prop(eff, "offset_x", text="Brightness")
        layout.prop(eff, "amount", text="Contrast")
    elif et == "HUE_SATURATION":
        layout.prop(eff, "angle", text="Hue Shift")
        layout.prop(eff, "intensity", text="Saturation")
        layout.prop(eff, "offset_x", text="Lightness")
    elif et == "EXPOSURE":
        layout.prop(eff, "amount", text="Exposure")
        layout.prop(eff, "intensity", text="Gamma")
    elif et == "LEVELS":
        layout.prop(eff, "offset_x", text="Black Point")
        layout.prop(eff, "intensity", text="White Point")
    elif et in ("TINT", "TRITONE"):
        r = layout.row(align=True)
        r.prop(eff, "color_a", text="")
        r.prop(eff, "color_b", text="")
        if et == "TRITONE":
            r.prop(eff, "color_c", text="")
    elif et == "RGB_SPLIT":
        r = layout.row(align=True)
        r.prop(eff, "offset_x", text="Split X")
        r.prop(eff, "offset_y", text="Split Y")
    elif et in ("GLITCH_DISPLACE", "TURBULENT_DISPLACE", "WAVE_WARP"):
        layout.prop(eff, "amount", text="Amount")
        layout.prop(eff, "scale", text="Scale")
        layout.prop(eff, "speed", text="Speed")
    elif et in ("MOSAIC", "POSTERIZE"):
        layout.prop(eff, "scale", text="Resolution / Levels")
    elif et == "THRESHOLD":
        layout.prop(eff, "threshold", text="Cutoff")
    elif et in ("FILM_GRAIN", "SCANLINES"):
        layout.prop(eff, "amount", text="Strength")
        layout.prop(eff, "scale", text="Density")
        layout.prop(eff, "speed", text="Speed")
    elif et == "VIGNETTE":
        layout.prop(eff, "intensity", text="Darkness")
        layout.prop(eff, "softness", text="Feather")
        layout.prop(eff, "amount", text="Size")
    elif et == "COMP_GLARE":
        layout.prop(eff, "intensity", text="Strength")
        layout.prop(eff, "threshold", text="Threshold")
        layout.prop(eff, "scale", text="Streaks")
        layout.prop(eff, "angle", text="Angle")
        layout.prop(eff, "softness", text="Fade")
    elif et == "COMP_LENS_DISTORT":
        layout.prop(eff, "amount", text="Distortion")
        layout.prop(eff, "intensity", text="Dispersion")
    elif et == "COMP_SUN_BEAMS":
        layout.prop(eff, "amount", text="Ray Length")
        layout.prop(eff, "offset_x", text="Source X")
        layout.prop(eff, "offset_y", text="Source Y")
    elif et == "COMP_KUWAHARA":
        layout.prop(eff, "scale", text="Brush Size")
        layout.prop(eff, "amount", text="Uniformity")
    elif et == "COMP_BOKEH_BLUR":
        layout.prop(eff, "radius", text="Blur Size")
        layout.prop(eff, "scale", text="Aperture Blades")
        layout.prop(eff, "angle", text="Blade Angle")
    elif et == "COMP_COLOR_BALANCE":
        layout.prop(eff, "color_a", text="Shadows (Lift)")
        layout.prop(eff, "color_b", text="Midtones (Gamma)")
        layout.prop(eff, "color_c", text="Highlights (Gain)")
    elif et == "COMP_FOG_GLOW":
        layout.prop(eff, "intensity", text="Strength")
        layout.prop(eff, "threshold", text="Threshold")
        layout.prop(eff, "softness", text="Size")
    elif et == "COMP_GHOSTS":
        layout.prop(eff, "intensity", text="Strength")
        layout.prop(eff, "threshold", text="Threshold")
        layout.prop(eff, "scale", text="Iterations")
        layout.prop(eff, "amount", text="Color Mod")
    elif et == "COMP_BILATERAL_BLUR":
        layout.prop(eff, "scale", text="Iterations")
        layout.prop(eff, "softness", text="Color Sigma")
        layout.prop(eff, "amount", text="Space Sigma")
    elif et == "COMP_DEFOCUS":
        layout.prop(eff, "radius", text="Blur Radius")
        layout.prop(eff, "threshold", text="Threshold")
    elif et == "COMP_DILATE_ERODE":
        layout.prop(eff, "amount", text="Distance")
    elif et == "COMP_DESPECKLE":
        layout.prop(eff, "threshold", text="Threshold")
        layout.prop(eff, "amount", text="Neighbor")
    elif et == "COMP_ANTI_ALIAS":
        layout.prop(eff, "threshold", text="Threshold")
        layout.prop(eff, "amount", text="Contrast Limit")
    elif et in ("COMP_EDGE_DETECT", "COMP_EMBOSS"):
        layout.prop(eff, "amount", text="Amount")
    elif et == "COMP_TONEMAP":
        layout.prop(eff, "intensity", text="Key")
        layout.prop(eff, "amount", text="Gamma")
    elif et == "COMP_COLOR_CORRECTION":
        layout.prop(eff, "intensity", text="Saturation")
        layout.prop(eff, "amount", text="Contrast")
        layout.prop(eff, "softness", text="Gamma")
        layout.prop(eff, "offset_x", text="Gain")
    elif et == "COMP_CHROMA_KEY":
        layout.prop(eff, "color_a", text="Key Color")
        layout.prop(eff, "threshold", text="Tolerance")
        layout.prop(eff, "softness", text="Softness")
    elif et == "COMP_LUMA_KEY":
        layout.prop(eff, "threshold", text="Low")
        layout.prop(eff, "amount", text="High")
    elif et == "COMP_COLOR_SPILL":
        layout.prop(eff, "amount", text="Strength")
        layout.prop(eff, "threshold", text="Ratio")
    elif et == "COMP_FLIP":
        layout.prop(eff, "mode", text="Axis")
    elif et == "COMP_TRANSFORM":
        layout.prop(eff, "offset_x", text="Offset X")
        layout.prop(eff, "offset_y", text="Offset Y")
        layout.prop(eff, "angle", text="Angle")
        layout.prop(eff, "scale", text="Scale")
    layout.prop(eff, "mix", text="Mix", slider=True)


# ---------------------------------------------------------------------------
# Panel 4: Animation Presets (Searchable One-Click Presets)
# ---------------------------------------------------------------------------

class ML_PT_presets(Panel):
    bl_label = "Animation Presets"
    bl_idname = "ML_PT_presets"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MotionLayers"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        ml = context.scene.motion_layers
        layout.prop(ml, "preset_search", text="", icon="VIEWZOOM")
        q = ml.preset_search.strip().lower()

        grid = layout.grid_flow(columns=2, even_columns=True, align=True)
        for pid, label, _desc, cat in animation.ANIMATION_PRESETS:
            if q and (q not in label.lower() and q not in cat.lower()):
                continue
            op = grid.operator("motion_layers.apply_preset", text=label)
            op.preset_id = pid


# ---------------------------------------------------------------------------
# Panel 5: Export & Templates
# ---------------------------------------------------------------------------

class ML_PT_export_templates(Panel):
    bl_label = "Export & Templates"
    bl_idname = "ML_PT_export_templates"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MotionLayers"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        ml = context.scene.motion_layers

        # Native Blender Render & Output Controls + Quick AE Presets
        from . import operators as ml_ops
        ml_ops.draw_blender_render_controls(layout, context.scene, show_presets=True, show_render_actions=True)

        # Templates
        tbox = layout.box()
        tbox.label(text="Project Templates", icon="FILE_BLEND")
        tbox.prop(ml, "template_name", text="Name")
        tbox.prop(ml, "template_folder", text="Folder")
        tbox.operator("motion_layers.save_template", text="Save Scene + Layers as Template", icon="FILE_TICK")

        from . import templates
        saved = templates.list_templates(context.scene)
        if saved:
            for tname, tpath in saved[:6]:
                op = tbox.operator("motion_layers.load_template", text=f"Open: {tname}", icon="FILE_FOLDER")
                op.template_path = tpath

        ibox = layout.box()
        ibox.label(text="Import & Interop (SVG / After Effects)", icon="IMPORT")
        ibox.operator("motion_layers.import_svg", text="Import SVG Vector Logo (.svg)...", icon="CURVE_BEZCURVE")
        ibox.operator("motion_layers.import_aep", text="Import After Effects Project...", icon="IMPORT")
        ibox.operator("motion_layers.export_aep", text="Export After Effects Project...", icon="EXPORT")

        layout.operator("motion_layers.show_shortcuts", text="Keyboard Shortcuts Cheat Sheet", icon="KEYINGSET")


CLASSES = (
    ML_UL_layer_list,
    ML_PT_layers,
    ML_PT_inspector,
    ML_PT_effects,
    ML_PT_presets,
    ML_PT_export_templates,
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
