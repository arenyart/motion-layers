# SPDX-License-Identifier: GPL-3.0-or-later
"""Composition Render & Export Engine + After Effects Render Queue (Blender 4.2–5.3+).

Fixes & capabilities:
  - Full native Blender Render & Output Settings support ('BLENDER' mode preserves user's
    exact Engine, Samples, File Format, Color Depth, FFmpeg Container/Codec/Audio & Color Mgmt)
  - Rich AE-style Output Module presets (H.264 MP4, QuickTime ProRes Alpha, PNG Sequence,
    OpenEXR 16-bit Sequence, Single Frame PNG)
  - Safe writable output-path resolution even on unsaved .blend files (never fails on '/'!)
  - Blender 5.0+ `image_settings.media_type` compatibility alongside Blender 4.2–4.5
  - Non-freezing interactive Render Window launch from Motion Studio (`INVOKE_DEFAULT` via timer)
    plus clean synchronous batch execution for Render Queue & headless Blender!
"""

import os
import tempfile
import bpy

from . import compat, effects_engine, layer_manager


# ---------------------------------------------------------------------------
# Safe Cross-Platform Path & Blender 4.2–5.3+ Format Helpers
# ---------------------------------------------------------------------------

def _safe_filename(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "_" for ch in (name or "Comp").strip())
    return cleaned or "Comp"


def get_default_render_dir() -> str:
    """Return a guaranteed-writable default render directory (project dir if saved, else ~/MotionLayers_Renders or tempdir)."""
    blend_fp = getattr(bpy.data, "filepath", "") or ""
    if blend_fp:
        d = os.path.join(os.path.dirname(blend_fp), "renders")
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            pass
    try:
        home_dir = os.path.join(os.path.expanduser("~"), "MotionLayers_Renders")
        os.makedirs(home_dir, exist_ok=True)
        return home_dir
    except Exception:
        pass
    tmp = getattr(bpy.app, "tempdir", "") or tempfile.gettempdir()
    return tmp or "/tmp"


def resolve_output_path(raw_path: str, comp_name: str = "Comp") -> str:
    """Resolve Blender paths cleanly, safely redirecting relative '//' paths when the .blend is unsaved."""
    p = (raw_path or "").strip()
    if not p or p in ("/tmp/", "/tmp", "\\tmp\\"):
        return os.path.join(get_default_render_dir(), _safe_filename(comp_name))

    blend_fp = getattr(bpy.data, "filepath", "") or ""
    if p.startswith("//"):
        if blend_fp:
            resolved = bpy.path.abspath(p)
        else:
            rel = p[2:].lstrip("/\\") or _safe_filename(comp_name)
            resolved = os.path.join(get_default_render_dir(), rel)
    else:
        resolved = bpy.path.abspath(p)

    # Guard against accidental root-level file paths like '/motion_render'
    parent = os.path.dirname(resolved)
    if not parent or parent in ("/", "\\"):
        resolved = os.path.join(get_default_render_dir(), os.path.basename(resolved) or _safe_filename(comp_name))
    return resolved


def _ensure_parent_dir(filepath: str) -> tuple[bool, str]:
    parent = os.path.dirname(filepath)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as exc:
            return False, f"Cannot create output folder '{parent}': {exc}"
    return True, ""


def set_image_format_compat(image_settings, file_format: str) -> None:
    """Set `scene.render.image_settings.file_format` safely across Blender 4.2–5.3+ (handling 5.0 media_type)."""
    if hasattr(image_settings, "media_type"):
        try:
            if file_format == "FFMPEG":
                image_settings.media_type = "VIDEO"
            elif file_format == "OPEN_EXR_MULTILAYER":
                image_settings.media_type = "MULTI_LAYER_IMAGE"
            else:
                image_settings.media_type = "IMAGE"
        except Exception:
            pass
    try:
        image_settings.file_format = file_format
    except Exception:
        pass


def set_color_mode_safe(image_settings, want_alpha: bool) -> None:
    """Apply RGBA when requested and supported by the active format/codec, gracefully falling back to RGB."""
    desired = "RGBA" if want_alpha else "RGB"
    try:
        image_settings.color_mode = desired
    except Exception:
        try:
            image_settings.color_mode = "RGB"
        except Exception:
            pass


def _set_engine_override(scene, engine_override: str) -> None:
    if not engine_override or engine_override == "SCENE":
        return
    if engine_override == "EEVEE":
        compat.set_eevee_engine(scene)
    elif engine_override == "CYCLES":
        try:
            scene.render.engine = "CYCLES"
        except Exception:
            pass
    elif engine_override == "WORKBENCH":
        try:
            scene.render.engine = "BLENDER_WORKBENCH"
        except Exception:
            pass


VALID_COLOR_DEPTHS = ("8", "16", "32")
_MULTI_DEPTH_FORMATS = ("PNG", "TIFF", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "JPEG2000", "DPX")
_FLOAT_32_FORMATS = ("OPEN_EXR", "OPEN_EXR_MULTILAYER")
_NO_8BIT_FORMATS = ("OPEN_EXR", "OPEN_EXR_MULTILAYER", "CINEON", "HDR")


