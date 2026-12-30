# SPDX-License-Identifier: GPL-3.0-or-later
"""Bulletproof 'Blender | Motion Studio' Workspace Switcher, Full-Window After Effects Layout Builder,
and Window-Coordinate Modal Event Router."""

import time
import traceback
import bpy
from bpy.types import Menu, Operator

from . import ae_studio_ui, animation, compat, gpu_timeline, gpu_viewer, layer_manager


STUDIO_WORKSPACE_NAME = "Motion Studio"

_DRAW_HANDLE = None
_MODAL_RUNNING = False
_DRAW_ERR_LOGGED = False
_ENTERED_FULL_AREA = False
_SAVED_VIEW_STATE: dict = {}
_UI_STATE = ae_studio_ui.StudioUIState()
_TIMELINE_DRAG_STATE: dict = {}
_VIEWER_DRAG_STATE: dict = {}


# ---------------------------------------------------------------------------
# Helpers: Find Primary 3D Viewport & WINDOW Region Safely
# ---------------------------------------------------------------------------

def _get_active_window(context=None):
    """Return the active Motion Studio window (preferring a window that contains a VIEW_3D area over Render/Popup windows)."""
    candidates = []
    if context is not None and getattr(context, "window", None) is not None:
        candidates.append(context.window)
    if getattr(bpy.context, "window", None) is not None and bpy.context.window not in candidates:
        candidates.append(bpy.context.window)
    wm = getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for w in getattr(wm, "windows", ()):
            if w not in candidates:
                candidates.append(w)
    # Prefer a window whose screen actually hosts a VIEW_3D (never mistake a Render Result IMAGE_EDITOR popup for Studio!)
    for w in candidates:
        scr = getattr(w, "screen", None)
        if scr is not None and any(getattr(a, "type", "") == "VIEW_3D" for a in getattr(scr, "areas", ())):
            return w
    return candidates[0] if candidates else None


def _find_main_view3d(screen):
    """Return (largest_view3d_area, window_region, space_view3d, region_3d)."""
    if screen is None:
        return None, None, None, None
    best_area = None
    best_px = -1
    for area in screen.areas:
        if area.type == "VIEW_3D":
            px = area.width * area.height
            if px > best_px:
                best_px = px
                best_area = area
    if best_area is None:
        return None, None, None, None

    win_region = None
    for reg in best_area.regions:
        if reg.type == "WINDOW":
            win_region = reg
            break
    space = best_area.spaces.active if hasattr(best_area, "spaces") else None
    rv3d = getattr(space, "region_3d", None) if space is not None else None
    return best_area, win_region, space, rv3d


def _tag_redraw_all(window=None):
    win = window or _get_active_window()
    if win is None or win.screen is None:
        return
    for area in win.screen.areas:
        area.tag_redraw()


# ---------------------------------------------------------------------------
# GPU Draw Handler (Draws Viewer HUD -> AE Chrome -> Timeline -> Floating Menus)
# ---------------------------------------------------------------------------

def _draw_callback():
    global _DRAW_ERR_LOGGED
    # Never run custom GPU draw handlers or inspect scene/depsgraph during active render, RAM capture, or undo/load!
    from . import ram_cache
    if layer_manager.is_render_active() or layer_manager.is_undo_active() or _DEFERRED_UNDO_IN_FLIGHT or ram_cache.is_capturing_frame():
        return
    context = bpy.context
    if context is None or context.scene is None or not hasattr(context.scene, "motion_layers"):
        return
    ml = context.scene.motion_layers
    if not ml.is_studio_mode:
        return
    scr = getattr(context, "screen", None)
    if scr is not None and getattr(scr, "is_animation_playing", False) and not ram_cache.is_ram_playing() and not ram_cache.is_caching():
        ram_cache.record_frame_tick(context.scene.frame_current, ram_cache.get_target_fps(context.scene), source="LIVE")

    region = context.region
    rv3d = context.region_data
    if region is None or region.type != "WINDOW":
        return

    s = ae_studio_ui.get_ui_scale()
    rects = ae_studio_ui.StudioRects(region.width / s, region.height / s, context.scene)
    any_err = False

    # Each draw stage is isolated so a transient error in one panel can never crash the Studio!
    ae_studio_ui.begin_ui_batch()
    try:
        for stage_name, fn in (
            ("viewer_hud", lambda: gpu_viewer.draw_viewer_hud(context, region, rv3d, rects, _UI_STATE)),
            ("studio_chrome", lambda: ae_studio_ui.draw_studio_chrome(context, region, _UI_STATE, timeline_drag_state=_TIMELINE_DRAG_STATE)),
            ("dock_drag", lambda: ae_studio_ui.draw_dock_drag_overlay(rects, _UI_STATE)),
            ("floating_menu", lambda: ae_studio_ui.draw_floating_menu(_UI_STATE)),
        ):
            try:
                fn()
                ae_studio_ui.flush_ui_batch()
            except Exception:
                any_err = True
                if not _DRAW_ERR_LOGGED:
                    _DRAW_ERR_LOGGED = True
                    print(f"[MotionLayers] Draw callback error ({stage_name}):")
                    traceback.print_exc()
    finally:
        ae_studio_ui.end_ui_batch()

    if not any_err:
        _DRAW_ERR_LOGGED = False


def enable_draw_handler():
    global _DRAW_HANDLE
    if _DRAW_HANDLE is None:
        _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw_callback, (), "WINDOW", "POST_PIXEL")


def disable_draw_handler():
    global _DRAW_HANDLE
    if _DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, "WINDOW")
        except Exception:
            pass
        _DRAW_HANDLE = None


# ---------------------------------------------------------------------------
# Crash-Safe Deferred Undo / Redo & Transient State Reset
# ---------------------------------------------------------------------------

_DEFERRED_UNDO_IN_FLIGHT = False


def clear_transient_ui_state() -> None:
    """Clear all transient UI dicts, widget lists, drags, and floating menus (which may capture RNA pointers)."""
    _TIMELINE_DRAG_STATE.clear()
    _VIEWER_DRAG_STATE.clear()
    _UI_STATE.drag.clear()
    _UI_STATE.widgets.clear()
    _UI_STATE.floating_menu = None
    _UI_STATE.num_edit = None
    _UI_STATE.text_edit = None
    _UI_STATE.search_focused = False
    try:
        gpu_timeline.clear_timeline_selection()
    except Exception:
        pass
    try:
        gpu_viewer.clear_pen_draw_state()
    except Exception:
        pass


def on_before_undo_or_load() -> None:
    """Immediately disable GPU draw handlers & drop transient UI pointers before Blender reloads bMain."""
    global _MODAL_RUNNING
    try:
        from . import ram_cache
        ram_cache.clear_all_caches()
    except Exception:
        pass
    clear_transient_ui_state()
    disable_draw_handler()
    _MODAL_RUNNING = False


def _resume_studio_after_undo_deferred(status_msg: str = ""):
    """Safely re-attach Motion Studio draw handler & modal controller after Undo/Redo finishes."""
    global _DEFERRED_UNDO_IN_FLIGHT, _ENTERED_FULL_AREA
    _DEFERRED_UNDO_IN_FLIGHT = False
    win = _get_active_window()
    if win is None or win.scene is None or not hasattr(win.scene, "motion_layers"):
        return None
    scene = win.scene
    ml = scene.motion_layers
    if not ml.is_studio_mode:
        # User undid past entering Motion Studio -> cleanly stay in regular Blender mode!
        _ENTERED_FULL_AREA = False
        disable_draw_handler()
        _tag_redraw_all(win)
        return None

    # Sync fullscreen flag with the restored screen state so we never falsely exit Studio
    if win.screen is not None and not getattr(win.screen, "show_fullscreen", False):
        _ENTERED_FULL_AREA = False

    try:
        from . import effects_engine
        layer_manager.sync_all_visibility(scene, sync_compositor=False)
        effects_engine.sync_adjustment_compositor(scene)
    except Exception:
        pass

    v3d_area, win_region = _configure_studio_viewport(win)
    enable_draw_handler()
    if not _MODAL_RUNNING and not getattr(bpy.app, "background", False) and v3d_area is not None and win_region is not None:
        try:
            with bpy.context.temp_override(window=win, screen=win.screen, area=v3d_area, region=win_region):
                bpy.ops.motion_layers.studio_modal("INVOKE_DEFAULT")
        except Exception:
            traceback.print_exc()
    if status_msg:
        _UI_STATE.set_status(status_msg)
    _tag_redraw_all(win)
    return None


def on_after_undo() -> None:
    """Called from Blender's undo_post/redo_post handler (covers Blender's own Top Bar Edit > Undo)."""
    if _DEFERRED_UNDO_IN_FLIGHT:
        return
    if hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register") and not getattr(bpy.app, "background", False):
        try:
            bpy.app.timers.register(lambda: _resume_studio_after_undo_deferred("Undo / Redo"), first_interval=0.04)
            return
        except Exception:
            pass
    _resume_studio_after_undo_deferred("Undo / Redo")


