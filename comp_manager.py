# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Multi-Composition & Nested Pre-Comp Engine.

- Each Composition is a clean Blender Scene with its own isolated Collection, Camera, 2D Rig, Timeline & Layers.
- Nested Pre-Comp layers (`PRECOMP`) live-instance the child Composition's Collection inside EEVEE at 60fps.
- Pre-Compose (`Ctrl+Shift+C`) packs the active layer (with all transforms, effects, and text/shape settings)
  into a new nested Pre-Comp scene and replaces it with a live `PRECOMP` layer.
- Double-clicking any `PRECOMP` layer in the Viewer or Timeline steps right inside that Pre-Comp!
"""

import uuid
import bpy

from . import compat, effects_engine, layer_manager
from .properties import begin_sync_guard, end_sync_guard


_UI_SYNC_ATTRS = (
    "is_studio_mode",
    "previous_workspace_name",
    "active_tool",
    "active_workspace",
    "left_dock_tab",
    "right_dock_tab",
    "right_mid_tab",
    "show_timeline_modes",
    "timeline_view_mode",
    "left_dock_width",
    "right_dock_width",
    "show_left_dock",
    "show_right_dock",
    "show_timeline_overlay",
    "show_viewer_hud",
    "show_safe_guides",
    "time_display_frames",
    "timeline_height_ratio",
    "right_panel_info_open",
    "right_panel_preview_open",
    "right_panel_align_open",
    "right_panel_char_open",
    "right_panel_fx_open",
    "panel_layout_json",
    "project_tree_json",
    "color_depth_bpc",
)

_LAYER_COPY_ATTRS = (
    "visible", "solo", "locked", "effects_enabled", "is_3d", "label_color",
    "blend_mode", "track_matte_type", "track_matte_layer_uid",
    "in_frame", "out_frame", "position", "scale", "scale_linked",
    "rotation", "anchor_point", "opacity",
    "text_body", "font_size", "font_path", "font_bold_path", "font_italic_path", "font_bold_italic_path",
    "text_align_x", "text_align_y", "text_bold", "text_italic", "text_underline",
    "text_all_caps", "text_small_caps", "text_small_caps_scale", "text_shear",
    "letter_spacing", "word_spacing", "line_spacing", "text_offset",
    "text_extrude", "text_bevel", "text_bevel_resolution", "text_resolution",
    "text_fill_mode", "text_box_width", "text_color",
    "shape_kind", "shape_width", "shape_height", "corner_radius",
    "polygon_sides", "star_inner_ratio", "fill_enabled", "fill_color",
    "stroke_enabled", "stroke_color", "stroke_width",
    "trim_start", "trim_end", "trim_offset",
    "solid_width", "solid_height", "solid_color",
    "media_path", "image_ref", "video_loop", "video_start_frame",
    "floor_size", "floor_color", "floor_roughness", "floor_gloss_blur",
    "floor_streaks", "floor_falloff", "floor_breakup_scale",
    "floor_breakup_strength", "floor_reflectivity",
)

_EFFECT_COPY_ATTRS = (
    "effect_type", "name", "enabled", "expanded",
    "intensity", "radius", "amount", "threshold", "angle", "scale", "speed",
    "softness", "offset_x", "offset_y", "mix", "mode", "invert",
    "color_a", "color_b", "color_c", "color_d",
)

_ANIM_COPY_ATTRS = (
    "enabled", "preset", "ease_type", "start_frame", "duration_frames",
    "stagger", "range_start", "range_end", "range_offset",
    "amplitude", "wave_frequency", "tracking",
)


def list_compositions(active_scene=None) -> list:
    """Return all MotionLayers Composition scenes in the project (always includes active_scene)."""
    comps = []
    scenes = getattr(bpy.data, "scenes", None)
    if scenes is not None:
        for sc in scenes:
            ml = getattr(sc, "motion_layers", None)
            if ml is None:
                continue
            if sc == active_scene or getattr(ml, "is_comp", False) or len(ml.layers) > 0:
                comps.append(sc)
    if active_scene is not None and active_scene not in comps:
        comps.insert(0, active_scene)
    return comps


def _next_comp_name(prefix: str = "Comp") -> str:
    existing = set()
    scenes = getattr(bpy.data, "scenes", None)
    if scenes is not None:
        for sc in scenes:
            existing.add(sc.name)
    idx = 1
    while f"{prefix} {idx}" in existing:
        idx += 1
    return f"{prefix} {idx}"


def _would_create_cycle(parent_scene, child_scene) -> bool:
    """Return True if nesting child_scene inside parent_scene would create a circular reference."""
    if parent_scene is None or child_scene is None:
        return True
    if parent_scene == child_scene:
        return True
    visited = set()
    stack = [child_scene]
    while stack:
        cur = stack.pop()
        if cur is None or cur.name in visited:
            continue
        visited.add(cur.name)
        ml = getattr(cur, "motion_layers", None)
        if ml is None:
            continue
        for layer in ml.layers:
            if layer.layer_type == "PRECOMP" and layer.precomp_scene is not None:
                if layer.precomp_scene == parent_scene:
                    return True
                stack.append(layer.precomp_scene)
    return False


def _sync_studio_ui_state(src_scene, dst_scene) -> None:
    if src_scene is None or dst_scene is None or src_scene == dst_scene:
        return
    src_ml = getattr(src_scene, "motion_layers", None)
    dst_ml = getattr(dst_scene, "motion_layers", None)
    if src_ml is None or dst_ml is None:
        return
    for attr in _UI_SYNC_ATTRS:
        if hasattr(src_ml, attr) and hasattr(dst_ml, attr):
            try:
                setattr(dst_ml, attr, getattr(src_ml, attr))
            except Exception:
                pass
    try:
        from . import exporter
        exporter.sync_render_queue_across_scenes(src_scene)
    except Exception:
        pass


def get_comp_background_color(scene) -> tuple[float, float, float]:
    """Read the Composition's background RGB color from its Blender World shader."""
    world = getattr(scene, "world", None)
    if world is not None and getattr(world, "node_tree", None) is not None:
        bg = world.node_tree.nodes.get("Background")
        if bg is not None and len(bg.inputs) > 0:
            col = bg.inputs[0].default_value
            try:
                return (float(col[0]), float(col[1]), float(col[2]))
            except Exception:
                pass
    return (0.015, 0.016, 0.022)