def get_project_bpc(scene) -> str:
    """Return the active project's bits-per-channel setting ('8', '16', or '32')."""
    if scene is None:
        return "8"
    ml = getattr(scene, "motion_layers", None)
    bpc = str(getattr(ml, "color_depth_bpc", "") or "") if ml is not None else ""
    if bpc in VALID_COLOR_DEPTHS:
        return bpc
    rd = getattr(scene, "render", None)
    img = getattr(rd, "image_settings", None) if rd is not None else None
    raw = str(getattr(img, "color_depth", "8") or "8") if img is not None else "8"
    return raw if raw in VALID_COLOR_DEPTHS else "8"


def _apply_color_depth_to_single_scene(sc, bpc: str) -> tuple[str, str]:
    """Apply real Blender bit-depth settings (image_settings.color_depth, file_format compatibility,
    compositor_precision, dither_intensity) to a single Scene. Returns (format, actual_depth)."""
    rd = getattr(sc, "render", None)
    img = getattr(rd, "image_settings", None) if rd is not None else None
    fmt = str(getattr(img, "file_format", "PNG")) if img is not None else "PNG"
    actual_depth = bpc

    if rd is not None:
        # Compositor precision (Blender 4.2–5.x): FULL (32-bit float) for 16/32 bpc, AUTO for 8 bpc
        if hasattr(rd, "compositor_precision"):
            try:
                rd.compositor_precision = "FULL" if bpc in ("16", "32") else "AUTO"
            except Exception:
                pass
        # Disable 8-bit anti-banding dither in high-bit-depth 16/32 bpc modes
        if hasattr(rd, "dither_intensity"):
            try:
                rd.dither_intensity = 0.0 if bpc in ("16", "32") else 1.0
            except Exception:
                pass

    if img is not None:
        if bpc == "32":
            # Only OpenEXR formats support true 32-bit Full Float in Blender
            if fmt not in _FLOAT_32_FORMATS:
                set_image_format_compat(img, "OPEN_EXR")
                fmt = str(getattr(img, "file_format", "OPEN_EXR"))
            try:
                img.color_depth = "32"
                actual_depth = str(getattr(img, "color_depth", "32"))
            except (TypeError, ValueError):
                set_image_format_compat(img, "OPEN_EXR")
                fmt = str(getattr(img, "file_format", "OPEN_EXR"))
                try:
                    img.color_depth = "32"
                    actual_depth = str(getattr(img, "color_depth", "32"))
                except Exception:
                    pass
        elif bpc == "16":
            # PNG, TIFF, OPEN_EXR, OPEN_EXR_MULTILAYER, JPEG2000, DPX support 16-bit
            if fmt not in _MULTI_DEPTH_FORMATS:
                set_image_format_compat(img, "PNG")
                fmt = str(getattr(img, "file_format", "PNG"))
            try:
                img.color_depth = "16"
                actual_depth = str(getattr(img, "color_depth", "16"))
            except (TypeError, ValueError):
                set_image_format_compat(img, "PNG")
                fmt = str(getattr(img, "file_format", "PNG"))
                try:
                    img.color_depth = "16"
                    actual_depth = str(getattr(img, "color_depth", "16"))
                except Exception:
                    pass
        else:  # "8"
            # OpenEXR/HDR/Cineon do not support 8-bit integer, so switch cleanly to PNG
            if fmt in _NO_8BIT_FORMATS:
                set_image_format_compat(img, "PNG")
                fmt = str(getattr(img, "file_format", "PNG"))
            try:
                img.color_depth = "8"
                actual_depth = str(getattr(img, "color_depth", "8"))
            except (TypeError, ValueError):
                set_image_format_compat(img, "PNG")
                fmt = str(getattr(img, "file_format", "PNG"))
                try:
                    img.color_depth = "8"
                    actual_depth = str(getattr(img, "color_depth", "8"))
                except Exception:
                    pass

    return fmt, actual_depth


def apply_project_color_depth(scene, bpc: str, sync_all_comps: bool = True) -> str:
    """Set real project bits-per-channel ('8', '16', or '32') across Blender scene render & compositor settings."""
    from .properties import begin_sync_guard, end_sync_guard

    norm = str(bpc or "8").strip()
    if norm not in VALID_COLOR_DEPTHS:
        norm = "8"
    if scene is None:
        return f"Color Depth -> {norm} bpc"

    targets = []
    if sync_all_comps:
        scenes = getattr(bpy.data, "scenes", None)
        if scenes is not None:
            for sc in scenes:
                if hasattr(sc, "motion_layers"):
                    targets.append(sc)
    if scene not in targets:
        targets.insert(0, scene)

    active_fmt = "PNG"
    active_depth = norm
    prev_guard = begin_sync_guard()
    try:
        for sc in targets:
            sml = getattr(sc, "motion_layers", None)
            if sml is not None and hasattr(sml, "color_depth_bpc"):
                try:
                    sml.color_depth_bpc = norm
                except Exception:
                    pass
            fmt, depth = _apply_color_depth_to_single_scene(sc, norm)
            if sc == scene:
                active_fmt = fmt
                active_depth = depth
    finally:
        end_sync_guard(prev_guard)

    if norm == "32":
        return f"Color Depth -> 32 bpc Float ({active_fmt} {active_depth}-bit · Full Float Compositor)"
    if norm == "16":
        return f"Color Depth -> 16 bpc ({active_fmt} {active_depth}-bit · Full Float Compositor)"
    return f"Color Depth -> 8 bpc ({active_fmt} {active_depth}-bit · Auto Compositor)"