def request_safe_undo(redo: bool = False) -> None:
    """Run Blender's ed.undo / ed.redo safely AFTER ML_OT_studio_modal & draw handlers exit the C stack.

    Calling bpy.ops.ed.undo() directly from inside a running VIEW_3D modal operator reloads bMain and frees
    the active ScrArea/ARegion/wmModalHandler pointers, causing a C++ segfault. Deferring undo onto a
    top-level timer after the modal exits eliminates this crash completely.
    """
    global _DEFERRED_UNDO_IN_FLIGHT, _MODAL_RUNNING
    if _DEFERRED_UNDO_IN_FLIGHT or layer_manager.is_render_active():
        return
    _DEFERRED_UNDO_IN_FLIGHT = True
    _MODAL_RUNNING = False
    clear_transient_ui_state()
    disable_draw_handler()

    def _run_undo_deferred():
        try:
            win = _get_active_window()
            if win is not None and win.screen is not None and getattr(win.screen, "is_animation_playing", False):
                toggle_playback()
            layer_manager.clear_all_runtime_caches()
            layer_manager.set_undo_active(True)
            override_kw = {}
            if win is not None:
                override_kw["window"] = win
                if getattr(win, "screen", None) is not None:
                    override_kw["screen"] = win.screen
                    v3d_area, win_region, _sp, _rv = _find_main_view3d(win.screen)
                    if v3d_area is not None:
                        override_kw["area"] = v3d_area
                        if win_region is not None:
                            override_kw["region"] = win_region
            ed = getattr(getattr(bpy, "ops", None), "ed", None)
            op_fn = getattr(ed, "redo" if redo else "undo", None) if ed is not None else None
            if callable(op_fn):
                if override_kw and hasattr(bpy.context, "temp_override"):
                    with bpy.context.temp_override(**override_kw):
                        op_fn()
                else:
                    op_fn()
        except Exception as exc:
            print(f"[MotionLayers] {'Redo' if redo else 'Undo'} skipped: {exc}")
        finally:
            layer_manager.clear_all_runtime_caches()
            layer_manager.set_undo_active(False)

        label = "Redo (Ctrl+Shift+Z)" if redo else "Undo (Ctrl+Z)"
        if hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register") and not getattr(bpy.app, "background", False):
            bpy.app.timers.register(lambda: _resume_studio_after_undo_deferred(label), first_interval=0.02)
        else:
            _resume_studio_after_undo_deferred(label)
        return None

    if hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register") and not getattr(bpy.app, "background", False):
        bpy.app.timers.register(_run_undo_deferred, first_interval=0.02)
    else:
        _run_undo_deferred()


# ---------------------------------------------------------------------------
# Interactive Motion Studio Modal Controller (Window-Coordinate Safe!)
# ---------------------------------------------------------------------------

def toggle_playback(context=None) -> bool:
    """Start or stop Blender animation playback reliably from Motion Studio (Play button or Spacebar)."""
    layer_manager.register_handlers()
    win = _get_active_window(context)
    v3d_area, win_region, _space, _rv3d = _find_main_view3d(win.screen) if (win and win.screen) else (None, None, None, None)
    try:
        if win is not None and win.screen is not None and v3d_area is not None and hasattr(bpy.context, "temp_override"):
            kw = {"window": win, "screen": win.screen, "area": v3d_area}
            if win_region is not None:
                kw["region"] = win_region
            with bpy.context.temp_override(**kw):
                bpy.ops.screen.animation_play()
        else:
            bpy.ops.screen.animation_play()
    except Exception:
        try:
            bpy.ops.screen.animation_play()
        except Exception:
            return False
    _tag_redraw_all(win)
    return bool(win and win.screen and getattr(win.screen, "is_animation_playing", False))


def smart_toggle_playback(context=None) -> bool:
    """Spacebar / Play button: uses locked-FPS GPU RAM Playback if Work Area is cached, else live Blender playback."""
    from . import ram_cache
    win = _get_active_window(context)
    scene = (context.scene if (context and getattr(context, "scene", None)) else (win.scene if win else getattr(bpy.context, "scene", None)))

    if ram_cache.is_caching():
        ram_cache.stop_caching()
        _UI_STATE.set_status("RAM Preview caching stopped")
        _tag_redraw_all(win)
        return False

    if ram_cache.is_ram_playing():
        f = ram_cache.stop_ram_playback(sync_scene_frame=True)
        _UI_STATE.set_status(f"Paused at F{f}")
        _tag_redraw_all(win)
        return False

    if win is not None and win.screen is not None and getattr(win.screen, "is_animation_playing", False):
        return toggle_playback(context)

    if scene is not None and ram_cache.validate_cache(scene) and ram_cache.is_work_area_cached(scene):
        ram_cache.start_ram_playback(scene, start_frame=int(scene.frame_current))
        _UI_STATE.set_status(f"RAM Playback ({ram_cache.get_target_fps(scene):.0f} fps locked)")
        _tag_redraw_all(win)
        return True

    if scene is not None:
        ram_cache.reset_fps_meter(target_fps=ram_cache.get_target_fps(scene), source="LIVE")
    return toggle_playback(context)


_LAST_STUDIO_CURSOR: str | None = None


def _sync_studio_cursor(win, ml, rects, rx: float, ry: float, in_viewport: bool, force: bool = False) -> None:
    """Sync Blender's window cursor to the active Motion Studio tool (always DEFAULT over UI panels)."""
    global _LAST_STUDIO_CURSOR
    if win is None or not hasattr(win, "cursor_modal_set"):
        return
    want = "DEFAULT"
    if in_viewport and rects is not None and _UI_STATE.floating_menu is None:
        vx, vy, vw, vh = rects.viewer
        in_viewer = (vx <= rx <= vx + vw) and (vy <= ry <= vy + vh)
        if in_viewer:
            tool = str(getattr(ml, "active_tool", "SELECT"))
            if tool == "HAND":
                want = "HAND"
            elif tool in ("SHAPE", "MASK", "BRUSH", "ERASER"):
                want = "CROSSHAIR"
            elif tool == "TEXT":
                want = "TEXT"
            else:
                want = "DEFAULT"
    if force or want != _LAST_STUDIO_CURSOR:
        try:
            if want == "DEFAULT":
                if hasattr(win, "cursor_modal_restore"):
                    win.cursor_modal_restore()
                if hasattr(win, "cursor_set"):
                    win.cursor_set("DEFAULT")
                win.cursor_modal_set("DEFAULT")
            else:
                win.cursor_modal_set(want)
            _LAST_STUDIO_CURSOR = want
        except Exception:
            try:
                win.cursor_modal_set("DEFAULT")
                _LAST_STUDIO_CURSOR = "DEFAULT"
            except Exception:
                pass


def _restore_studio_cursor(context=None) -> None:
    """Restore Blender's default window cursor when exiting Motion Studio modal."""
    global _LAST_STUDIO_CURSOR
    win = _get_active_window(context)
    if win is not None:
        try:
            if hasattr(win, "cursor_modal_restore"):
                win.cursor_modal_restore()
            if hasattr(win, "cursor_set"):
                win.cursor_set("DEFAULT")
        except Exception:
            pass
    _LAST_STUDIO_CURSOR = None