def _setup_comp_world(scene, bg_rgb: tuple[float, float, float] = (0.015, 0.016, 0.022)) -> None:
    try:
        world = getattr(scene, "world", None)
        if world is None:
            world = bpy.data.worlds.new(f"ML_World_{scene.name}")
            scene.world = world
        if hasattr(world, "use_nodes") and not compat.is_blender_5():
            world.use_nodes = True
        if world.node_tree is not None:
            bg = world.node_tree.nodes.get("Background")
            if bg is None:
                bg = world.node_tree.nodes.new("ShaderNodeBackground")
                bg.name = "Background"
            if bg is not None and len(bg.inputs) > 0:
                bg.inputs[0].default_value = (float(bg_rgb[0]), float(bg_rgb[1]), float(bg_rgb[2]), 1.0)
                if len(bg.inputs) > 1:
                    bg.inputs[1].default_value = 1.0
    except Exception:
        pass


def apply_comp_settings(
    scene,
    name: str | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    start_frame: int | None = None,
    duration_frames: int | None = None,
    bg_color: tuple[float, float, float] | None = None,
    transparent_bg: bool | None = None,
    color_depth_bpc: str | None = None,
) -> str:
    """Apply Composition Settings (Ctrl+K) to the active Composition scene and sync camera/queue."""
    if scene is None:
        return "No active Composition."
    ml = getattr(scene, "motion_layers", None)
    old_name = scene.name

    if name is not None:
        clean = name.strip()
        if clean and clean != scene.name:
            scene.name = clean
            # Keep Render Queue comp_name references synced when a Comp is renamed
            for sc in getattr(bpy.data, "scenes", (scene,)):
                sml = getattr(sc, "motion_layers", None)
                if sml is not None and hasattr(sml, "render_queue"):
                    for item in sml.render_queue:
                        if item.comp_name == old_name:
                            item.comp_name = scene.name
            try:
                from . import project_folders
                project_folders.rename_comp_in_tree(scene, old_name, scene.name)
            except Exception:
                pass

    if width is not None:
        scene.render.resolution_x = max(64, min(8192, int(width)))
    if height is not None:
        scene.render.resolution_y = max(64, min(8192, int(height)))
    if fps is not None:
        scene.render.fps = max(1, min(120, int(fps)))
        if ml is not None and hasattr(ml, "export_fps"):
            ml.export_fps = int(scene.render.fps)
    if start_frame is not None:
        scene.frame_start = int(start_frame)
    if duration_frames is not None:
        dur = max(1, int(duration_frames))
        scene.frame_end = int(scene.frame_start) + dur - 1
    if transparent_bg is not None:
        scene.render.film_transparent = bool(transparent_bg)
        if ml is not None and hasattr(ml, "show_transparency_grid"):
            ml.show_transparency_grid = bool(transparent_bg)
    if bg_color is not None:
        _setup_comp_world(scene, (float(bg_color[0]), float(bg_color[1]), float(bg_color[2])))
    if color_depth_bpc is not None:
        try:
            from . import exporter
            exporter.apply_project_color_depth(scene, color_depth_bpc, sync_all_comps=True)
        except Exception:
            pass

    if ml is not None:
        ml.is_comp = True
        layer_manager.get_comp_camera(scene)
        layer_manager.sync_all_visibility(scene)

    try:
        from . import gpu_viewer
        gpu_viewer.request_camera_fit(4)
    except Exception:
        pass

    bpc_str = ""
    try:
        from . import exporter
        bpc_str = f" · {exporter.get_project_bpc(scene)} bpc"
    except Exception:
        pass
    return (
        f"Comp '{scene.name}': {scene.render.resolution_x}x{scene.render.resolution_y} "
        f"@ {scene.render.fps}fps ({scene.frame_end - scene.frame_start + 1}f){bpc_str}"
    )