def cycle_project_color_depth(scene, sync_all_comps: bool = True) -> str:
    """Cycle project color depth 8 -> 16 -> 32 -> 8 bpc (After Effects Alt+Click shortcut)."""
    cur = get_project_bpc(scene)
    nxt = {"8": "16", "16": "32", "32": "8"}.get(cur, "8")
    return apply_project_color_depth(scene, nxt, sync_all_comps=sync_all_comps)


def apply_output_preset_to_scene(scene: bpy.types.Scene, preset_id: str, transparent: bool | None = None) -> str:
    """Apply an AE-style Output Module preset directly onto Blender's native `scene.render` settings."""
    render = scene.render
    img = render.image_settings
    use_alpha = bool(render.film_transparent) if transparent is None else bool(transparent)
    render.film_transparent = use_alpha
    proj_bpc = get_project_bpc(scene)

    if preset_id == "MP4":
        set_image_format_compat(img, "FFMPEG")
        try:
            render.ffmpeg.format = "MPEG4"
            render.ffmpeg.codec = "H264"
            render.ffmpeg.constant_rate_factor = "HIGH"
            render.ffmpeg.ffmpeg_preset = "GOOD"
            if hasattr(render.ffmpeg, "audio_codec"):
                render.ffmpeg.audio_codec = "AAC"
        except Exception:
            pass
        set_color_mode_safe(img, False)
        return "Applied preset: H.264 MP4 (High Quality)"

    if preset_id == "PRORES_MOV":
        set_image_format_compat(img, "FFMPEG")
        try:
            render.ffmpeg.format = "QUICKTIME"
            # Prefer Apple ProRes / QT RLE / PNG for true RGBA alpha support
            try:
                render.ffmpeg.codec = "PNG" if use_alpha else "H264"
            except Exception:
                render.ffmpeg.codec = "H264"
            if hasattr(render.ffmpeg, "audio_codec"):
                render.ffmpeg.audio_codec = "PCM"
        except Exception:
            pass
        set_color_mode_safe(img, use_alpha)
        return "Applied preset: QuickTime MOV" + (" (RGBA Alpha)" if use_alpha else "")

    if preset_id == "PNG_SEQ":
        set_image_format_compat(img, "PNG")
        set_color_mode_safe(img, use_alpha)
        png_depth = "16" if proj_bpc in ("16", "32") else "8"
        try:
            img.color_depth = png_depth
            img.compression = 15
        except Exception:
            pass
        return f"Applied preset: PNG {png_depth}-bit Sequence" + (" (RGBA)" if use_alpha else " (RGB)")

    if preset_id == "EXR_SEQ":
        set_image_format_compat(img, "OPEN_EXR")
        set_color_mode_safe(img, use_alpha)
        exr_depth = "32" if proj_bpc == "32" else "16"
        try:
            img.color_depth = exr_depth
            img.exr_codec = "ZIP"
        except Exception:
            pass
        lbl = "32-bit Float" if exr_depth == "32" else "16-bit Half"
        return f"Applied preset: OpenEXR {lbl} Sequence"

    if preset_id == "PNG_FRAME":
        set_image_format_compat(img, "PNG")
        set_color_mode_safe(img, use_alpha)
        png_depth = "16" if proj_bpc in ("16", "32") else "8"
        try:
            img.color_depth = png_depth
            img.compression = 15
        except Exception:
            pass
        return f"Applied preset: Single Frame PNG ({png_depth}-bit)"

    return "Using current Blender Output Properties"


def describe_scene_render_summary(scene: bpy.types.Scene) -> str:
    """Return a concise human-readable summary of a Composition's active Blender Render & Output settings."""
    if scene is None:
        return "No Scene"
    r = scene.render
    eng_raw = str(getattr(r, "engine", "EEVEE"))
    if "EEVEE" in eng_raw:
        eng = "EEVEE"
    elif "CYCLES" in eng_raw:
        eng = "Cycles"
    elif "WORKBENCH" in eng_raw:
        eng = "Workbench"
    else:
        eng = eng_raw[:10]

    img = getattr(r, "image_settings", None)
    ff = str(getattr(img, "file_format", "PNG")) if img is not None else "PNG"
    if ff == "FFMPEG":
        ffm = getattr(r, "ffmpeg", None)
        cont = str(getattr(ffm, "format", "MPEG4")) if ffm is not None else "MPEG4"
        cod = str(getattr(ffm, "codec", "H264")) if ffm is not None else "H264"
        fmt_str = f"{cont}/{cod}"
    else:
        depth = str(getattr(img, "color_depth", "")) if img is not None else ""
        fmt_str = f"{ff}" + (f" {depth}b" if depth else "")
    return f"{eng} · {fmt_str}"


_PENDING_RENDER_RESTORE: dict | None = None
_ASYNC_QUEUE_STATE: dict | None = None