class ML_OT_studio_modal(Operator):
    """Interactive background controller for the full After Effects Motion Studio interface"""
    bl_idname = "motion_layers.studio_modal"
    bl_label = "Motion Studio Interactive Controller"

    def modal(self, context, event):
        global _MODAL_RUNNING, _ENTERED_FULL_AREA
        # CRITICAL: Exit modal immediately if Undo/Redo/File-Load is reloading bMain!
        if layer_manager.is_undo_active() or _DEFERRED_UNDO_IN_FLIGHT:
            self._cleanup(context)
            return {"FINISHED"}

        # CRITICAL: While a Blender render job is running, NEVER touch UI/screen/scene or call exit_motion_studio!
        if layer_manager.is_render_active():
            return {"PASS_THROUGH"}

        scene = context.scene
        if scene is None or not hasattr(scene, "motion_layers"):
            self._cleanup(context)
            return {"FINISHED"}

        ml = scene.motion_layers

        # Auto-exit cleanly if user toggled back to Blender mode
        if not ml.is_studio_mode:
            self._cleanup(context)
            return {"FINISHED"}

        # If the focused window is a secondary popup (e.g. Blender's Render Result window, Preferences, File Browser)
        # that has NO VIEW_3D area, pass all events straight through without touching or exiting Motion Studio!
        ev_win = getattr(context, "window", None)
        if ev_win is not None and getattr(ev_win, "screen", None) is not None:
            if not any(getattr(a, "type", "") == "VIEW_3D" for a in getattr(ev_win.screen, "areas", ())):
                return {"PASS_THROUGH"}

        win = _get_active_window(context)
        if win is None or win.screen is None:
            return {"PASS_THROUGH"}

        v3d_area, win_region, _space, rv3d = _find_main_view3d(win.screen)
        if v3d_area is None or win_region is None:
            return {"PASS_THROUGH"}

        # If user clicked Blender's own 'Back to Previous' button to un-maximize the studio VIEW_3D, exit Studio cleanly
        if _ENTERED_FULL_AREA:
            if not getattr(win.screen, "show_fullscreen", True):
                _ENTERED_FULL_AREA = False
                exit_motion_studio(context)
                return {"FINISHED"}

        # CRITICAL: Always pass Blender TIMER* / animation playback events straight through immediately!
        # Never allow docks, drags, or floating menus to swallow TIMER0 (which drives screen.animation_play).
        etype = getattr(event, "type", "")
        if etype.startswith("TIMER") or etype in ("NONE", "INBETWEEN_MOUSEMOVE", "WINDOW_DEACTIVATE"):
            if etype.startswith("TIMER") and getattr(win.screen, "is_animation_playing", False):
                v3d_area.tag_redraw()
            return {"PASS_THROUGH"}

        # CRITICAL: Intercept Ctrl+Z / Cmd+Z (Undo) & Ctrl+Shift+Z (Redo) BEFORE anything passes through to
        # Blender's ed.undo! Exit this modal & draw handler cleanly first, then run undo on a top-level timer!
        is_ctrl_or_cmd = bool(getattr(event, "ctrl", False) or getattr(event, "oskey", False))
        if (
            etype == "Z"
            and getattr(event, "value", "") == "PRESS"
            and is_ctrl_or_cmd
            and not getattr(event, "alt", False)
            and not _UI_STATE.search_focused
            and not _UI_STATE.num_edit
            and not _UI_STATE.text_edit
        ):
            want_redo = bool(getattr(event, "shift", False))
            self._cleanup(context)
            request_safe_undo(redo=want_redo)
            return {"FINISHED"}

        # Compute EXACT logical region-local coordinates from window-space mouse coords!
        s = ae_studio_ui.get_ui_scale()
        lw = win_region.width / s
        lh = win_region.height / s
        rx = float(event.mouse_x - win_region.x) / s
        ry = float(event.mouse_y - win_region.y) / s

        in_viewport = (0.0 <= rx <= lw) and (0.0 <= ry <= lh)
        has_active_interaction = bool(
            _UI_STATE.drag
            or _UI_STATE.num_edit
            or _UI_STATE.text_edit
            or _UI_STATE.search_focused
            or _TIMELINE_DRAG_STATE
            or _VIEWER_DRAG_STATE
            or _UI_STATE.floating_menu
        )

        # Let clicks on Blender's Top Bar (File, Edit, Blender | Motion Studio tabs!) pass right through!
        if not in_viewport and not has_active_interaction:
            if event.type == "MOUSEMOVE":
                _sync_studio_cursor(win, ml, None, rx, ry, False)
                _UI_STATE.hover_x = -1
                _UI_STATE.hover_y = -1
                v3d_area.tag_redraw()
            return {"PASS_THROUGH"}

        rects = ae_studio_ui.StudioRects(lw, lh, scene)

        if event.type == "MOUSEMOVE":
            _UI_STATE.hover_x = rx
            _UI_STATE.hover_y = ry
            _sync_studio_cursor(win, ml, rects, rx, ry, in_viewport)

        was_tl_drag = bool(_TIMELINE_DRAG_STATE)
        was_vw_drag = bool(_VIEWER_DRAG_STATE)
        was_ui_drag = bool(_UI_STATE.drag)
        was_num = _UI_STATE.num_edit is not None
        was_txt = _UI_STATE.text_edit is not None
        was_menu = _UI_STATE.floating_menu is not None

        def _finish_handled(msg_for_undo: str = ""):
            if _DEFERRED_UNDO_IN_FLIGHT or layer_manager.is_undo_active():
                self._cleanup(context)
                return {"FINISHED"}
            drag_ended = (
                (was_tl_drag and not _TIMELINE_DRAG_STATE)
                or (was_vw_drag and not _VIEWER_DRAG_STATE)
                or (was_ui_drag and not _UI_STATE.drag)
            )
            edit_ended = (was_num and _UI_STATE.num_edit is None) or (was_txt and _UI_STATE.text_edit is None)
            menu_executed = (was_menu and _UI_STATE.floating_menu is None and etype == "LEFTMOUSE")
            if msg_for_undo:
                layer_manager.push_undo_step(msg_for_undo)
            elif drag_ended or edit_ended or menu_executed:
                layer_manager.push_undo_step("Motion Studio Edit")
            _sync_studio_cursor(win, ml, rects, rx, ry, in_viewport, force=True)
            v3d_area.tag_redraw()
            return {"RUNNING_MODAL"}

        try:
            # 1. Active timeline drag
            if _TIMELINE_DRAG_STATE:
                if gpu_timeline.handle_timeline_event(context, event, rx, ry, win_region, _TIMELINE_DRAG_STATE, _UI_STATE):
                    return _finish_handled()

            # 2. Active viewer drag
            if _VIEWER_DRAG_STATE:
                if gpu_viewer.handle_viewer_event(context, event, rx, ry, win_region, rv3d, rects, _VIEWER_DRAG_STATE, _UI_STATE):
                    return _finish_handled()

            # 3. Studio Chrome (Floating Menus, Toolbar, Left Dock, Right Dock, Live Text Edit, Numeric Typing, Search, Viewer Bar)
            if ae_studio_ui.handle_studio_event(context, event, rx, ry, rects, _UI_STATE):
                return _finish_handled()

            # 4. Bottom Interactive Layer Timeline
            if gpu_timeline.handle_timeline_event(context, event, rx, ry, win_region, _TIMELINE_DRAG_STATE, _UI_STATE):
                return _finish_handled()

            # 5. Center Composition Viewer (pick any layer, drag/scale/rotate, Type/Shape tool, double-click live text edit)
            if gpu_viewer.handle_viewer_event(context, event, rx, ry, win_region, rv3d, rects, _VIEWER_DRAG_STATE, _UI_STATE):
                return _finish_handled()

            # 6. After Effects Keyboard Shortcuts (when not typing in search, numeric field, or live text!)
            if event.value == "PRESS" and in_viewport and not _UI_STATE.search_focused and not _UI_STATE.num_edit and not _UI_STATE.text_edit:
                if _handle_ae_keyboard(context, scene, event):
                    mutating_key = (
                        etype in ("DEL", "BACK_SPACE", "X", "F9")
                        or (event.alt and etype in ("P", "S", "R", "T", "A", "LEFT_BRACKET", "RIGHT_BRACKET"))
                        or (event.ctrl and etype in ("N", "Y", "D", "C", "T", "LEFT_BRACKET", "RIGHT_BRACKET", "HOME"))
                    )
                    return _finish_handled("Motion Studio Shortcut" if mutating_key else "")
        except Exception as exc:
            import traceback
            traceback.print_exc()
            _UI_STATE.drag.clear()
            _TIMELINE_DRAG_STATE.clear()
            _VIEWER_DRAG_STATE.clear()
            _UI_STATE.set_status(f"Action error: {exc}")
            v3d_area.tag_redraw()
            return {"RUNNING_MODAL"}

        if event.type == "MOUSEMOVE":
            now_t = time.monotonic()
            last_t = getattr(self, "_last_hover_redraw", 0.0)
            pen_active = bool(getattr(gpu_viewer, "_PEN_DRAW_STATE", {}).get("active", False)) or (ml.active_tool in ("BRUSH", "ERASER"))
            hov_w = None
            for w in reversed(_UI_STATE.widgets):
                wr = w["rect"]
                if wr[0] <= rx <= wr[0] + wr[2] and wr[1] <= ry <= wr[1] + wr[3]:
                    hov_w = (w.get("kind"), w.get("action_id"), wr)
                    break
            prev_hov = getattr(self, "_last_hover_sig", None)
            if (
                pen_active
                or _UI_STATE.floating_menu is not None
                or hov_w != prev_hov
                or (hov_w is not None and (now_t - last_t) >= 0.033)
            ):
                self._last_hover_sig = hov_w
                self._last_hover_redraw = now_t
                v3d_area.tag_redraw()

        return {"PASS_THROUGH"}

    def invoke(self, context, event):
        global _MODAL_RUNNING
        if _MODAL_RUNNING:
            return {"CANCELLED"}
        _MODAL_RUNNING = True
        clear_transient_ui_state()
        enable_draw_handler()
        _restore_studio_cursor(context)
        context.window_manager.modal_handler_add(self)
        _tag_redraw_all()
        return {"RUNNING_MODAL"}

    def _cleanup(self, context):
        global _MODAL_RUNNING
        _MODAL_RUNNING = False
        clear_transient_ui_state()
        _restore_studio_cursor(context)
        disable_draw_handler()
        _tag_redraw_all()