def create_composition(
    context,
    name: str | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    duration_frames: int | None = None,
    switch: bool = True,
):
    """Create a brand-new After Effects-style Composition (backed by an isolated Blender Scene)."""
    cur_scene = getattr(context, "scene", None) if context is not None else None
    if cur_scene is not None and hasattr(cur_scene, "motion_layers"):
        cur_scene.motion_layers.is_comp = True

    comp_name = (name or "").strip() or _next_comp_name("Comp")
    new_scene = bpy.data.scenes.new(comp_name)

    res_x = int(width) if width else (int(cur_scene.render.resolution_x) if cur_scene else 1920)
    res_y = int(height) if height else (int(cur_scene.render.resolution_y) if cur_scene else 1080)
    comp_fps = int(fps) if fps else (int(cur_scene.render.fps) if cur_scene else 30)
    dur = int(duration_frames) if duration_frames else (
        max(30, int(cur_scene.frame_end - cur_scene.frame_start + 1)) if cur_scene else 150
    )

    compat.set_eevee_engine(new_scene)
    new_scene.render.resolution_x = res_x
    new_scene.render.resolution_y = res_y
    new_scene.render.fps = comp_fps
    new_scene.frame_start = 1
    new_scene.frame_end = dur
    new_scene.frame_current = 1

    _setup_comp_world(new_scene)
    _sync_studio_ui_state(cur_scene, new_scene)
    new_scene.motion_layers.is_comp = True
    try:
        from . import exporter
        inherited_bpc = exporter.get_project_bpc(cur_scene) if cur_scene is not None else "8"
        exporter.apply_project_color_depth(new_scene, inherited_bpc, sync_all_comps=False)
    except Exception:
        pass

    # Build isolated Collection + front-facing Camera + 2D Rig at world origin (0, 0, 0)
    layer_manager.get_or_create_collection(new_scene)
    cam = layer_manager.get_comp_camera(new_scene)
    if cam is not None and cam.data is not None:
        if hasattr(cam.data, "show_passepartout"):
            cam.data.show_passepartout = True
        if hasattr(cam.data, "passepartout_alpha"):
            cam.data.passepartout_alpha = 0.92
    layer_manager.get_or_create_2d_rig(new_scene)

    if switch:
        switch_composition(context, new_scene)
    return new_scene