def _restore_pending_render_state() -> None:
    """Restore temporary render settings (frame range, scale, engine, lock_interface, display_type) on main thread."""
    global _PENDING_RENDER_RESTORE
    snap = _PENDING_RENDER_RESTORE
    _PENDING_RENDER_RESTORE = None
    if not snap:
        return
    sc = getattr(bpy.data, "scenes", None)
    scene = sc.get(snap["scene_name"]) if sc is not None else None
    if scene is not None:
        try:
            scene.frame_start = snap["orig_start"]
            scene.frame_end = snap["orig_end"]
            scene.render.resolution_percentage = snap["orig_scale"]
            if snap.get("restore_engine") and snap.get("orig_engine"):
                scene.render.engine = snap["orig_engine"]
            if snap.get("orig_lock_interface") is not None and hasattr(scene.render, "use_lock_interface"):
                scene.render.use_lock_interface = snap["orig_lock_interface"]
        except Exception:
            pass
    if snap.get("orig_display_type") is not None:
        try:
            prefs = getattr(bpy.context, "preferences", None)
            if prefs is not None and hasattr(prefs, "view") and hasattr(prefs.view, "render_display_type"):
                prefs.view.render_display_type = snap["orig_display_type"]
        except Exception:
            pass


def _advance_async_render_queue(cancelled: bool = False) -> None:
    """Finish the active GUI Render Queue item and kick off the next queued item safely on the main thread."""
    global _ASYNC_QUEUE_STATE
    qstate = _ASYNC_QUEUE_STATE
    if not qstate:
        return
    sc_map = getattr(bpy.data, "scenes", None)
    owner_scene = sc_map.get(qstate["owner_scene"]) if sc_map is not None else None
    cur_uid = qstate.get("current_uid", "")

    if owner_scene is not None and hasattr(owner_scene, "motion_layers"):
        rq = getattr(owner_scene.motion_layers, "render_queue", ())
        for it in rq:
            if it.uid == cur_uid:
                if cancelled:
                    it.status = "QUEUED"
                    it.status_message = "Render cancelled"
                else:
                    it.status = "DONE"
                    it.status_message = qstate.get("current_msg", "Render complete")
                break
        sync_render_queue_across_scenes(owner_scene)

    if cancelled:
        _ASYNC_QUEUE_STATE = None
        try:
            from . import workspace_ui
            workspace_ui._UI_STATE.set_status("Render Queue cancelled")
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        return

    remaining = qstate.get("remaining_uids", [])
    if not remaining or owner_scene is None or not hasattr(owner_scene, "motion_layers"):
        done_cnt = int(qstate.get("completed_count", 0)) + 1
        _ASYNC_QUEUE_STATE = None
        try:
            from . import workspace_ui
            workspace_ui._UI_STATE.set_status(f"Render Queue complete ({done_cnt} composition(s))")
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        return

    qstate["completed_count"] = int(qstate.get("completed_count", 0)) + 1
    next_uid = remaining.pop(0)
    rq = getattr(owner_scene.motion_layers, "render_queue", ())
    next_item = next((it for it in rq if it.uid == next_uid and it.enabled), None)
    if next_item is None:
        _advance_async_render_queue(cancelled=False)
        return

    qstate["current_uid"] = next_item.uid
    ok, msg = render_queue_item(None, owner_scene, next_item, interactive=True, _from_async_queue=True)
    if ok:
        qstate["current_msg"] = msg
    else:
        _advance_async_render_queue(cancelled=False)


def notify_render_finished(cancelled: bool = False) -> None:
    """Called from Blender's render_complete / render_cancel handlers; defers UI/state cleanup onto the main thread."""
    def _on_main_thread():
        layer_manager.set_render_active(False)
        _restore_pending_render_state()
        _advance_async_render_queue(cancelled=cancelled)
        try:
            from . import workspace_ui
            if not _ASYNC_QUEUE_STATE:
                workspace_ui._UI_STATE.set_status("Render cancelled" if cancelled else "Render complete!")
            workspace_ui._tag_redraw_all()
        except Exception:
            pass
        return None

    has_timers = hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register")
    if has_timers and not getattr(bpy.app, "background", False):
        try:
            bpy.app.timers.register(_on_main_thread, first_interval=0.05)
            return
        except Exception:
            pass
    _on_main_thread()


def _prepare_scene_for_render(scene: bpy.types.Scene) -> None:
    """Ensure handlers, active camera, visibility, masks, text animators, and Compositor FX are synced on main thread."""
    layer_manager.register_handlers()
    cam = layer_manager.get_comp_camera(scene)
    if cam is not None and scene.camera is None:
        scene.camera = cam
    layer_manager.sync_all_visibility(scene, sync_compositor=False)
    # Sync masks & text animators safely on the main thread before rendering starts
    ml = getattr(scene, "motion_layers", None)
    if ml is not None:
        from . import masks_engine, text_animators
        for layer in ml.layers:
            if getattr(layer, "masks", None):
                try:
                    masks_engine.sync_layer_masks_live(scene, layer, frame=scene.frame_current)
                except Exception:
                    pass
            if layer.layer_type == "TEXT" and getattr(layer.text_animator, "enabled", False):
                try:
                    text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
                except Exception:
                    pass
    effects_engine.sync_adjustment_compositor(scene)
    effects_engine.sync_adjustment_compositor_for_frame(scene, scene.frame_current)


def _stop_playback_if_running() -> None:
    """Stop viewport animation playback and RAM Preview timers before launching a render to prevent crashes."""
    try:
        from . import ram_cache
        if ram_cache.is_caching():
            ram_cache.stop_caching()
        if ram_cache.is_ram_playing():
            ram_cache.stop_ram_playback(sync_scene_frame=True)
    except Exception:
        pass
    try:
        from . import workspace_ui
        win = workspace_ui._get_active_window()
        if win is not None and win.screen is not None and getattr(win.screen, "is_animation_playing", False):
            workspace_ui.toggle_playback()
    except Exception:
        pass