def _handle_ae_keyboard(context, scene, event) -> bool:
    """After Effects-native hotkeys inside Motion Studio."""
    ml = scene.motion_layers
    etype = event.type

    if event.ctrl and not event.alt and not event.shift:
        if etype == "N":
            from . import comp_manager
            sc = comp_manager.create_composition(context, switch=True)
            _UI_STATE.set_status(f"New Composition '{sc.name}' (Ctrl+N)")
            return True
        if etype == "K":
            try:
                bpy.ops.motion_layers.comp_settings("INVOKE_DEFAULT")
            except Exception:
                pass
            _UI_STATE.set_status("Composition Settings (Ctrl+K)")
            return True
        if etype == "M":
            from . import exporter
            _item, msg = exporter.add_comp_to_render_queue(scene, open_queue=True)
            _UI_STATE.set_status(msg)
            return True
        if etype == "Y":
            l = layer_manager.create_layer(scene, "SOLID")
            _UI_STATE.set_status(f"New Solid '{l.name}' (Ctrl+Y)")
            return True
        if etype == "D":
            dup = layer_manager.duplicate_layer(scene, ml.active_layer_index)
            if dup:
                _UI_STATE.set_status(f"Duplicated '{dup.name}'")
            return True
        if etype == "T":
            ml.active_tool = "TEXT"
            _UI_STATE.set_status("Type Tool (Ctrl+T) — click in Viewer to edit or create Text")
            return True
        if etype == "B":
            ml.active_tool = "ERASER"
            _UI_STATE.set_status("Eraser Tool (Ctrl+B) — drag over Grease Pencil strokes to erase")
            return True
        if etype == "LEFT_BRACKET":
            # Move active layer DOWN one slot in the stack (exact AE Ctrl+[)
            idx = ml.active_layer_index
            if 0 <= idx < len(ml.layers) - 1:
                layer_manager.move_layer(scene, idx, idx + 1)
                _UI_STATE.set_status("Moved layer down (Ctrl+[)")
            return True
        if etype == "RIGHT_BRACKET":
            # Move active layer UP one slot in the stack (exact AE Ctrl+])
            idx = ml.active_layer_index
            if 0 < idx < len(ml.layers):
                layer_manager.move_layer(scene, idx, idx - 1)
                _UI_STATE.set_status("Moved layer up (Ctrl+])")
            return True
        if etype == "HOME":
            # Center active layer in Comp (exact AE Ctrl+Home)
            lyr = layer_manager.get_active_layer(scene)
            if lyr is not None:
                lyr.position = (0.0, 0.0, float(lyr.position[2]))
                layer_manager.sync_layer_transform_to_object(scene, lyr)
                _UI_STATE.set_status(f"Centered '{lyr.name}' in Comp (Ctrl+Home)")
            return True
        if etype == "F12":
            from . import exporter
            _ok, msg = exporter.render_composition(scene, mode="ANIMATION", interactive=True)
            _UI_STATE.set_status(msg)
            return True

    if event.ctrl and event.shift and not event.alt:
        if etype == "D":
            dup = layer_manager.split_layer_at_frame(scene, ml.active_layer_index)
            if dup:
                _UI_STATE.set_status(f"Split layer at frame {scene.frame_current}")
            return True
        if etype == "C":
            from . import comp_manager
            _pl, _cs, msg = comp_manager.precompose_active_layer(context, open_new_comp=False)
            _UI_STATE.set_status(msg)
            return True
        if etype == "LEFT_BRACKET":
            idx = ml.active_layer_index
            if 0 <= idx < len(ml.layers) - 1:
                layer_manager.move_layer(scene, idx, len(ml.layers) - 1)
                _UI_STATE.set_status("Sent layer to bottom (Ctrl+Shift+[)")
            return True
        if etype == "RIGHT_BRACKET":
            idx = ml.active_layer_index
            if 0 < idx < len(ml.layers):
                layer_manager.move_layer(scene, idx, 0)
                _UI_STATE.set_status("Brought layer to top (Ctrl+Shift+])")
            return True

    if event.ctrl and event.alt and not event.shift:
        if etype == "Y":
            l = layer_manager.create_layer(scene, "ADJUSTMENT")
            _UI_STATE.set_status(f"New Adjustment Layer '{l.name}' (Ctrl+Alt+Y)")
            return True
        if etype == "HOME":
            lyr = layer_manager.get_active_layer(scene)
            if lyr is not None:
                lyr.anchor_point = (0.0, 0.0, 0.0)
                layer_manager.sync_layer_transform_to_object(scene, lyr)
                _UI_STATE.set_status(f"Centered Anchor Point on '{lyr.name}' (Ctrl+Alt+Home)")
            return True

    if event.ctrl and event.alt and event.shift:
        if etype == "T":
            l = layer_manager.create_layer(scene, "TEXT")
            _UI_STATE.set_status(f"New Text '{l.name}'")
            return True
        if etype == "Y":
            l = layer_manager.create_layer(scene, "NULL")
            _UI_STATE.set_status(f"New Null '{l.name}'")
            return True

    # Alt+P/S/R/T/A or Alt+Shift+P/S/R/T/A: instant keyframe insert/toggle at CTI (exact AE!)
    if event.alt and not event.ctrl:
        if etype == "LEFT_BRACKET" and not event.shift:
            bpy.ops.motion_layers.trim_layer(action="TRIM_IN")
            return True
        if etype == "RIGHT_BRACKET" and not event.shift:
            bpy.ops.motion_layers.trim_layer(action="TRIM_OUT")
            return True
        alt_kf_map = {
            "P": ("position", "Position", "show_position"),
            "S": ("scale", "Scale", "show_scale"),
            "R": ("rotation", "Rotation", "show_rotation"),
            "T": ("opacity", "Opacity", "show_opacity"),
            "A": ("anchor_point", "Anchor Point", "show_anchor"),
        }
        if etype in alt_kf_map and 0 <= ml.active_layer_index < len(ml.layers):
            prop_attr, prop_lbl, show_attr = alt_kf_map[etype]
            cur_f = scene.frame_current
            if animation.has_keyframe_at_frame(scene, ml.active_layer_index, prop_attr, cur_f):
                animation.delete_layer_keyframe_at_frame(scene, ml.active_layer_index, prop_attr, cur_f)
                _UI_STATE.set_status(f"Removed {prop_lbl} keyframe at F{cur_f}")
            else:
                animation.insert_layer_keyframe(scene, ml.active_layer_index, prop_attr, cur_f)
                lyr_k = ml.layers[ml.active_layer_index]
                lyr_k.expanded = True
                lyr_k.show_animated_only = False
                setattr(lyr_k, show_attr, True)
                _UI_STATE.set_status(f"Keyframed {prop_lbl} at F{cur_f}")
            return True

    # Shift + P/S/R/T/A/M/E/F adds/toggles a property alongside already visible ones; Shift+Arrows/PageUp/Down step +/-10 frames!
    if event.shift and not event.ctrl and not event.alt:
        if etype in ("P", "S", "R", "T", "A", "M", "E", "F"):
            bpy.ops.motion_layers.reveal_property(prop_key=etype, additive=True)
            return True
        if etype in ("LEFT_ARROW", "PAGE_UP"):
            scene.frame_set(max(scene.frame_start, scene.frame_current - 10))
            return True
        if etype in ("RIGHT_ARROW", "PAGE_DOWN"):
            scene.frame_set(min(scene.frame_end, scene.frame_current + 10))
            return True

    if not (event.ctrl or event.alt or event.shift):
        if etype == "V":
            ml.active_tool = "SELECT"
            _UI_STATE.set_status("Selection Tool (V)")
            return True
        if etype == "H":
            ml.active_tool = "HAND"
            _UI_STATE.set_status("Hand Tool (H) — drag Viewer to pan")
            return True
        if etype == "Z":
            ml.active_tool = "ZOOM"
            _UI_STATE.set_status("Zoom Tool (Z) — drag right/left for Scrubby Zoom · click in, Alt+Click out")
            return True
        if etype == "W":
            ml.active_tool = "ROTATE"
            _UI_STATE.set_status("Rotation Tool (W) — drag active layer to rotate")
            return True
        if etype == "Y":
            ml.active_tool = "ANCHOR"
            _UI_STATE.set_status("Pan Behind Tool (Y) — reposition Anchor Point")
            return True
        if etype == "Q":
            ml.active_tool = "SHAPE"
            _UI_STATE.set_status("Shape Tool (Q) — click in Viewer to create")
            return True
        if etype == "G":
            ml.active_tool = "MASK"
            _UI_STATE.set_status("Pen Tool (G) — click to place path points (Shift+Drag: Ellipse, Ctrl+Drag: Rect)")
            return True
        if etype == "B":
            ml.active_tool = "BRUSH"
            _UI_STATE.set_status("Brush / Paint Tool (B) — drag in Viewer to paint Grease Pencil strokes")
            return True
        if etype in ("P", "S", "R", "T", "A", "M", "E", "F", "U"):
            bpy.ops.motion_layers.reveal_property(prop_key=etype, additive=False)
            return True
        if etype == "I":
            lyr = layer_manager.get_active_layer(scene)
            if lyr is not None:
                scene.frame_set(max(scene.frame_start, min(scene.frame_end, int(lyr.in_frame))))
                _UI_STATE.set_status(f"Jumped to '{lyr.name}' In-Point (F{scene.frame_current})")
            return True
        if etype == "O":
            lyr = layer_manager.get_active_layer(scene)
            if lyr is not None:
                scene.frame_set(max(scene.frame_start, min(scene.frame_end, int(lyr.out_frame))))
                _UI_STATE.set_status(f"Jumped to '{lyr.name}' Out-Point (F{scene.frame_current})")
            return True
        if etype == "ACCENT_GRAVE":
            # AE '~' toggle maximize Timeline panel height
            cur_r = float(getattr(ml, "timeline_height_ratio", 0.33))
            ml.timeline_height_ratio = 0.58 if cur_r < 0.48 else 0.33
            _UI_STATE.set_status("Timeline Expanded (~)" if ml.timeline_height_ratio > 0.48 else "Timeline Restored (~)")
            return True
        if etype == "EQUAL":
            ml.timeline_zoom = min(10.0, float(ml.timeline_zoom) * 1.25)
            return True
        if etype == "MINUS":
            ml.timeline_zoom = max(0.2, float(ml.timeline_zoom) / 1.25)
            return True
        if etype in ("COMMA", "PERIOD", "SLASH"):
            rv3d = getattr(context, "region_data", None)
            reg = getattr(context, "region", None)
            if rv3d is not None and hasattr(rv3d, "view_camera_zoom"):
                if etype == "SLASH":
                    gpu_viewer.request_fit_viewer(steps=6)
                    _UI_STATE.set_status("Viewer Zoom: Fit (/)")
                else:
                    s = ae_studio_ui.get_ui_scale()
                    cx_r = (reg.width / s) * 0.5 if reg is not None else 800.0
                    cy_r = (reg.height / s) * 0.5 if reg is not None else 450.0
                    mul = 1.25 if etype == "PERIOD" else (1.0 / 1.25)
                    pct = gpu_viewer.zoom_camera_at_point(rv3d, reg, cx_r, cy_r, mul)
                    _UI_STATE.set_status(f"Viewer Zoom: {pct}%")
            return True
        if etype == "F9":
            if gpu_timeline.get_selected_keyframes():
                cnt = gpu_timeline.ease_selected_keyframes(scene)
                _UI_STATE.set_status(f"Easy Ease (F9): {cnt} selected keyframe(s)")
            else:
                cnt = animation.apply_easy_ease(scene, ml.active_layer_index)
                _UI_STATE.set_status(f"Easy Ease (F9): {cnt} keyframe(s)")
            return True
        if etype == "F12":
            from . import exporter
            _ok, msg = exporter.render_composition(scene, mode="FRAME", interactive=True)
            _UI_STATE.set_status(msg)
            return True
        if etype == "J":
            animation.jump_to_adjacent_keyframe(scene, -1)
            return True
        if etype == "K":
            animation.jump_to_adjacent_keyframe(scene, 1)
            return True
        if etype == "B":
            bpy.ops.motion_layers.set_work_area(bound="START")
            _UI_STATE.set_status(f"Work Area Start -> F{scene.frame_current}")
            return True
        if etype == "N":
            bpy.ops.motion_layers.set_work_area(bound="END")
            _UI_STATE.set_status(f"Work Area End -> F{scene.frame_current}")
            return True
        if etype == "LEFT_BRACKET":
            if ml.active_tool == "BRUSH":
                ml.gp_brush_size = max(0.01, round(float(ml.gp_brush_size) * 0.85, 3))
                _UI_STATE.set_status(f"Brush Size -> {ml.gp_brush_size:.2f}")
                return True
            if ml.active_tool == "ERASER":
                ml.gp_eraser_size = max(0.02, round(float(ml.gp_eraser_size) * 0.85, 3))
                _UI_STATE.set_status(f"Eraser Size -> {ml.gp_eraser_size:.2f}")
                return True
            bpy.ops.motion_layers.trim_layer(action="MOVE_IN")
            return True
        if etype == "RIGHT_BRACKET":
            if ml.active_tool == "BRUSH":
                ml.gp_brush_size = min(2.0, round(max(float(ml.gp_brush_size) * 1.18, float(ml.gp_brush_size) + 0.01), 3))
                _UI_STATE.set_status(f"Brush Size -> {ml.gp_brush_size:.2f}")
                return True
            if ml.active_tool == "ERASER":
                ml.gp_eraser_size = min(3.0, round(max(float(ml.gp_eraser_size) * 1.18, float(ml.gp_eraser_size) + 0.02), 3))
                _UI_STATE.set_status(f"Eraser Size -> {ml.gp_eraser_size:.2f}")
                return True
            bpy.ops.motion_layers.trim_layer(action="MOVE_OUT")
            return True
        if etype == "SPACE":
            smart_toggle_playback(context)
            return True
        if etype == "NUMPAD_0":
            from . import ram_cache
            _ok, msg = ram_cache.toggle_ram_preview(context)
            _UI_STATE.set_status(msg)
            return True
        if etype == "ESC":
            from . import ram_cache
            if ram_cache.is_caching():
                ram_cache.stop_caching()
                _UI_STATE.set_status("RAM Preview caching cancelled")
                return True
            if ram_cache.is_ram_playing():
                f = ram_cache.stop_ram_playback(sync_scene_frame=True)
                _UI_STATE.set_status(f"RAM Preview stopped at F{f}")
                return True
            if gpu_timeline.get_selected_keyframes() or gpu_timeline.get_selected_layers() or gpu_timeline.get_selected_timeline_item():
                gpu_timeline.clear_timeline_selection()
                _UI_STATE.set_status("Cleared selection")
                return True
        if etype in ("LEFT_ARROW", "PAGE_UP"):
            scene.frame_set(max(scene.frame_start, scene.frame_current - 1))
            return True
        if etype in ("RIGHT_ARROW", "PAGE_DOWN"):
            scene.frame_set(min(scene.frame_end, scene.frame_current + 1))
            return True
        if etype == "UP_ARROW":
            if len(ml.layers) > 0 and ml.active_layer_index > 0:
                ml.active_layer_index -= 1
                gpu_timeline.clear_timeline_selection()
                _UI_STATE.set_status(f"Selected '{ml.layers[ml.active_layer_index].name}'")
            return True
        if etype == "DOWN_ARROW":
            if len(ml.layers) > 0 and ml.active_layer_index < len(ml.layers) - 1:
                ml.active_layer_index += 1
                gpu_timeline.clear_timeline_selection()
                _UI_STATE.set_status(f"Selected '{ml.layers[ml.active_layer_index].name}'")
            return True
        if etype == "HOME":
            scene.frame_set(scene.frame_start)
            return True
        if etype == "END":
            scene.frame_set(scene.frame_end)
            return True
        if etype in ("DEL", "BACK_SPACE", "X"):
            # Universal Delete: 1) Selected Keyframe(s), 2) Selected Mask, 3) Selected Effect, 4) Multi-Selected or Active Layer, 5) Selected Project Folder
            if gpu_timeline.get_selected_keyframes():
                n_del = gpu_timeline.delete_selected_keyframes(scene)
                if n_del > 0:
                    _UI_STATE.set_status(f"Deleted {n_del} keyframe(s)")
                    return True
            sel_item = gpu_timeline.get_selected_timeline_item()
            if sel_item.get("kind") == "MASK":
                li = sel_item.get("layer_index", -1)
                mi = sel_item.get("mask_index", -1)
                if 0 <= li < len(ml.layers) and 0 <= mi < len(ml.layers[li].masks):
                    from . import masks_engine
                    mname = ml.layers[li].masks[mi].name
                    if masks_engine.remove_mask(scene, ml.layers[li], mi):
                        gpu_timeline.clear_timeline_selection()
                        _UI_STATE.set_status(f"Deleted mask '{mname}'")
                        return True
            elif sel_item.get("kind") == "EFFECT":
                li = sel_item.get("layer_index", -1)
                ei = sel_item.get("effect_index", -1)
                if 0 <= li < len(ml.layers) and 0 <= ei < len(ml.layers[li].effects):
                    from . import effects_engine
                    lyr_e = ml.layers[li]
                    ename = lyr_e.effects[ei].name
                    lyr_e.effects.remove(ei)
                    effects_engine.rebuild_layer_material(scene, lyr_e)
                    effects_engine.sync_adjustment_compositor(scene)
                    gpu_timeline.clear_timeline_selection()
                    _UI_STATE.set_status(f"Deleted effect '{ename}'")
                    return True
            sel_layers = sorted(gpu_timeline.get_selected_layers(), reverse=True)
            if len(sel_layers) > 1:
                cnt = 0
                for li in sel_layers:
                    if 0 <= li < len(ml.layers) and layer_manager.delete_layer(scene, li):
                        cnt += 1
                gpu_timeline.clear_timeline_selection()
                if cnt > 0:
                    _UI_STATE.set_status(f"Deleted {cnt} layers")
                    return True
            if 0 <= ml.active_layer_index < len(ml.layers):
                lname = ml.layers[ml.active_layer_index].name
                if layer_manager.delete_layer(scene, ml.active_layer_index):
                    gpu_timeline.clear_timeline_selection()
                    _UI_STATE.set_status(f"Deleted layer '{lname}'")
                    return True
            if _UI_STATE.selected_project_folder:
                from . import project_folders
                ok_f, msg_f = project_folders.delete_folder(scene, _UI_STATE.selected_project_folder)
                if ok_f:
                    _UI_STATE.selected_project_folder = ""
                    _UI_STATE.set_status(msg_f)
                    return True

    return False