def switch_composition(context, target_scene) -> bool:
    """Switch the active Composition smoothly while keeping Motion Studio running."""
    if target_scene is None or not hasattr(target_scene, "motion_layers"):
        return False

    from . import gpu_viewer, workspace_ui

    win = workspace_ui._get_active_window(context)
    cur_scene = getattr(win, "scene", None) if win is not None else getattr(context, "scene", None)
    if cur_scene is not None and hasattr(cur_scene, "motion_layers"):
        cur_scene.motion_layers.is_comp = True

    _sync_studio_ui_state(cur_scene, target_scene)
    target_scene.motion_layers.is_comp = True

    # Switch active Blender window scene cleanly
    if win is not None:
        win.scene = target_scene
    if context is not None and hasattr(context, "scene") and win is None:
        try:
            context.scene = target_scene
        except Exception:
            pass

    cam = layer_manager.get_comp_camera(target_scene)
    layer_manager.get_or_create_2d_rig(target_scene)
    layer_manager.sync_all_layer_depths(target_scene)
    layer_manager.sync_all_visibility(target_scene)

    if win is not None and win.screen is not None:
        _area, _reg, space, rv3d = workspace_ui._find_main_view3d(win.screen)
        if space is not None and cam is not None:
            space.camera = cam
        if rv3d is not None and not target_scene.motion_layers.viewer_orbit_mode:
            rv3d.view_perspective = "CAMERA"
        gpu_viewer.request_camera_fit(4)
        workspace_ui._tag_redraw_all(win)

    return True


def add_comp_as_layer(parent_scene, child_scene, name: str | None = None):
    """Insert an existing Composition into parent_scene as a live nested PRECOMP layer."""
    if parent_scene is None or child_scene is None:
        return None, "Invalid composition."
    if _would_create_cycle(parent_scene, child_scene):
        return None, f"Cannot nest '{child_scene.name}' inside '{parent_scene.name}' (circular reference)."

    child_scene.motion_layers.is_comp = True
    layer_manager.get_or_create_collection(child_scene)
    layer_manager.get_or_create_2d_rig(child_scene)

    layer = layer_manager.create_layer(
        parent_scene,
        "PRECOMP",
        name=name or child_scene.name,
        precomp_scene=child_scene,
    )
    child_dur = max(1, int(child_scene.frame_end - child_scene.frame_start))
    layer.in_frame = parent_scene.frame_start
    layer.out_frame = min(parent_scene.frame_end, parent_scene.frame_start + child_dur)
    layer_manager.sync_all_visibility(parent_scene)
    return layer, f"Added Comp '{child_scene.name}' as Pre-Comp layer"