def _build_render_override_kw() -> dict:
    """Build a valid window/screen/area/region context override dict for invoking bpy.ops.render.render from a timer."""
    kw = {}
    try:
        from . import workspace_ui
        win = workspace_ui._get_active_window()
        if win is not None:
            kw["window"] = win
            if getattr(win, "screen", None) is not None:
                kw["screen"] = win.screen
                v3d_area, win_region, _sp, _rv = workspace_ui._find_main_view3d(win.screen)
                if v3d_area is not None:
                    kw["area"] = v3d_area
                    if win_region is not None:
                        kw["region"] = win_region
                elif len(getattr(win.screen, "areas", ())) > 0:
                    kw["area"] = win.screen.areas[0]
    except Exception:
        pass
    return kw


def _render_op_supports_scene_arg() -> bool:
    try:
        rna = bpy.ops.render.render.get_rna_type()
        return "scene" in rna.properties
    except Exception:
        return False


def _invoke_blender_render(
    animation: bool,
    write_still: bool,
    interactive: bool,
    scene_name: str = "",
) -> tuple[bool, str]:
    """Launch Blender's real renderer safely — using temp_override + INVOKE_DEFAULT via timer in GUI."""
    if layer_manager.is_render_active():
        return False, "A render is already in progress."

    is_bg = bool(getattr(bpy.app, "background", False))
    has_timers = hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register")
    _stop_playback_if_running()

    if interactive and not is_bg and has_timers:
        def _run_deferred():
            if layer_manager.is_render_active():
                return None
            render_kw = {"animation": animation, "write_still": write_still}
            if scene_name and _render_op_supports_scene_arg():
                render_kw["scene"] = scene_name
            override_kw = _build_render_override_kw()
            layer_manager.set_render_active(True)
            try:
                if override_kw and hasattr(bpy.context, "temp_override"):
                    with bpy.context.temp_override(**override_kw):
                        res = bpy.ops.render.render("INVOKE_DEFAULT", **render_kw)
                else:
                    res = bpy.ops.render.render("INVOKE_DEFAULT", **render_kw)
                job_running = False
                try:
                    fn = getattr(bpy.app, "is_job_running", None)
                    job_running = bool(callable(fn) and fn("RENDER"))
                except Exception:
                    pass
                is_cancelled = isinstance(res, set) and "CANCELLED" in res
                is_running_modal = isinstance(res, set) and "RUNNING_MODAL" in res
                if is_cancelled or (not is_running_modal and not job_running and layer_manager._IS_RENDERING):
                    notify_render_finished(cancelled=is_cancelled)
            except Exception as exc:
                print(f"[MotionLayers] Interactive render launch failed: {exc}")
                layer_manager.set_render_active(False)
                _restore_pending_render_state()
                try:
                    from . import workspace_ui
                    workspace_ui._UI_STATE.set_status(f"Render error: {exc}")
                    workspace_ui._tag_redraw_all()
                except Exception:
                    pass
            return None

        bpy.app.timers.register(_run_deferred, first_interval=0.05)
        return True, "Started Blender Render Window..."

    # Synchronous render (headless background Blender or unit tests)
    render_kw = {"animation": animation, "write_still": write_still}
    if scene_name and _render_op_supports_scene_arg():
        render_kw["scene"] = scene_name
    layer_manager.set_render_active(True)
    try:
        bpy.ops.render.render(**render_kw)
    finally:
        layer_manager.set_render_active(False)
    return True, "Render complete"