# ---------------------------------------------------------------------------
# Crash-Proof After Effects Full-Window Toggle (Uses Native screen_full_area!)
# ---------------------------------------------------------------------------

def sync_viewer_camera_mode(context=None):
    """Toggle cleanly between locked Camera Comp view and temporary 3D Orbit preview."""
    win = _get_active_window(context)
    if win is None or win.screen is None:
        return
    scene = win.scene
    ml = scene.motion_layers
    _v3d_area, _win_region, space, rv3d = _find_main_view3d(win.screen)
    if space is None or rv3d is None:
        return
    if ml.viewer_orbit_mode:
        rv3d.view_perspective = "PERSP"
        if hasattr(space, "overlay"):
            space.overlay.show_overlays = True
    else:
        cam = layer_manager.get_comp_camera(scene)
        space.camera = cam
        rv3d.view_perspective = "CAMERA"
        if hasattr(rv3d, "view_camera_offset"):
            rv3d.view_camera_offset = (0.0, 0.0)
        if hasattr(space, "overlay"):
            space.overlay.show_overlays = False
    _tag_redraw_all(win)


def _snapshot_view3d_state(space, rv3d) -> None:
    if space is None or _SAVED_VIEW_STATE:
        return
    _SAVED_VIEW_STATE["shading_type"] = getattr(getattr(space, "shading", None), "type", "SOLID")
    _SAVED_VIEW_STATE["show_overlays"] = getattr(getattr(space, "overlay", None), "show_overlays", True)
    _SAVED_VIEW_STATE["show_gizmo"] = getattr(space, "show_gizmo", True)
    _SAVED_VIEW_STATE["show_region_toolbar"] = getattr(space, "show_region_toolbar", True)
    _SAVED_VIEW_STATE["show_region_ui"] = getattr(space, "show_region_ui", True)
    _SAVED_VIEW_STATE["show_region_header"] = getattr(space, "show_region_header", True)
    if rv3d is not None:
        _SAVED_VIEW_STATE["view_perspective"] = getattr(rv3d, "view_perspective", "PERSP")


def _restore_view3d_state(win, clear: bool = True) -> None:
    if win is None or win.screen is None or not _SAVED_VIEW_STATE:
        return
    _v3d_area, _win_region, space, rv3d = _find_main_view3d(win.screen)
    if space is not None:
        if hasattr(space, "shading") and "shading_type" in _SAVED_VIEW_STATE:
            try:
                space.shading.type = _SAVED_VIEW_STATE["shading_type"]
            except Exception:
                pass
        if hasattr(space, "overlay"):
            space.overlay.show_overlays = _SAVED_VIEW_STATE.get("show_overlays", True)
        if hasattr(space, "show_gizmo"):
            space.show_gizmo = _SAVED_VIEW_STATE.get("show_gizmo", True)
        if hasattr(space, "show_region_toolbar"):
            space.show_region_toolbar = _SAVED_VIEW_STATE.get("show_region_toolbar", True)
        if hasattr(space, "show_region_ui"):
            space.show_region_ui = _SAVED_VIEW_STATE.get("show_region_ui", True)
        if hasattr(space, "show_region_header"):
            space.show_region_header = _SAVED_VIEW_STATE.get("show_region_header", True)
    if rv3d is not None and "view_perspective" in _SAVED_VIEW_STATE:
        try:
            rv3d.view_perspective = _SAVED_VIEW_STATE["view_perspective"]
        except Exception:
            pass
    if clear:
        _SAVED_VIEW_STATE.clear()


def _configure_studio_viewport(win):
    scene = win.scene
    ml = scene.motion_layers
    compat.set_eevee_engine(scene)
    cam = layer_manager.get_comp_camera(scene)
    layer_manager.get_or_create_2d_rig(scene)

    if cam is not None and cam.data is not None:
        if hasattr(cam.data, "show_passepartout"):
            cam.data.show_passepartout = True
        if hasattr(cam.data, "passepartout_alpha"):
            cam.data.passepartout_alpha = 0.92

    v3d_area, win_region, space, rv3d = _find_main_view3d(win.screen)
    if space is None:
        return v3d_area, win_region

    _snapshot_view3d_state(space, rv3d)

    # Clean After Effects Viewer Canvas (pure RNA assignments — zero crash risk!)
    compat.set_viewport_material_preview(space)
    if hasattr(space, "overlay"):
        space.overlay.show_overlays = False
    if hasattr(space, "show_gizmo"):
        space.show_gizmo = False
    if hasattr(space, "show_region_toolbar"):
        space.show_region_toolbar = False
    if hasattr(space, "show_region_ui"):
        space.show_region_ui = False
    if hasattr(space, "show_region_header"):
        space.show_region_header = False

    if rv3d is not None:
        space.camera = cam
        rv3d.view_perspective = "PERSP" if ml.viewer_orbit_mode else "CAMERA"
        if not ml.viewer_orbit_mode:
            if hasattr(rv3d, "view_camera_offset"):
                rv3d.view_camera_offset = (0.0, 0.0)
            if hasattr(rv3d, "view_camera_zoom"):
                rv3d.view_camera_zoom = -18.0
            gpu_viewer.request_camera_fit(4)

    return v3d_area, win_region