def precompose_active_layer(context, name: str | None = None, open_new_comp: bool = False):
    """After Effects Pre-Compose (Ctrl+Shift+C): move active layer into a new nested Pre-Comp."""
    parent_scene = getattr(context, "scene", None) if context is not None else None
    if parent_scene is None or not hasattr(parent_scene, "motion_layers"):
        return None, None, "No active composition."

    ml = parent_scene.motion_layers
    src_idx = ml.active_layer_index
    if not (0 <= src_idx < len(ml.layers)):
        return None, None, "Select a layer to Pre-Compose first."

    src = ml.layers[src_idx]
    comp_name = (name or "").strip() or _next_comp_name(f"{src.name} Comp")
    child_scene = create_composition(
        context,
        name=comp_name,
        width=parent_scene.render.resolution_x,
        height=parent_scene.render.resolution_y,
        fps=parent_scene.render.fps,
        duration_frames=max(30, int(parent_scene.frame_end - parent_scene.frame_start + 1)),
        switch=False,
    )

    # Snapshot source properties before creating clone inside child_scene
    src_type = src.layer_type
    src_name = src.name
    src_is_3d = bool(src.is_3d)
    src_precomp_ref = src.precomp_scene if src_type == "PRECOMP" else None
    src_in = int(src.in_frame)
    src_out = int(src.out_frame)
    src_blend = src.blend_mode
    src_matte = src.track_matte_type
    src_parent_obj = src.parent_object

    copied_props = {}
    for attr in _LAYER_COPY_ATTRS:
        if hasattr(src, attr):
            val = getattr(src, attr)
            copied_props[attr] = tuple(val) if hasattr(val, "__len__") and not isinstance(val, str) else val

    copied_effects = []
    for eff in src.effects:
        ed = {}
        for attr in _EFFECT_COPY_ATTRS:
            if hasattr(eff, attr):
                v = getattr(eff, attr)
                ed[attr] = tuple(v) if hasattr(v, "__len__") and not isinstance(v, str) else v
        copied_effects.append(ed)

    copied_anim = {}
    for attr in _ANIM_COPY_ATTRS:
        if hasattr(src.text_animator, attr):
            copied_anim[attr] = getattr(src.text_animator, attr)

    # Create matching layer inside child_scene
    kw = {}
    if src_precomp_ref is not None:
        kw["precomp_scene"] = src_precomp_ref
    child_layer = layer_manager.create_layer(
        child_scene,
        src_type,
        name=src_name,
        is_3d=src_is_3d,
        **kw,
    )
    guard = begin_sync_guard()
    try:
        for attr, val in copied_props.items():
            if hasattr(child_layer, attr):
                try:
                    setattr(child_layer, attr, val)
                except Exception:
                    pass
        for attr, val in copied_anim.items():
            if hasattr(child_layer.text_animator, attr):
                try:
                    setattr(child_layer.text_animator, attr, val)
                except Exception:
                    pass
        for ed in copied_effects:
            ne = child_layer.effects.add()
            ne.uid = uuid.uuid4().hex[:8]
            for attr, val in ed.items():
                if hasattr(ne, attr):
                    try:
                        setattr(ne, attr, val)
                    except Exception:
                        pass
    finally:
        end_sync_guard(guard)

    layer_manager.rebuild_layer_geometry(child_scene, child_layer)
    layer_manager.sync_layer_transform_to_object(child_scene, child_layer)
    effects_engine.rebuild_layer_material(child_scene, child_layer)
    layer_manager.sync_all_visibility(child_scene)

    # Replace source layer in parent_scene with a live PRECOMP layer at the same stack index!
    layer_manager.delete_layer(parent_scene, src_idx)
    pre_layer = layer_manager.create_layer(
        parent_scene,
        "PRECOMP",
        name=comp_name,
        precomp_scene=child_scene,
        insert_at_top=True,
    )
    pre_layer.in_frame = src_in
    pre_layer.out_frame = src_out
    pre_layer.blend_mode = src_blend
    pre_layer.track_matte_type = src_matte
    if src_parent_obj is not None:
        pre_layer.parent_object = src_parent_obj
        layer_manager.apply_layer_parenting(parent_scene, pre_layer)

    # Move newly created precomp layer into original stack slot
    target_idx = min(src_idx, max(0, len(ml.layers) - 1))
    if target_idx != 0:
        layer_manager.reorder_layer(parent_scene, 0, target_idx)
        pre_layer = ml.layers[target_idx]
    ml.active_layer_index = target_idx

    layer_manager.sync_all_visibility(parent_scene)
    if open_new_comp:
        switch_composition(context, child_scene)

    return pre_layer, child_scene, f"Pre-Composed '{src_name}' -> '{comp_name}' (double-click to edit)"


def delete_composition(context, target_scene) -> tuple[bool, str]:
    """Safely delete a Composition scene if at least one other scene exists."""
    scenes = list(getattr(bpy.data, "scenes", []))
    if len(scenes) <= 1 or target_scene is None:
        return False, "Cannot delete the only Composition in the project."

    # Clear any PRECOMP pointers referencing target_scene
    for sc in scenes:
        if sc == target_scene or not hasattr(sc, "motion_layers"):
            continue
        for layer in sc.motion_layers.layers:
            if layer.layer_type == "PRECOMP" and layer.precomp_scene == target_scene:
                layer.precomp_scene = None
                if layer.object_ref is not None and hasattr(layer.object_ref, "instance_collection"):
                    layer.object_ref.instance_collection = None

    cur_scene = getattr(context, "scene", None) if context is not None else None
    if cur_scene == target_scene:
        fallback = next((s for s in list_compositions(cur_scene) if s != target_scene), None)
        if fallback is None:
            fallback = next((s for s in scenes if s != target_scene), None)
        if fallback is not None:
            switch_composition(context, fallback)

    tname = target_scene.name
    try:
        bpy.data.scenes.remove(target_scene)
    except Exception as exc:
        return False, f"Could not delete '{tname}': {exc}"
    return True, f"Deleted Composition '{tname}'"