def render_composition(
    scene: bpy.types.Scene,
    mode: str = "AUTO",
    interactive: bool = False,
    output_format: str | None = None,
    output_path_override: str | None = None,
    transparent_override: bool | None = None,
    use_work_area_override: bool | None = None,
    resolution_scale_override: int | None = None,
    engine_override: str = "SCENE",
) -> tuple[bool, str]:
    """Configure and render the active MotionLayers composition using Blender's native renderer.

    mode:
      - 'AUTO': Single frame if output_format == 'PNG_FRAME', else Animation
      - 'FRAME': Render single current frame (F12) using scene's native Blender Render settings
      - 'ANIMATION': Render animation (Ctrl+F12) using scene's native Blender Render settings
    """
    global _PENDING_RENDER_RESTORE
    if layer_manager.is_render_active():
        return False, "A render is already in progress."

    ml = scene.motion_layers
    fmt = output_format if output_format is not None else getattr(ml, "export_format", "BLENDER")
    render = scene.render
    is_deferred_gui = bool(
        interactive
        and not getattr(bpy.app, "background", False)
        and hasattr(bpy.app, "timers")
        and hasattr(bpy.app.timers, "register")
    )

    # Save scene render state that we temporarily adjust
    orig_start, orig_end = scene.frame_start, scene.frame_end
    orig_scale = getattr(render, "resolution_percentage", 100)
    orig_engine = getattr(render, "engine", "")
    orig_lock_interface = getattr(render, "use_lock_interface", None) if hasattr(render, "use_lock_interface") else None
    orig_display_type = None

    use_work = bool(scene.use_preview_range) if use_work_area_override is None else bool(use_work_area_override)
    if use_work and hasattr(scene, "frame_preview_start"):
        scene.frame_start = scene.frame_preview_start
        scene.frame_end = scene.frame_preview_end

    if resolution_scale_override is not None and resolution_scale_override > 0:
        render.resolution_percentage = int(max(10, min(200, resolution_scale_override)))

    _set_engine_override(scene, engine_override)
    _prepare_scene_for_render(scene)

    # Lock Blender's UI thread during interactive GUI render (Blender's official crash guard for frame handlers!)
    # and use a separate Render Result WINDOW while in fullscreen Motion Studio so Blender never clobbers the viewport.
    if is_deferred_gui:
        if hasattr(render, "use_lock_interface"):
            try:
                render.use_lock_interface = True
            except Exception:
                pass
        if getattr(ml, "is_studio_mode", False):
            try:
                prefs = getattr(bpy.context, "preferences", None)
                if prefs is not None and hasattr(prefs, "view") and hasattr(prefs.view, "render_display_type"):
                    cur_dt = str(prefs.view.render_display_type)
                    if cur_dt != "WINDOW":
                        orig_display_type = cur_dt
                        prefs.view.render_display_type = "WINDOW"
            except Exception:
                pass
        _PENDING_RENDER_RESTORE = {
            "scene_name": scene.name,
            "orig_start": orig_start,
            "orig_end": orig_end,
            "orig_scale": orig_scale,
            "orig_engine": orig_engine,
            "restore_engine": bool(engine_override and engine_override != "SCENE" and orig_engine),
            "orig_lock_interface": orig_lock_interface,
            "orig_display_type": orig_display_type,
        }

    # Determine whether we are rendering a single frame or an animation
    if mode == "FRAME":
        is_anim = False
    elif mode == "ANIMATION":
        is_anim = True
    else:
        is_anim = (fmt != "PNG_FRAME")

    launched = False
    try:
        # In pure FRAME/ANIMATION or BLENDER mode: preserve user's full native Blender Render & Output settings!
        if mode in ("FRAME", "ANIMATION") or fmt == "BLENDER":
            raw_path = (output_path_override if output_path_override is not None else (render.filepath or ml.export_path))
            out_path = resolve_output_path(raw_path, scene.name)
            ok_dir, err_dir = _ensure_parent_dir(out_path)
            if not ok_dir:
                return False, err_dir
            render.filepath = out_path
            if transparent_override is not None:
                render.film_transparent = bool(transparent_override)
            ok, _m = _invoke_blender_render(
                animation=is_anim,
                write_still=(not is_anim),
                interactive=interactive,
                scene_name=scene.name,
            )
            if not ok:
                return False, _m
            launched = True
            kind_lbl = "Animation" if is_anim else f"Frame {scene.frame_current}"
            verb = "Rendering" if is_deferred_gui else "Rendered"
            return True, f"{verb} {kind_lbl} ({describe_scene_render_summary(scene)}) -> {out_path}"

        # Preset-driven Output Modules (MP4, PRORES_MOV, PNG_SEQ, EXR_SEQ, PNG_FRAME)
        raw_path = output_path_override if output_path_override is not None else (ml.export_path.strip() or "//renders/Comp")
        out_path = resolve_output_path(raw_path, scene.name)
        ok_dir, err_dir = _ensure_parent_dir(out_path)
        if not ok_dir:
            return False, err_dir

        want_alpha = bool(ml.export_transparent) if transparent_override is None else bool(transparent_override)
        apply_output_preset_to_scene(scene, fmt, transparent=want_alpha)

        if fmt == "MP4":
            if not out_path.lower().endswith(".mp4"):
                out_path += ".mp4"
            # H.264 requires even pixel dimensions
            if render.resolution_x % 2 != 0:
                render.resolution_x += 1
            if render.resolution_y % 2 != 0:
                render.resolution_y += 1
            render.filepath = out_path
            ok, _m = _invoke_blender_render(animation=True, write_still=False, interactive=interactive, scene_name=scene.name)
            if not ok:
                return False, _m
            launched = True
            return True, f"{'Rendering' if is_deferred_gui else 'Rendered'} MP4 to {out_path}"

        if fmt == "PRORES_MOV":
            if not out_path.lower().endswith(".mov"):
                out_path += ".mov"
            render.filepath = out_path
            ok, _m = _invoke_blender_render(animation=True, write_still=False, interactive=interactive, scene_name=scene.name)
            if not ok:
                return False, _m
            launched = True
            return True, f"{'Rendering' if is_deferred_gui else 'Rendered'} QuickTime MOV to {out_path}"

        if fmt in ("PNG_SEQ", "EXR_SEQ"):
            base = out_path.rstrip("/\\")
            if not base.endswith("_"):
                base += "_"
            render.filepath = base
            ok, _m = _invoke_blender_render(animation=True, write_still=False, interactive=interactive, scene_name=scene.name)
            if not ok:
                return False, _m
            launched = True
            ext = "exr" if fmt == "EXR_SEQ" else "png"
            return True, f"{'Rendering' if is_deferred_gui else 'Rendered'} {ext.upper()} sequence to {base}####.{ext}"

        if fmt == "PNG_FRAME":
            if not out_path.lower().endswith(".png"):
                out_path += f"_f{scene.frame_current:04d}.png"
            render.filepath = out_path
            ok, _m = _invoke_blender_render(animation=False, write_still=True, interactive=interactive, scene_name=scene.name)
            if not ok:
                return False, _m
            launched = True
            return True, f"{'Rendering' if is_deferred_gui else 'Rendered'} single frame to {out_path}"

        return False, f"Unknown export format: {fmt}"
    except Exception as exc:
        return False, f"Render failed: {exc}"
    finally:
        # Restore immediately for synchronous renders OR if a deferred interactive render failed to launch.
        if not is_deferred_gui or not launched:
            if is_deferred_gui:
                _restore_pending_render_state()
            else:
                scene.frame_start = orig_start
                scene.frame_end = orig_end
                render.resolution_percentage = orig_scale
                if engine_override and engine_override != "SCENE" and orig_engine:
                    try:
                        render.engine = orig_engine
                    except Exception:
                        pass