def _start_studio_modal_deferred():
    """Start the interactive modal controller cleanly once the maximized screen is ready."""
    win = _get_active_window()
    if win is None or win.scene is None or not hasattr(win.scene, "motion_layers"):
        return None
    if not win.scene.motion_layers.is_studio_mode:
        return None

    v3d_area, win_region = _configure_studio_viewport(win)
    layer_manager.push_undo_step("Enter Motion Studio")
    enable_draw_handler()

    if not _MODAL_RUNNING and v3d_area is not None and win_region is not None:
        try:
            with bpy.context.temp_override(window=win, screen=win.screen, area=v3d_area, region=win_region):
                bpy.ops.motion_layers.studio_modal("INVOKE_DEFAULT")
        except Exception:
            print("[MotionLayers] Could not start studio modal via temp_override:")
            traceback.print_exc()

    _UI_STATE.set_status("Motion Studio Active — click '+New' or '+Text' to begin!")
    _tag_redraw_all(win)
    return None


def enter_motion_studio(context) -> None:
    """Switch cleanly into full-window After Effects Motion Studio using native screen_full_area (zero segfaults!)."""
    global _ENTERED_FULL_AREA
    win = _get_active_window(context)
    scene = context.scene if (context and getattr(context, "scene", None)) else (win.scene if win else None)
    if scene is None or not hasattr(scene, "motion_layers"):
        return
    ml = scene.motion_layers
    ml.is_studio_mode = True
    ml.show_timeline_overlay = True
    layer_manager.register_handlers()
    if ml.timeline_height_ratio < 0.20:
        ml.timeline_height_ratio = 0.36

    # Snapshot viewport & maximize the 3D Viewport cleanly (keeps Blender's Top Bar visible!)
    if win is not None and win.screen is not None:
        v3d_area, win_region, space, rv3d = _find_main_view3d(win.screen)
        _snapshot_view3d_state(space, rv3d)

        if v3d_area is not None and not getattr(win.screen, "show_fullscreen", False) and len(win.screen.areas) > 1:
            try:
                override_kw = {"window": win, "screen": win.screen, "area": v3d_area}
                if win_region is not None:
                    override_kw["region"] = win_region
                with bpy.context.temp_override(**override_kw):
                    bpy.ops.screen.screen_full_area(use_hide_panels=False)
                _ENTERED_FULL_AREA = True
            except Exception:
                print("[MotionLayers] screen_full_area skipped:")
                traceback.print_exc()
                _ENTERED_FULL_AREA = False

    enable_draw_handler()

    # Configure viewport & start modal cleanly on the next event loop tick
    if hasattr(bpy.app, "timers") and hasattr(bpy.app.timers, "register"):
        bpy.app.timers.register(_start_studio_modal_deferred, first_interval=0.05)
    else:
        _start_studio_modal_deferred()


def exit_motion_studio(context) -> None:
    """Restore your exact previous Blender layout & viewport settings with all 2D/3D layers intact."""
    global _MODAL_RUNNING, _ENTERED_FULL_AREA
    win = _get_active_window(context)
    scene = context.scene if (context and getattr(context, "scene", None)) else (win.scene if win else None)
    if scene is not None and hasattr(scene, "motion_layers"):
        scene.motion_layers.is_studio_mode = False
    for sc in getattr(bpy.data, "scenes", ()):
        if hasattr(sc, "motion_layers"):
            sc.motion_layers.is_studio_mode = False

    _MODAL_RUNNING = False
    _TIMELINE_DRAG_STATE.clear()
    _VIEWER_DRAG_STATE.clear()
    _UI_STATE.drag.clear()
    _UI_STATE.floating_menu = None
    _UI_STATE.search_focused = False
    try:
        from . import ram_cache
        ram_cache.clear_all_caches()
    except Exception:
        pass
    disable_draw_handler()

    if win is not None and win.screen is not None:
        _restore_view3d_state(win, clear=False)
        if _ENTERED_FULL_AREA and getattr(win.screen, "show_fullscreen", False):
            _ENTERED_FULL_AREA = False
            try:
                with bpy.context.temp_override(window=win, screen=win.screen):
                    bpy.ops.screen.back_to_previous()
            except Exception:
                try:
                    v3d_area, _win_region, _, _ = _find_main_view3d(win.screen)
                    if v3d_area is not None:
                        with bpy.context.temp_override(window=win, screen=win.screen, area=v3d_area):
                            bpy.ops.screen.screen_full_area(use_hide_panels=False)
                except Exception:
                    pass
        else:
            _ENTERED_FULL_AREA = False

        _restore_view3d_state(win, clear=True)
        _tag_redraw_all(win)


# ---------------------------------------------------------------------------
# Single Native Top-Right Mode Switcher & Native Blender Top Bar Menu Integration
# ---------------------------------------------------------------------------

def _get_scene_ml(context):
    scene = getattr(context, "scene", None)
    if scene is None and getattr(context, "window", None) is not None:
        scene = context.window.scene
    if scene is None or not hasattr(scene, "motion_layers"):
        return None, None
    return scene, scene.motion_layers


def _is_studio_active(context) -> bool:
    _scene, ml = _get_scene_ml(context)
    return bool(ml is not None and ml.is_studio_mode)


def _draw_mode_buttons(layout, context):
    _scene, ml = _get_scene_ml(context)
    if ml is None:
        return
    is_studio = ml.is_studio_mode

    row = layout.row(align=True)
    op_b = row.operator(
        "motion_layers.switch_mode",
        text="Blender",
        icon="BLENDER",
        depress=(not is_studio),
    )
    op_b.target_mode = "BLENDER"

    op_s = row.operator(
        "motion_layers.switch_mode",
        text="Motion Studio",
        icon="SEQUENCE",
        depress=is_studio,
    )
    op_s.target_mode = "STUDIO"


def draw_topbar_switcher(self, context):
    """Draw the single prominent 'Blender | Motion Studio' switcher in Blender's Top Bar."""
    if getattr(context, "region", None) is not None and context.region.alignment != "RIGHT":
        return
    _draw_mode_buttons(self.layout, context)


class ML_MT_color_depth(Menu):
    bl_idname = "ML_MT_color_depth"
    bl_label = "Project Color Depth"

    def draw(self, context):
        from . import exporter
        scene, _ml = _get_scene_ml(context)
        cur_bpc = exporter.get_project_bpc(scene) if scene is not None else "8"
        layout = self.layout
        for bpc_val, label in (
            ("8", "8 bpc (Integer · PNG / MP4)"),
            ("16", "16 bpc (High Precision · PNG / TIFF / EXR)"),
            ("32", "32 bpc Float (HDR · OpenEXR)"),
        ):
            icon = "CHECKBOX_HLT" if cur_bpc == bpc_val else "CHECKBOX_DEHLT"
            op = layout.operator("motion_layers.set_color_depth", text=label, icon=icon)
            op.bpc = bpc_val
            op.cycle = False


class ML_MT_comp_presets(Menu):
    bl_idname = "ML_MT_comp_presets"
    bl_label = "Resolution & Frame Rate Presets"

    def draw(self, context):
        scene, _ml = _get_scene_ml(context)
        rx = getattr(getattr(scene, "render", None), "resolution_x", 1920)
        ry = getattr(getattr(scene, "render", None), "resolution_y", 1080)
        fps = getattr(getattr(scene, "render", None), "fps", 30)
        layout = self.layout
        presets = (
            ("1080P_30", "1920×1080 HD · 30fps", rx == 1920 and ry == 1080 and fps == 30),
            ("4K_30", "3840×2160 4K · 30fps", rx == 3840 and ry == 2160),
            ("VERTICAL_30", "1080×1920 Vertical 9:16 · 30fps", rx == 1080 and ry == 1920),
            ("SQUARE_30", "1080×1080 Square 1:1 · 30fps", rx == 1080 and ry == 1080),
            ("1080P_60", "1920×1080 HD · 60fps", rx == 1920 and ry == 1080 and fps == 60),
        )
        for pid, label, is_cur in presets:
            icon = "CHECKBOX_HLT" if is_cur else "CHECKBOX_DEHLT"
            op = layout.operator("motion_layers.studio_menu_action", text=label, icon=icon)
            op.action = "COMP_RES_PRESET"
            op.param = pid


class ML_MT_composition(Menu):
    bl_idname = "ML_MT_composition"
    bl_label = "Composition"

    def draw(self, context):
        layout = self.layout
        layout.operator("motion_layers.new_composition", text="New Composition... (Ctrl+N)", icon="ADD")
        layout.operator("motion_layers.import_aep", text="Import After Effects Project (.aep / .aepx)...", icon="IMPORT")
        layout.operator("motion_layers.import_svg", text="Import SVG Vector Logo (.svg)...", icon="CURVE_BEZCURVE")
        layout.operator("motion_layers.export_aep", text="Export After Effects Project (.aep / .aepx / .jsx)...", icon="EXPORT")
        layout.operator("motion_layers.comp_settings", text="Composition Settings... (Ctrl+K)", icon="PREFERENCES")
        layout.menu("ML_MT_comp_presets", text="Resolution Presets", icon="OUTPUT")
        layout.menu("ML_MT_color_depth", text="Project Color Depth", icon="COLOR")
        layout.separator()
        layout.operator("motion_layers.precompose_layer", text="Pre-Compose Active Layer... (Ctrl+Shift+C)", icon="OUTLINER_COLLECTION")
        op = layout.operator("motion_layers.studio_menu_action", text="Delete Current Composition", icon="TRASH")
        op.action = "DELETE_COMP"
        layout.separator()
        layout.operator("motion_layers.add_to_render_queue", text="Add to Render Queue (Ctrl+M)", icon="RENDER_ANIMATION")
        layout.operator("motion_layers.blender_render_settings", text="Blender Render & Output Settings...", icon="SCENE")
        op = layout.operator("motion_layers.export_comp", text="Render Current Frame (F12)", icon="RENDER_STILL")
        op.render_mode = "FRAME"
        op = layout.operator("motion_layers.export_comp", text="Render Animation (Ctrl+F12)", icon="RENDER_ANIMATION")
        op.render_mode = "ANIMATION"
        layout.separator()
        op = layout.operator("motion_layers.studio_menu_action", text="RAM Preview (Numpad 0)", icon="PLAY")
        op.action = "RAM_PREVIEW"
        op = layout.operator("motion_layers.studio_menu_action", text="Purge RAM Cache", icon="TRASH")
        op.action = "PURGE_RAM_CACHE"
        op = layout.operator("motion_layers.studio_menu_action", text="Fit Composition to Viewer", icon="VIEW_CAMERA")
        op.action = "FIT_VIEWER"