# ---------------------------------------------------------------------------
# After Effects-Style Render Queue Engine (Ctrl+M)
# ---------------------------------------------------------------------------

_RQ_COPY_ATTRS = (
    "uid",
    "enabled",
    "comp_name",
    "output_format",
    "output_path",
    "transparent",
    "use_work_area",
    "render_scale",
    "render_engine_override",
    "status",
    "status_message",
)

_RQ_FORMAT_CYCLE = ("BLENDER", "MP4", "PRORES_MOV", "PNG_SEQ", "EXR_SEQ", "PNG_FRAME")


def sync_render_queue_across_scenes(source_scene) -> None:
    """Keep the Render Queue list synchronized across all Composition scenes in the project."""
    if source_scene is None or not hasattr(source_scene, "motion_layers"):
        return
    src_ml = source_scene.motion_layers
    src_rq = getattr(src_ml, "render_queue", None)
    if src_rq is None:
        return
    snapshot = [
        {attr: getattr(item, attr) for attr in _RQ_COPY_ATTRS if hasattr(item, attr)}
        for item in src_rq
    ]
    act_idx = int(getattr(src_ml, "active_render_queue_index", 0))
    scenes = getattr(bpy.data, "scenes", None)
    if scenes is None:
        return
    for sc in scenes:
        if sc == source_scene or not hasattr(sc, "motion_layers"):
            continue
        dst_ml = sc.motion_layers
        dst_rq = getattr(dst_ml, "render_queue", None)
        if dst_rq is None:
            continue
        dst_rq.clear()
        for entry in snapshot:
            ni = dst_rq.add()
            for attr, val in entry.items():
                if hasattr(ni, attr):
                    try:
                        setattr(ni, attr, val)
                    except Exception:
                        pass
        if hasattr(dst_ml, "active_render_queue_index"):
            dst_ml.active_render_queue_index = min(act_idx, max(0, len(dst_rq) - 1))


def add_comp_to_render_queue(scene, open_queue: bool = True):
    """Queue the current Composition into the Render Queue (Ctrl+M) and focus the Render Queue panel."""
    if scene is None or not hasattr(scene, "motion_layers"):
        return None, "No active Composition to queue."
    import uuid
    from . import panel_layout

    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)
    if rq is None:
        return None, "Render Queue not available."

    item = rq.add()
    item.uid = uuid.uuid4().hex[:8]
    item.enabled = True
    item.comp_name = scene.name
    item.output_format = getattr(ml, "export_format", "BLENDER")
    base_dir = get_default_render_dir()
    item.output_path = os.path.join(base_dir, _safe_filename(scene.name))
    item.transparent = bool(getattr(scene.render, "film_transparent", False) or getattr(ml, "export_transparent", False))
    item.use_work_area = bool(getattr(scene, "use_preview_range", False))
    if hasattr(item, "render_scale"):
        item.render_scale = int(getattr(scene.render, "resolution_percentage", 100))
    if hasattr(item, "render_engine_override"):
        item.render_engine_override = "SCENE"
    item.status = "QUEUED"
    item.status_message = ""

    ml.active_render_queue_index = len(rq) - 1
    if open_queue:
        ml.show_timeline_overlay = True
        ml.timeline_view_mode = "RENDER_QUEUE"
        lay = panel_layout.open_or_focus_panel(panel_layout.load_layout(scene), "RENDER_QUEUE")
        panel_layout.save_layout(scene, lay)

    sync_render_queue_across_scenes(scene)
    return item, f"Added '{scene.name}' to Render Queue (Ctrl+M)"


def remove_render_queue_item(scene, index: int) -> bool:
    if scene is None or not hasattr(scene, "motion_layers"):
        return False
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)
    if rq is None or not (0 <= index < len(rq)):
        return False
    rq.remove(index)
    ml.active_render_queue_index = min(ml.active_render_queue_index, max(0, len(rq) - 1))
    sync_render_queue_across_scenes(scene)
    return True


def clear_done_render_queue(scene) -> int:
    if scene is None or not hasattr(scene, "motion_layers"):
        return 0
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)
    if rq is None:
        return 0
    removed = 0
    for i in range(len(rq) - 1, -1, -1):
        if rq[i].status == "DONE":
            rq.remove(i)
            removed += 1
    ml.active_render_queue_index = min(ml.active_render_queue_index, max(0, len(rq) - 1))
    sync_render_queue_across_scenes(scene)
    return removed


def cycle_render_queue_format(scene, index: int) -> str:
    if scene is None or not hasattr(scene, "motion_layers"):
        return ""
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)
    if rq is None or not (0 <= index < len(rq)):
        return ""
    item = rq[index]
    cur = item.output_format
    nxt = _RQ_FORMAT_CYCLE[(_RQ_FORMAT_CYCLE.index(cur) + 1) % len(_RQ_FORMAT_CYCLE)] if cur in _RQ_FORMAT_CYCLE else "BLENDER"
    item.output_format = nxt
    if item.status in ("DONE", "ERROR"):
        item.status = "QUEUED"
    sync_render_queue_across_scenes(scene)
    return nxt


def _find_comp_scene(active_scene, comp_name: str):
    scenes = getattr(bpy.data, "scenes", None)
    if scenes is not None:
        sc = scenes.get(comp_name)
        if sc is not None:
            return sc
    if active_scene is not None and active_scene.name == comp_name:
        return active_scene
    return None


def render_queue_item(
    context,
    active_scene,
    item,
    interactive: bool = False,
    _from_async_queue: bool = False,
) -> tuple[bool, str]:
    """Render a single MotionRenderQueueItem targeting its Composition scene."""
    target_scene = _find_comp_scene(active_scene, item.comp_name)
    if target_scene is None:
        item.status = "ERROR"
        item.status_message = f"Composition '{item.comp_name}' not found"
        return False, item.status_message

    is_deferred_gui = bool(
        interactive
        and not getattr(bpy.app, "background", False)
        and hasattr(bpy.app, "timers")
        and hasattr(bpy.app.timers, "register")
    )
    win = getattr(context, "window", None) if context is not None else None
    orig_win_scene = getattr(win, "scene", None) if win is not None else None

    item.status = "RENDERING"
    item.status_message = "Rendering..."
    try:
        # In synchronous mode (or if render.render doesn't accept scene=), switch win.scene temporarily;
        # in interactive GUI mode, bpy.ops.render.render("INVOKE_DEFAULT", scene=target_scene.name) renders
        # target_scene cleanly without thrashing win.scene!
        if not is_deferred_gui and win is not None and target_scene != orig_win_scene:
            win.scene = target_scene
        ok, msg = render_composition(
            target_scene,
            mode="AUTO",
            interactive=interactive,
            output_format=item.output_format,
            output_path_override=item.output_path,
            transparent_override=bool(item.transparent),
            use_work_area_override=bool(item.use_work_area),
            resolution_scale_override=int(getattr(item, "render_scale", 100)),
            engine_override=str(getattr(item, "render_engine_override", "SCENE")),
        )
        if not ok:
            item.status = "ERROR"
            item.status_message = msg
        elif is_deferred_gui and _from_async_queue:
            item.status = "RENDERING"
            item.status_message = msg
        else:
            item.status = "DONE"
            item.status_message = msg
        return ok, msg
    except Exception as exc:
        item.status = "ERROR"
        item.status_message = f"Render failed: {exc}"
        return False, item.status_message
    finally:
        if not is_deferred_gui and win is not None and orig_win_scene is not None and win.scene != orig_win_scene:
            win.scene = orig_win_scene


def render_all_queued(context, scene) -> tuple[int, int, str]:
    """Render all enabled queued items in the Render Queue (async timer-chained in GUI, synchronous in headless)."""
    global _ASYNC_QUEUE_STATE
    if scene is None or not hasattr(scene, "motion_layers"):
        return 0, 0, "No active Composition."
    if layer_manager.is_render_active():
        return 0, 0, "A render is already in progress."

    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)
    if rq is None or len(rq) == 0:
        return 0, 0, "Render Queue is empty — press Ctrl+M to add a Composition."

    pending = [it for it in rq if it.enabled and it.status != "DONE"]
    if not pending:
        return 0, 0, "No enabled queued items to render."

    is_gui_async = bool(
        not getattr(bpy.app, "background", False)
        and hasattr(bpy.app, "timers")
        and hasattr(bpy.app.timers, "register")
    )

    if is_gui_async:
        first = pending[0]
        remaining_uids = [it.uid for it in pending[1:]]
        _ASYNC_QUEUE_STATE = {
            "owner_scene": scene.name,
            "current_uid": first.uid,
            "current_msg": "",
            "remaining_uids": remaining_uids,
            "completed_count": 0,
        }
        ok, msg = render_queue_item(context, scene, first, interactive=True, _from_async_queue=True)
        if ok:
            _ASYNC_QUEUE_STATE["current_msg"] = msg
            sync_render_queue_across_scenes(scene)
            return 1, 0, f"Render Queue started ({len(pending)} item(s)) — {msg}"
        _ASYNC_QUEUE_STATE = None
        sync_render_queue_across_scenes(scene)
        return 0, 1, f"Render Queue failed: {msg}"

    # Synchronous execution (headless background Blender / automated tests)
    ok_count = 0
    err_count = 0
    last_msg = ""
    for item in pending:
        ok, msg = render_queue_item(context, scene, item, interactive=False)
        last_msg = msg
        if ok:
            ok_count += 1
        else:
            err_count += 1

    sync_render_queue_across_scenes(scene)
    if err_count == 0:
        return ok_count, 0, f"Render Queue: {ok_count} composition(s) — {last_msg}"
    return ok_count, err_count, f"Render Queue: {ok_count} done, {err_count} failed ({last_msg})"