class ML_MT_layer_masks(Menu):
    bl_idname = "ML_MT_layer_masks"
    bl_label = "Mask"

    def draw(self, context):
        layout = self.layout
        for stype, label, icon in (
            ("RECT", "New Rectangle Mask", "MESH_PLANE"),
            ("ELLIPSE", "New Ellipse Mask", "MESH_CIRCLE"),
            ("STAR", "New Star Mask", "SOLO_ON"),
            ("CUSTOM", "New Freeform Path Mask", "CURVE_BEZCURVE"),
        ):
            op = layout.operator("motion_layers.add_mask", text=label, icon=icon)
            op.shape_type = stype
        layout.separator()
        layout.operator("motion_layers.convert_mask_to_freeform", text="Convert Active Mask to Freeform Path", icon="MOD_CURVE")
        layout.operator("motion_layers.keyframe_mask_path", text="Keyframe Active Mask Path", icon="KEY_HLT")


class ML_MT_layer(Menu):
    bl_idname = "ML_MT_layer"
    bl_label = "Layer"

    def draw(self, context):
        scene, ml = _get_scene_ml(context)
        layout = self.layout
        for ltype, label, icon in (
            ("TEXT", "New Text (Ctrl+Alt+Shift+T)", "FONT_DATA"),
            ("SHAPE", "New Shape Layer", "MESH_PLANE"),
            ("SOLID", "New Solid (Ctrl+Y)", "MESH_GRID"),
            ("NULL", "New Null Object", "EMPTY_AXIS"),
            ("ADJUSTMENT", "New Adjustment Layer (Ctrl+Alt+Y)", "SHADERFX"),
            ("REFLECTIVE_FLOOR", "New Reflective Floor", "MOD_MIRROR"),
        ):
            op = layout.operator("motion_layers.add_layer", text=label, icon=icon)
            op.layer_type = ltype

        op = layout.operator("motion_layers.add_media_layer", text="New Image Layer...", icon="IMAGE_DATA")
        op.layer_type = "IMAGE"
        op = layout.operator("motion_layers.add_media_layer", text="New Video Layer...", icon="FILE_MOVIE")
        op.layer_type = "VIDEO"
        layout.operator("motion_layers.import_svg", text="Import SVG Vector Logo (.svg)...", icon="CURVE_BEZCURVE")

        layout.separator()
        layout.menu("ML_MT_layer_masks", text="Mask", icon="MOD_MASK")

        active_layer = layer_manager.get_active_layer(scene) if scene is not None else None
        if active_layer is not None and active_layer.layer_type == "TEXT":
            layout.separator()
            layout.operator("motion_layers.edit_text_inline", text="Edit Text Content...", icon="OUTLINER_DATA_FONT")
            layout.operator("motion_layers.blender_text_settings", text="Blender Text & Font Settings...", icon="FONT_DATA")

        layout.separator()
        layout.operator("motion_layers.precompose_layer", text="Pre-Compose Active Layer... (Ctrl+Shift+C)", icon="OUTLINER_COLLECTION")
        layout.operator("motion_layers.duplicate_layer", text="Duplicate Layer (Ctrl+D)", icon="DUPLICATE")
        layout.operator("motion_layers.split_layer", text="Split Layer at Playhead (Ctrl+Shift+D)", icon="MOD_EXPLODE")
        layout.operator("motion_layers.delete_layer", text="Delete Layer", icon="TRASH")

        layout.separator()
        op = layout.operator("motion_layers.studio_menu_action", text="Center Layer in Composition", icon="ALIGN_CENTER")
        op.action = "ALIGN_CENTER"
        op = layout.operator("motion_layers.studio_menu_action", text="Reset Transform", icon="LOOP_BACK")
        op.action = "RESET_TRANSFORM"


def _draw_effect_category(layout, category_name: str):
    from .properties import EFFECT_TYPE_ITEMS
    for eid, label, _desc, cat in EFFECT_TYPE_ITEMS:
        if cat == category_name:
            op = layout.operator("motion_layers.add_effect", text=label, icon="SHADERFX")
            op.effect_type = eid


class ML_MT_effect_blur(Menu):
    bl_idname = "ML_MT_effect_blur"
    bl_label = "Blur & Sharpen"

    def draw(self, context):
        _draw_effect_category(self.layout, "Blur")


class ML_MT_effect_glow(Menu):
    bl_idname = "ML_MT_effect_glow"
    bl_label = "Glow & Stylize"

    def draw(self, context):
        _draw_effect_category(self.layout, "Glow & Stylize")


class ML_MT_effect_generate(Menu):
    bl_idname = "ML_MT_effect_generate"
    bl_label = "Generate"

    def draw(self, context):
        _draw_effect_category(self.layout, "Generate")


class ML_MT_effect_color(Menu):
    bl_idname = "ML_MT_effect_color"
    bl_label = "Color Correction"

    def draw(self, context):
        _draw_effect_category(self.layout, "Color")


class ML_MT_effect_distort(Menu):
    bl_idname = "ML_MT_effect_distort"
    bl_label = "Distort & Glitch"

    def draw(self, context):
        _draw_effect_category(self.layout, "Distort")


class ML_MT_effect_film(Menu):
    bl_idname = "ML_MT_effect_film"
    bl_label = "Film & Finish"

    def draw(self, context):
        _draw_effect_category(self.layout, "Film")


class ML_MT_effect_transition(Menu):
    bl_idname = "ML_MT_effect_transition"
    bl_label = "Transition"

    def draw(self, context):
        _draw_effect_category(self.layout, "Transition")


class ML_MT_effect_keying(Menu):
    bl_idname = "ML_MT_effect_keying"
    bl_label = "Keying & Matte"

    def draw(self, context):
        _draw_effect_category(self.layout, "Keying & Matte")


class ML_MT_effect_compositor(Menu):
    bl_idname = "ML_MT_effect_compositor"
    bl_label = "Compositor (GPU)"

    def draw(self, context):
        _draw_effect_category(self.layout, "Compositor (GPU)")


class ML_MT_effect(Menu):
    bl_idname = "ML_MT_effect"
    bl_label = "Effect"

    def draw(self, context):
        layout = self.layout
        layout.menu("ML_MT_effect_blur", text="Blur & Sharpen", icon="MOD_SMOOTH")
        layout.menu("ML_MT_effect_glow", text="Glow & Stylize", icon="LIGHT_SUN")
        layout.menu("ML_MT_effect_generate", text="Generate", icon="TEXTURE")
        layout.menu("ML_MT_effect_transition", text="Transition", icon="MOD_BUILD")
        layout.menu("ML_MT_effect_color", text="Color Correction", icon="COLOR")
        layout.menu("ML_MT_effect_distort", text="Distort & Glitch", icon="MOD_WAVE")
        layout.menu("ML_MT_effect_keying", text="Keying & Matte", icon="MOD_MASK")
        layout.menu("ML_MT_effect_film", text="Film & Finish", icon="CAMERA_DATA")
        layout.separator()
        layout.menu("ML_MT_effect_compositor", text="Compositor (GPU)", icon="NODE_COMPOSITING")


class ML_MT_animation_presets(Menu):
    bl_idname = "ML_MT_animation_presets"
    bl_label = "Animation Presets"

    def draw(self, context):
        from . import animation
        layout = self.layout
        for pid, label, _desc, cat in animation.ANIMATION_PRESETS:
            op = layout.operator("motion_layers.apply_preset", text=f"{label}  ({cat})", icon="ACTION")
            op.preset_id = pid


class ML_MT_animation(Menu):
    bl_idname = "ML_MT_animation"
    bl_label = "Animation"

    def draw(self, context):
        layout = self.layout
        layout.operator("motion_layers.easy_ease", text="Easy Ease Keyframes (F9)", icon="IPO_BEZIER")
        layout.separator()
        for prop_key, label in (
            ("U", "Reveal Animated Properties (U)"),
            ("ALL", "Reveal All Transform Properties"),
            ("P", "Reveal Position (P)"),
            ("S", "Reveal Scale (S)"),
            ("R", "Reveal Rotation (R)"),
            ("T", "Reveal Opacity (T)"),
            ("M", "Reveal Mask Path (M)"),
        ):
            op = layout.operator("motion_layers.reveal_property", text=label, icon="KEYFRAME")
            op.prop_key = prop_key
        layout.separator()
        for pname, label in (
            ("position", "Keyframe Position"),
            ("scale", "Keyframe Scale"),
            ("rotation", "Keyframe Rotation"),
            ("opacity", "Keyframe Opacity"),
        ):
            op = layout.operator("motion_layers.keyframe_property", text=label, icon="KEY_HLT")
            op.prop_name = pname
        layout.separator()
        layout.menu("ML_MT_animation_presets", text="Apply Animation Preset", icon="PRESET")


class ML_MT_studio_workspaces(Menu):
    bl_idname = "ML_MT_studio_workspaces"
    bl_label = "Motion Studio Workspaces"

    def draw(self, context):
        _scene, ml = _get_scene_ml(context)
        cur_ws = ml.active_workspace if ml is not None else "DEFAULT"
        layout = self.layout
        for wsid, label in (
            ("DEFAULT", "Default"),
            ("EFFECTS", "Effects"),
            ("ANIMATION", "Animation"),
            ("TEXT", "Text"),
        ):
            icon = "CHECKBOX_HLT" if cur_ws == wsid else "CHECKBOX_DEHLT"
            op = layout.operator("motion_layers.studio_menu_action", text=label, icon=icon)
            op.action = "SET_WORKSPACE"
            op.param = wsid
        layout.separator()
        op = layout.operator("motion_layers.studio_menu_action", text="Reset Workspace Layout", icon="LOOP_BACK")
        op.action = "RESET_LAYOUT"


class ML_MT_studio_panels(Menu):
    bl_idname = "ML_MT_studio_panels"
    bl_label = "Motion Studio Panels"

    def draw(self, context):
        from . import panel_layout
        scene, _ml = _get_scene_ml(context)
        cur_layout = panel_layout.load_layout(scene) if scene is not None else {}
        layout = self.layout
        for pid in panel_layout.PANEL_ORDER:
            plbl = panel_layout.PANEL_SPECS[pid]["label"]
            is_open = panel_layout.is_panel_open(cur_layout, pid) if scene is not None else False
            icon = "CHECKBOX_HLT" if is_open else "CHECKBOX_DEHLT"
            op = layout.operator("motion_layers.studio_menu_action", text=plbl, icon=icon)
            op.action = "TOGGLE_PANEL"
            op.param = pid


class ML_MT_studio_view(Menu):
    bl_idname = "ML_MT_studio_view"
    bl_label = "Studio"

    def draw(self, context):
        _scene, ml = _get_scene_ml(context)
        layout = self.layout
        op = layout.operator("motion_layers.studio_menu_action", text="Fit Composition to Viewer", icon="VIEW_CAMERA")
        op.action = "FIT_VIEWER"
        if ml is not None:
            op = layout.operator(
                "motion_layers.studio_menu_action",
                text="Show Title / Action Safe Guides",
                icon="CHECKBOX_HLT" if ml.show_safe_guides else "CHECKBOX_DEHLT",
            )
            op.action = "TOGGLE_GUIDES"
            op = layout.operator(
                "motion_layers.studio_menu_action",
                text="Show Layer Controls / Handles",
                icon="CHECKBOX_HLT" if ml.show_viewer_hud else "CHECKBOX_DEHLT",
            )
            op.action = "TOGGLE_HANDLES"
            op = layout.operator(
                "motion_layers.studio_menu_action",
                text="Transparency Grid",
                icon="CHECKBOX_HLT" if ml.show_transparency_grid else "CHECKBOX_DEHLT",
            )
            op.action = "TOGGLE_TRANSPARENCY"
            op = layout.operator(
                "motion_layers.studio_menu_action",
                text="3D Orbit Preview",
                icon="CHECKBOX_HLT" if ml.viewer_orbit_mode else "CHECKBOX_DEHLT",
            )
            op.action = "TOGGLE_ORBIT"
        layout.separator()
        op = layout.operator("motion_layers.studio_menu_action", text="RAM Preview (Numpad 0)", icon="PLAY")
        op.action = "RAM_PREVIEW"
        op = layout.operator("motion_layers.studio_menu_action", text="Purge RAM Cache", icon="TRASH")
        op.action = "PURGE_RAM_CACHE"
        layout.separator()
        layout.menu("ML_MT_studio_workspaces", text="Workspaces", icon="WORKSPACE")
        layout.menu("ML_MT_studio_panels", text="Panels", icon="WINDOW")


def draw_topbar_editor_menus(self, context):
    """Integrate Motion Studio menus directly into Blender's native Top Bar menu strip."""
    if not _is_studio_active(context):
        return
    layout = self.layout
    layout.menu("ML_MT_composition", text="Composition")
    layout.menu("ML_MT_layer", text="Layer")
    layout.menu("ML_MT_effect", text="Effect")
    layout.menu("ML_MT_animation", text="Animation")
    layout.menu("ML_MT_studio_view", text="Studio")


def draw_file_import_aep(self, context):
    self.layout.operator("motion_layers.import_aep", text="Adobe After Effects Project (.aep / .aepx)", icon="SEQUENCE")
    self.layout.operator("motion_layers.import_svg", text="MotionLayers SVG Vector Logo (.svg)", icon="CURVE_BEZCURVE")


def draw_file_export_aep(self, context):
    self.layout.operator("motion_layers.export_aep", text="Adobe After Effects Project (.aep / .aepx / .jsx)", icon="SEQUENCE")


def draw_file_menu_studio(self, context):
    if not _is_studio_active(context):
        return
    layout = self.layout
    layout.separator()
    layout.operator("motion_layers.import_aep", text="Import After Effects Project (.aep / .aepx)...", icon="IMPORT")
    layout.operator("motion_layers.import_svg", text="Import SVG Vector Logo (.svg)...", icon="CURVE_BEZCURVE")
    layout.operator("motion_layers.export_aep", text="Export After Effects Project (.aep / .aepx / .jsx)...", icon="EXPORT")
    layout.operator("motion_layers.save_template", text="Save as Motion Template", icon="FILE_TICK")
    layout.menu("ML_MT_color_depth", text="Project Color Depth", icon="COLOR")
    op = layout.operator("motion_layers.add_media_layer", text="Import Image Layer...", icon="IMAGE_DATA")
    op.layer_type = "IMAGE"
    op = layout.operator("motion_layers.add_media_layer", text="Import Video Layer...", icon="FILE_MOVIE")
    op.layer_type = "VIDEO"


def draw_edit_menu_studio(self, context):
    if not _is_studio_active(context):
        return
    layout = self.layout
    layout.separator()
    op = layout.operator("motion_layers.studio_menu_action", text="Motion Studio Undo (Ctrl+Z)", icon="LOOP_BACK")
    op.action = "SAFE_UNDO"
    op = layout.operator("motion_layers.studio_menu_action", text="Motion Studio Redo (Ctrl+Shift+Z)", icon="LOOP_FORWARDS")
    op.action = "SAFE_REDO"
    layout.operator("motion_layers.duplicate_layer", text="Duplicate Layer (Ctrl+D)", icon="DUPLICATE")
    layout.operator("motion_layers.split_layer", text="Split Layer (Ctrl+Shift+D)", icon="MOD_EXPLODE")
    layout.operator("motion_layers.delete_layer", text="Delete Layer", icon="TRASH")
    op = layout.operator("motion_layers.studio_menu_action", text="Reset Layer Transform", icon="LOOP_BACK")
    op.action = "RESET_TRANSFORM"


def draw_render_menu_studio(self, context):
    if not _is_studio_active(context):
        return
    layout = self.layout
    layout.separator()
    layout.operator("motion_layers.add_to_render_queue", text="Add Comp to Render Queue (Ctrl+M)", icon="RENDER_ANIMATION")
    layout.operator("motion_layers.blender_render_settings", text="Motion Studio Render & Output Settings...", icon="SCENE")
    op = layout.operator("motion_layers.export_comp", text="Render Composition Frame (F12)", icon="RENDER_STILL")
    op.render_mode = "FRAME"
    op = layout.operator("motion_layers.export_comp", text="Render Composition Animation (Ctrl+F12)", icon="RENDER_ANIMATION")
    op.render_mode = "ANIMATION"


def draw_window_menu_studio(self, context):
    if not _is_studio_active(context):
        return
    layout = self.layout
    layout.separator()
    layout.menu("ML_MT_studio_workspaces", text="Motion Studio Workspaces", icon="WORKSPACE")
    layout.menu("ML_MT_studio_panels", text="Motion Studio Panels", icon="WINDOW")


def draw_help_menu_shortcuts(self, context):
    self.layout.separator()
    self.layout.operator("motion_layers.show_shortcuts", text="MotionLayers Keyboard Shortcuts", icon="KEYINGSET")


CLASSES = (
    ML_OT_studio_modal,
    ML_MT_color_depth,
    ML_MT_comp_presets,
    ML_MT_composition,
    ML_MT_layer_masks,
    ML_MT_layer,
    ML_MT_effect_blur,
    ML_MT_effect_glow,
    ML_MT_effect_generate,
    ML_MT_effect_color,
    ML_MT_effect_distort,
    ML_MT_effect_film,
    ML_MT_effect_transition,
    ML_MT_effect_keying,
    ML_MT_effect_compositor,
    ML_MT_effect,
    ML_MT_animation_presets,
    ML_MT_animation,
    ML_MT_studio_workspaces,
    ML_MT_studio_panels,
    ML_MT_studio_view,
)


def _topbar_hooks():
    return (
        (getattr(bpy.types, "TOPBAR_HT_upper_bar", None), draw_topbar_switcher),
        (getattr(bpy.types, "TOPBAR_MT_editor_menus", None), draw_topbar_editor_menus),
        (getattr(bpy.types, "TOPBAR_MT_file", None), draw_file_menu_studio),
        (getattr(bpy.types, "TOPBAR_MT_file_import", None), draw_file_import_aep),
        (getattr(bpy.types, "TOPBAR_MT_file_export", None), draw_file_export_aep),
        (getattr(bpy.types, "TOPBAR_MT_edit", None), draw_edit_menu_studio),
        (getattr(bpy.types, "TOPBAR_MT_render", None), draw_render_menu_studio),
        (getattr(bpy.types, "TOPBAR_MT_window", None), draw_window_menu_studio),
        (getattr(bpy.types, "TOPBAR_MT_help", None), draw_help_menu_shortcuts),
    )


def register():
    for cls in CLASSES:
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
        bpy.utils.register_class(cls)
    for target, fn in _topbar_hooks():
        if target is not None:
            target.append(fn)


def unregister():
    try:
        from . import ram_cache
        ram_cache.clear_all_caches()
    except Exception:
        pass
    disable_draw_handler()
    for target, fn in _topbar_hooks():
        if target is not None:
            try:
                target.remove(fn)
            except Exception:
                pass
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
