# SPDX-License-Identifier: GPL-3.0-or-later
"""GPU-drawn Composition Viewer HUD:
- Camera-locked 16:9 Composition Frame, Passepartout & Safe Guides (tracks zoom, pan, and 3D orbit!)
- Auto-fit camera cleanly centered inside the Composition Viewer
- 1:1 cursor-locked dragging (via region_2d_to_location_3d)
- All 8 interactive resize handles (4 corners + 4 midpoints) & top rotation knob
- Reliable Double-Click & Type Tool live on-canvas Text Editing
- Smooth Mouse-Wheel Zoom & Middle-Mouse / Hand Tool Pan
"""

import math
import time
import bpy
import gpu
from bpy_extras import view3d_utils
from mathutils import Vector

from . import ae_studio_ui, animation, layer_manager
from .ae_studio_ui import (
    AE_BLUE_TEXT,
    draw_circle,
    draw_circle_outline,
    draw_line,
    draw_rect,
    draw_rect_outline,
    draw_rounded_rect,
    draw_rounded_rect_outline,
    draw_text,
)


COL_BOUNDS = (0.24, 0.72, 1.0, 0.92)
COL_HANDLE = (1.0, 1.0, 1.0, 1.0)
COL_ANCHOR = (1.0, 0.42, 0.24, 0.95)
COL_GUIDE = (0.78, 0.86, 1.0, 0.42)
COL_GUIDE_INNER = (0.78, 0.86, 1.0, 0.28)
COL_COMP_BORDER = (0.36, 0.40, 0.48, 0.85)
COL_TEXT_EDIT = (0.98, 0.36, 0.36, 0.95)
HANDLE_R = 4.5

# Persistent click history kept OUTSIDE viewer_state so mouse-up drag cleanup never erases double-clicks!
_LAST_CLICK = {
    "time": 0.0,
    "pos": (-999.0, -999.0),
    "layer_index": -1,
}

# One-shot auto-fit state so camera centers cleanly inside rects.viewer without locking user pan/zoom
_FIT_STATE = {
    "pending_steps": 0,
}


def request_camera_fit(steps: int = 3) -> None:
    """Schedule automatic camera fit inside the center viewer canvas."""
    _FIT_STATE["pending_steps"] = max(_FIT_STATE["pending_steps"], int(steps))


def _bilerp_quad(tl, tr, br, bl, u: float, v: float) -> tuple[float, float]:
    """Bilinearly interpolate a point (u, v in [0..1]) inside a projected 2D quad."""
    top_x = tl[0] + (tr[0] - tl[0]) * u
    top_y = tl[1] + (tr[1] - tl[1]) * u
    bot_x = bl[0] + (br[0] - bl[0]) * u
    bot_y = bl[1] + (br[1] - bl[1]) * u
    return (
        bot_x + (top_x - bot_x) * v,
        bot_y + (top_y - bot_y) * v,
    )


def _draw_quad_outline(p0, p1, p2, p3, color) -> None:
    draw_line(p0[0], p0[1], p1[0], p1[1], color)
    draw_line(p1[0], p1[1], p2[0], p2[1], color)
    draw_line(p2[0], p2[1], p3[0], p3[1], color)
    draw_line(p3[0], p3[1], p0[0], p0[1], color)


def project_camera_frame_2d(scene, region, rv3d):
    """Project the active composition camera's 4 frustum corners into logical HiDPI viewport coords.

    Returns (tl, tr, br, bl) or None if the camera cannot be projected.
    """
    if scene is None or region is None or rv3d is None:
        return None
    cam = scene.camera
    if cam is None or cam.data is None or not hasattr(cam.data, "view_frame"):
        return None
    s = ae_studio_ui.get_ui_scale()
    try:
        # Blender view_frame order: [0]=TR, [1]=BR, [2]=BL, [3]=TL in camera local space
        vf = cam.data.view_frame(scene=scene)
        if not vf or len(vf) < 4:
            return None
        dist = max(0.25, float(scene.motion_layers.comp_plane_distance))
        pts = []
        for corner in vf[:4]:
            # Scale corner onto the 2D comp plane depth so 3D-orbit camera guides align with layers too!
            cz = abs(float(corner.z))
            scale = (dist / cz) if cz > 1e-4 else 1.0
            local_pt = Vector((corner.x * scale, corner.y * scale, corner.z * scale))
            wco = cam.matrix_world @ local_pt
            p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
            if p2d is None:
                return None
            pts.append((float(p2d.x) / s, float(p2d.y) / s))
        tr, br, bl, tl = pts[0], pts[1], pts[2], pts[3]
        return (tl, tr, br, bl)
    except Exception:
        return None


def _step_auto_fit_camera(scene, region, rv3d, rects: ae_studio_ui.StudioRects, quad) -> None:
    """Converge Blender's view_camera_zoom and view_camera_offset to fit the comp dead-center inside rects.viewer."""
    if _FIT_STATE["pending_steps"] <= 0 or quad is None:
        return
    if getattr(rv3d, "view_perspective", "") != "CAMERA":
        _FIT_STATE["pending_steps"] = 0
        return
    if not hasattr(rv3d, "view_camera_zoom") or not hasattr(rv3d, "view_camera_offset"):
        _FIT_STATE["pending_steps"] = 0
        return

    tl, tr, br, bl = quad
    xs = (tl[0], tr[0], br[0], bl[0])
    ys = (tl[1], tr[1], br[1], bl[1])
    cam_w = max(10.0, max(xs) - min(xs))
    cam_h = max(10.0, max(ys) - min(ys))
    cam_cx = (min(xs) + max(xs)) * 0.5
    cam_cy = (min(ys) + max(ys)) * 0.5

    vx, vy, vw, vh = rects.viewer
    target_cx = vx + vw * 0.5
    target_cy = vy + vh * 0.5
    pad = 26.0
    target_w = max(60.0, vw - pad * 2.0)
    target_h = max(40.0, vh - pad * 2.0)

    # 1. Fit zoom smoothly
    ratio = min(target_w / cam_w, target_h / cam_h)
    cur_zoom = float(rv3d.view_camera_zoom)
    cur_fac = ((math.sqrt(2.0) + cur_zoom / 50.0) ** 2) * 0.25
    new_fac = max(0.06, min(6.0, cur_fac * ratio))
    new_zoom = max(-30.0, min(600.0, (2.0 * math.sqrt(new_fac) - math.sqrt(2.0)) * 50.0))

    # 2. Shift offset so camera center matches target viewer center
    # In Blender, offset moves the camera frame by approx (-d_off * region_dim * 2 * zoom_fac)
    s = ae_studio_ui.get_ui_scale()
    lw = max(100.0, region.width / s)
    lh = max(100.0, region.height / s)
    err_x = target_cx - cam_cx
    err_y = target_cy - cam_cy
    denom_x = max(40.0, lw * 2.0 * max(0.08, cur_fac))
    denom_y = max(40.0, lh * 2.0 * max(0.08, cur_fac))

    ox, oy = float(rv3d.view_camera_offset[0]), float(rv3d.view_camera_offset[1])
    if abs(ratio - 1.0) > 0.03:
        rv3d.view_camera_zoom = new_zoom
    if abs(err_x) > 2.5 or abs(err_y) > 2.5:
        rv3d.view_camera_offset = (
            max(-2.0, min(2.0, ox - err_x / denom_x)),
            max(-2.0, min(2.0, oy - err_y / denom_y)),
        )
        _FIT_STATE["pending_steps"] -= 1
    else:
        _FIT_STATE["pending_steps"] = 0


# ---------------------------------------------------------------------------
# AE 2025 Smooth Cursor-Centered & Scrubby Viewport Zoom Helpers
# ---------------------------------------------------------------------------

_SCRUB_ZOOM_HUD: dict = {"active": False, "x": 0.0, "y": 0.0, "pct": 100}


def camera_zoom_to_factor(z: float) -> float:
    """Convert Blender view_camera_zoom value to linear magnification factor."""
    return max(0.05, ((math.sqrt(2.0) + float(z) / 50.0) ** 2) * 0.25)


def factor_to_camera_zoom(fac: float) -> float:
    """Convert linear magnification factor back to Blender view_camera_zoom."""
    z = (2.0 * math.sqrt(max(0.05, float(fac))) - math.sqrt(2.0)) * 50.0
    return max(-30.0, min(600.0, z))


def get_viewport_zoom_percent(rv3d) -> int:
    """Return continuous AE-style viewport magnification percentage (view_camera_zoom 0.0 == 100%)."""
    if rv3d is None or not hasattr(rv3d, "view_camera_zoom"):
        return 100
    cur_fac = camera_zoom_to_factor(float(rv3d.view_camera_zoom))
    base_fac = camera_zoom_to_factor(0.0)  # 0.5
    return max(10, min(6400, int(round((cur_fac / base_fac) * 100.0))))


def zoom_camera_at_point(
    rv3d,
    region,
    anchor_x: float,
    anchor_y: float,
    scale_mul: float,
    base_zoom: float | None = None,
    base_offset: tuple[float, float] | None = None,
) -> int:
    """AE 2025 smooth multiplicative zoom keeping screen pixel `(anchor_x, anchor_y)` pinned motionless."""
    if rv3d is None or not hasattr(rv3d, "view_camera_zoom"):
        return 100
    z0 = float(rv3d.view_camera_zoom) if base_zoom is None else float(base_zoom)
    fac0 = camera_zoom_to_factor(z0)
    target_fac = max(0.08, min(40.0, fac0 * max(0.02, float(scale_mul))))
    z1 = factor_to_camera_zoom(target_fac)
    fac1 = camera_zoom_to_factor(z1)
    rv3d.view_camera_zoom = z1

    if hasattr(rv3d, "view_camera_offset") and region is not None:
        s = ae_studio_ui.get_ui_scale()
        lw = max(100.0, float(region.width) / s)
        lh = max(100.0, float(region.height) / s)
        if base_offset is not None:
            ox0, oy0 = float(base_offset[0]), float(base_offset[1])
        else:
            ox0, oy0 = float(rv3d.view_camera_offset[0]), float(rv3d.view_camera_offset[1])
        inv_diff = (1.0 / fac0) - (1.0 / fac1)
        ox1 = ox0 + ((float(anchor_x) - lw * 0.5) / (lw * 2.0)) * inv_diff
        oy1 = oy0 + ((float(anchor_y) - lh * 0.5) / (lh * 2.0)) * inv_diff
        rv3d.view_camera_offset = (
            max(-2.5, min(2.5, ox1)),
            max(-2.5, min(2.5, oy1)),
        )

    return get_viewport_zoom_percent(rv3d)


def _collect_layer_objects(layer) -> list:
    """Return the layer's primary object plus any visible ML_Char_* or stroke children."""
    obj = layer.object_ref
    if obj is None:
        return []
    objs = [obj]
    try:
        for ch in getattr(obj, "children", ()):
            if not getattr(ch, "hide_viewport", False):
                if ch.name.startswith("ML_Char_") or ch.name.startswith("ML_SVG_") or ch.name.endswith("_Stroke"):
                    objs.append(ch)
    except Exception:
        pass
    return objs


def _project_layer_bbox_2d(region, rv3d, layer, scene=None):
    """Project a layer's full visual bounding box (including Text Animator chars, Shape stroke, Pre-Comp & Adjustment) to logical coords."""
    obj = layer.object_ref
    if obj is None or region is None or rv3d is None:
        return None
    s = ae_studio_ui.get_ui_scale()
    pts = []
    if layer.layer_type == "ADJUSTMENT":
        # Prefer the live overlay card (MLG_<uid>_ADJ0) if present; otherwise project comp frustum quad in layer local space!
        overlay = None
        try:
            for ch in getattr(obj, "children", ()):
                if ch.get("ml_adjustment_overlay"):
                    overlay = ch
                    break
        except Exception:
            overlay = None
        if overlay is not None and getattr(overlay, "bound_box", None):
            for corner in overlay.bound_box:
                wco = overlay.matrix_world @ Vector(corner)
                p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
                if p2d is not None:
                    pts.append((float(p2d.x) / s, float(p2d.y) / s))
        else:
            sc = scene or getattr(bpy.context, "scene", None)
            from . import fx_extras
            fw, fh = fx_extras.frame_size(sc) if sc is not None else (7.1, 4.0)
            hw, hh = fw * 0.5, fh * 0.5
            for lx, ly in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
                wco = obj.matrix_world @ Vector((lx, ly, 0.0))
                p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
                if p2d is not None:
                    pts.append((float(p2d.x) / s, float(p2d.y) / s))
    elif layer.layer_type == "NULL":
        # After Effects-style Null square (~100px in 1080p comp space, transformed by layer scale/rotation)
        sc = scene or getattr(bpy.context, "scene", None)
        from . import fx_extras
        _fw, fh = fx_extras.frame_size(sc) if sc is not None else (7.1, 4.0)
        half = max(0.18, fh * 0.055)
        for lx, ly in ((-half, -half), (half, -half), (half, half), (-half, half)):
            wco = obj.matrix_world @ Vector((lx, ly, 0.0))
            p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
            if p2d is not None:
                pts.append((float(p2d.x) / s, float(p2d.y) / s))
        origin_2d = view3d_utils.location_3d_to_region_2d(region, rv3d, obj.matrix_world.translation)
        if origin_2d is None and not pts:
            return None
        ox = (float(origin_2d.x) / s) if origin_2d is not None else (sum(p[0] for p in pts) / len(pts))
        oy = (float(origin_2d.y) / s) if origin_2d is not None else (sum(p[1] for p in pts) / len(pts))
        if pts:
            x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
            y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        else:
            x0 = x1 = ox
            y0 = y1 = oy
        # Enforce a comfortable minimum 56x56px grab area so corner scale handles never block dragging
        if (x1 - x0) < 56.0:
            x0, x1 = ox - 28.0, ox + 28.0
        if (y1 - y0) < 56.0:
            y0, y1 = oy - 28.0, oy + 28.0
        return (x0, y0, x1, y1, ox, oy)
    elif layer.layer_type == "PRECOMP" and layer.precomp_scene is not None:
        child_ml = getattr(layer.precomp_scene, "motion_layers", None)
        if child_ml is not None:
            for cl in child_ml.layers:
                if not cl.visible or cl.object_ref is None or cl.layer_type in ("ADJUSTMENT", "REFLECTIVE_FLOOR"):
                    continue
                bb = getattr(cl.object_ref, "bound_box", None)
                if bb:
                    for corner in bb:
                        # Child local world point transformed through parent Pre-Comp instance matrix
                        wco = obj.matrix_world @ (cl.object_ref.matrix_world @ Vector(corner))
                        p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
                        if p2d is not None:
                            pts.append((float(p2d.x) / s, float(p2d.y) / s))
    else:
        for target in _collect_layer_objects(layer):
            bb = getattr(target, "bound_box", None)
            if bb:
                # Skip zero-sized empty font/SVG parents when child curves exist
                if target == obj and (
                    (layer.layer_type == "TEXT" and layer.text_animator.enabled)
                    or layer.layer_type == "SVG"
                ):
                    if len(_collect_layer_objects(layer)) > 1:
                        continue
                for corner in bb:
                    wco = target.matrix_world @ Vector(corner)
                    p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, wco)
                    if p2d is not None:
                        pts.append((float(p2d.x) / s, float(p2d.y) / s))
    if not pts:
        p2d = view3d_utils.location_3d_to_region_2d(region, rv3d, obj.matrix_world.translation)
        if p2d is None:
            return None
        px, py = float(p2d.x) / s, float(p2d.y) / s
        return (px - 28.0, py - 28.0, px + 28.0, py + 28.0, px, py)

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    origin_2d = view3d_utils.location_3d_to_region_2d(region, rv3d, obj.matrix_world.translation)
    ox = (float(origin_2d.x) / s) if origin_2d is not None else (min(xs) + max(xs)) * 0.5
    oy = (float(origin_2d.y) / s) if origin_2d is not None else (min(ys) + max(ys)) * 0.5
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    # Guard against degenerate 0x0 bound_boxes (e.g. EMPTY objects)
    if (x1 - x0) < 4.0 and (y1 - y0) < 4.0:
        return (ox - 28.0, oy - 28.0, ox + 28.0, oy + 28.0, ox, oy)
    return (x0, y0, x1, y1, ox, oy)


def _get_handle_specs(x0: float, y0: float, bw: float, bh: float) -> list[tuple[str, float, float]]:
    """Return all 8 resize handles as (kind, hx, hy)."""
    return [
        ("CORNER", x0, y0),
        ("CORNER", x0 + bw, y0),
        ("CORNER", x0 + bw, y0 + bh),
        ("CORNER", x0, y0 + bh),
        ("EDGE_Y", x0 + bw * 0.5, y0),
        ("EDGE_Y", x0 + bw * 0.5, y0 + bh),
        ("EDGE_X", x0, y0 + bh * 0.5),
        ("EDGE_X", x0 + bw, y0 + bh * 0.5),
    ]


def _screen_to_layer_local_point(scene, region, rv3d, layer, rx: float, ry: float) -> Vector | None:
    """Convert logical screen coordinates (rx, ry) to a 3D point on the layer's plane in layer-parent space."""
    if layer is None or layer.object_ref is None or region is None or rv3d is None:
        return None
    if not hasattr(view3d_utils, "region_2d_to_location_3d"):
        return None
    s = ae_studio_ui.get_ui_scale()
    try:
        ref_world = layer.object_ref.matrix_world.translation
        wpt = view3d_utils.region_2d_to_location_3d(region, rv3d, (rx * s, ry * s), ref_world)
        if wpt is None:
            return None
        if not layer.is_3d and layer.parent_object is None:
            rig = layer_manager.get_or_create_2d_rig(scene)
            if rig is not None:
                return rig.matrix_world.inverted() @ wpt
        elif layer.parent_object is not None:
            return layer.parent_object.matrix_world.inverted() @ wpt
        return wpt
    except Exception:
        return None


def _screen_to_new_layer_2d_pos(scene, region, rv3d, rx: float, ry: float, rects: ae_studio_ui.StudioRects) -> tuple[float, float]:
    """Convert a click in the viewer to exact 2D composition plane coordinates (x, y)."""
    s = ae_studio_ui.get_ui_scale()
    rig = layer_manager.get_or_create_2d_rig(scene)
    if rig is not None and hasattr(view3d_utils, "region_2d_to_location_3d"):
        try:
            wpt = view3d_utils.region_2d_to_location_3d(region, rv3d, (rx * s, ry * s), rig.matrix_world.translation)
            if wpt is not None:
                local = rig.matrix_world.inverted() @ wpt
                return (float(local.x), float(local.y))
        except Exception:
            pass
    vx, vy, vw, vh = rects.viewer
    return ((rx - (vx + vw * 0.5)) * 0.006, (ry - (vy + vh * 0.5)) * 0.006)


def draw_viewer_hud(context, region, rv3d, rects: ae_studio_ui.StudioRects, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    """Draw camera-locked Composition Frame, Safe Guides, Transform Handles, and Live Text Edit HUD."""
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers") or region is None or rv3d is None:
        return
    ml = scene.motion_layers
    vx, vy, vw, vh = rects.viewer

    quad = project_camera_frame_2d(scene, region, rv3d)
    if quad is not None and _FIT_STATE["pending_steps"] > 0:
        _step_auto_fit_camera(scene, region, rv3d, rects, quad)
        quad = project_camera_frame_2d(scene, region, rv3d)

    gpu.state.blend_set("ALPHA")

    # 0. Realtime RAM Preview GPU Frame Overlay (locked pixel-for-pixel to the active camera quad!)
    if quad is not None:
        from . import ram_cache
        ram_cache.draw_cached_frame_in_viewer(scene, quad, ui_scale=ae_studio_ui.get_ui_scale())

    # 1. Camera-Locked Composition Frame & Title/Action Safe Guides!
    if quad is not None:
        tl, tr, br, bl = quad
        # Crisp Composition Canvas outline locked to the real Blender camera!
        _draw_quad_outline(tl, tr, br, bl, COL_COMP_BORDER)

        if ml.show_safe_guides:
            # Action Safe (90% of actual camera frame)
            a_tl = _bilerp_quad(tl, tr, br, bl, 0.05, 0.95)
            a_tr = _bilerp_quad(tl, tr, br, bl, 0.95, 0.95)
            a_br = _bilerp_quad(tl, tr, br, bl, 0.95, 0.05)
            a_bl = _bilerp_quad(tl, tr, br, bl, 0.05, 0.05)
            _draw_quad_outline(a_tl, a_tr, a_br, a_bl, COL_GUIDE)

            # Title Safe (80% of actual camera frame)
            t_tl = _bilerp_quad(tl, tr, br, bl, 0.10, 0.90)
            t_tr = _bilerp_quad(tl, tr, br, bl, 0.90, 0.90)
            t_br = _bilerp_quad(tl, tr, br, bl, 0.90, 0.10)
            t_bl = _bilerp_quad(tl, tr, br, bl, 0.10, 0.10)
            _draw_quad_outline(t_tl, t_tr, t_br, t_bl, COL_GUIDE_INNER)

            # Center Crosshair locked to camera center
            c_mid = _bilerp_quad(tl, tr, br, bl, 0.5, 0.5)
            c_l = _bilerp_quad(tl, tr, br, bl, 0.47, 0.5)
            c_r = _bilerp_quad(tl, tr, br, bl, 0.53, 0.5)
            c_b = _bilerp_quad(tl, tr, br, bl, 0.5, 0.46)
            c_t = _bilerp_quad(tl, tr, br, bl, 0.5, 0.54)
            draw_line(c_l[0], c_l[1], c_r[0], c_r[1], COL_GUIDE)
            draw_line(c_b[0], c_b[1], c_t[0], c_t[1], COL_GUIDE)

            # Subtle rule-of-thirds / center edge ticks on camera border
            for u in (0.5,):
                p_top = _bilerp_quad(tl, tr, br, bl, u, 1.0)
                p_top_in = _bilerp_quad(tl, tr, br, bl, u, 0.97)
                p_bot = _bilerp_quad(tl, tr, br, bl, u, 0.0)
                p_bot_in = _bilerp_quad(tl, tr, br, bl, u, 0.03)
                draw_line(p_top[0], p_top[1], p_top_in[0], p_top_in[1], COL_GUIDE)
                draw_line(p_bot[0], p_bot[1], p_bot_in[0], p_bot_in[1], COL_GUIDE)
            for v in (0.5,):
                p_lft = _bilerp_quad(tl, tr, br, bl, 0.0, v)
                p_lft_in = _bilerp_quad(tl, tr, br, bl, 0.02, v)
                p_rgt = _bilerp_quad(tl, tr, br, bl, 1.0, v)
                p_rgt_in = _bilerp_quad(tl, tr, br, bl, 0.98, v)
                draw_line(p_lft[0], p_lft[1], p_lft_in[0], p_lft_in[1], COL_GUIDE)
                draw_line(p_rgt[0], p_rgt[1], p_rgt_in[0], p_rgt_in[1], COL_GUIDE)

    # 1b. Draw visible After Effects-style Null Object gizmos so Nulls are always easy to see & grab
    if ml.show_viewer_hud:
        from .properties import LABEL_COLOR_RGBA
        for idx_n, nl in enumerate(ml.layers):
            if nl.layer_type != "NULL" or not nl.visible or nl.object_ref is None:
                continue
            nbbox = _project_layer_bbox_2d(region, rv3d, nl, scene=scene)
            if nbbox is None:
                continue
            nx0, ny0, nx1, ny1, nox, noy = nbbox
            nbw, nbh = max(24.0, nx1 - nx0), max(24.0, ny1 - ny0)
            is_act_null = (idx_n == ml.active_layer_index)
            ncol = LABEL_COLOR_RGBA.get(nl.label_color, (0.95, 0.42, 0.22, 1.0))
            alpha_fill = 0.14 if is_act_null else 0.06
            alpha_line = 0.95 if is_act_null else 0.62
            draw_rect(nx0, ny0, nbw, nbh, (ncol[0], ncol[1], ncol[2], alpha_fill))
            draw_rect_outline(nx0, ny0, nbw, nbh, (ncol[0], ncol[1], ncol[2], alpha_line))
            # Center crosshair + small corner anchor dot
            draw_line(nox - 7.0, noy, nox + 7.0, noy, (ncol[0], ncol[1], ncol[2], alpha_line))
            draw_line(nox, noy - 7.0, nox, noy + 7.0, (ncol[0], ncol[1], ncol[2], alpha_line))
            if not is_act_null:
                draw_text(nx0 + 4.0, ny0 + 3.0, nl.name[:16], size=8, color=(ncol[0], ncol[1], ncol[2], 0.85))

    # 2. Active Layer Transform Handles & Live Inline Text Edit Overlay
    te = ui_state.text_edit if ui_state is not None else None
    if ml.show_viewer_hud or te is not None:
        layer = layer_manager.get_active_layer(scene)
        if layer is not None and layer.visible and layer.object_ref is not None and layer.layer_type != "REFLECTIVE_FLOOR":
            bbox = _project_layer_bbox_2d(region, rv3d, layer, scene=scene)
            if bbox is not None:
                x0, y0, x1, y1, ox, oy = bbox
                bw = max(18.0, x1 - x0)
                bh = max(18.0, y1 - y0)

                is_text_editing = (te is not None and te.get("layer_index") == ml.active_layer_index)
                is_adj = (layer.layer_type == "ADJUSTMENT")
                from .properties import LABEL_COLOR_RGBA
                lbl_col = LABEL_COLOR_RGBA.get(layer.label_color, COL_BOUNDS)
                box_col = COL_TEXT_EDIT if is_text_editing else ((0.76, 0.56, 1.0, 0.92) if is_adj else lbl_col)

                # Bounding box
                draw_rect_outline(x0, y0, bw, bh, box_col)

                if is_text_editing:
                    # Live After Effects-style inline text editing bar right above the text!
                    cur_txt = layer.text_body or ""
                    caret = min(len(cur_txt), max(0, int(te.get("cursor", len(cur_txt)))))
                    blink = "|" if int(time.monotonic() * 2) % 2 == 0 else " "
                    disp_line = (cur_txt[:caret] + blink + cur_txt[caret:]).replace("\n", " / ")
                    bar_w = min(vw - 24.0, max(240.0, len(disp_line) * 7.2 + 28.0))
                    bar_x = max(vx + 8.0, min(vx + vw - bar_w - 8.0, x0))
                    bar_y = min(vy + vh - 46.0, y0 + bh + 10.0)
                    draw_rounded_rect(bar_x + 2, bar_y - 2, bar_w, 38.0, 5.0, (0.0, 0.0, 0.0, 0.45))
                    draw_rounded_rect(bar_x, bar_y, bar_w, 38.0, 5.0, (0.07, 0.085, 0.12, 0.96))
                    draw_rounded_rect_outline(bar_x, bar_y, bar_w, 38.0, 5.0, COL_TEXT_EDIT)
                    draw_text(bar_x + 8, bar_y + 21, disp_line[-52:], size=11, color=(1.0, 1.0, 1.0, 1.0))
                    draw_text(bar_x + 8, bar_y + 6, "LIVE TEXT EDIT · Enter: newline · Ctrl+Enter / Esc / Click outside: Done", size=8, color=AE_BLUE_TEXT)
                elif ml.show_viewer_hud:
                    # 4 Corner + 4 Midpoint Resize Handles with dark high-contrast rim
                    for _hkind, hx, hy in _get_handle_specs(x0, y0, bw, bh):
                        draw_rounded_rect(hx - HANDLE_R + 0.2, hy - HANDLE_R + 0.2, HANDLE_R * 2 - 0.4, HANDLE_R * 2 - 0.4, 1.5, box_col)
                        draw_rounded_rect_outline(hx - HANDLE_R + 0.2, hy - HANDLE_R + 0.2, HANDLE_R * 2 - 0.4, HANDLE_R * 2 - 0.4, 1.5, (0.04, 0.05, 0.07, 0.95))

                    # Top Rotation Stem & Circular Knob
                    rcx = x0 + bw * 0.5
                    rcy = y0 + bh + 20.0
                    draw_line(rcx, y0 + bh, rcx, rcy - 4.0, box_col)
                    draw_circle(rcx, rcy, 4.6, (0.04, 0.05, 0.07, 0.92), segments=14)
                    draw_circle(rcx, rcy, 3.6, box_col, segments=14)
                    draw_circle(rcx, rcy, 1.4, (1.0, 1.0, 1.0, 0.95), segments=8)

                    # Authentic Circular Anchor Point Crosshair with dark contrast halo
                    anc_halo = (0.04, 0.05, 0.07, 0.78)
                    anc_col = (0.96, 0.98, 1.0, 0.96)
                    draw_circle_outline(ox, oy, 5.5, anc_halo, segments=16)
                    draw_circle_outline(ox, oy, 4.5, anc_col, segments=16)
                    draw_line(ox - 9.0, oy, ox - 4.5, oy, anc_col)
                    draw_line(ox + 4.5, oy, ox + 9.0, oy, anc_col)
                    draw_line(ox, oy - 9.0, ox, oy - 4.5, anc_col)
                    draw_line(ox, oy + 4.5, ox, oy + 9.0, anc_col)
                    draw_circle(ox, oy, 1.3, box_col, segments=8)

                    tag = f"{layer.name}  [{'3D' if layer.is_3d else '2D'}]"
                    if layer.layer_type == "TEXT":
                        tag += "  • Double-click to edit"
                    elif layer.layer_type == "PRECOMP":
                        tag += "  • Double-click to open"
                    elif is_adj:
                        tag += "  • Adjustment Layer"
                    tag_w = max(72.0, len(tag) * 5.6 + 14.0)
                    tag_y = y0 + bh + 6.0
                    draw_rounded_rect(x0, tag_y - 2.0, tag_w, 16.0, 3.0, (0.06, 0.07, 0.09, 0.84))
                    draw_rounded_rect_outline(x0, tag_y - 2.0, tag_w, 16.0, 3.0, (box_col[0], box_col[1], box_col[2], 0.55))
                    draw_text(x0 + 6.0, tag_y + 2.0, tag, size=8, color=(0.94, 0.96, 0.99, 1.0))

                # 3. Animated Mask Outlines, Feather Preview & Draggable Handles
                if ml.show_viewer_hud and not is_text_editing and getattr(layer, "masks", None) and len(layer.masks) > 0:
                    _draw_layer_masks_overlay(scene, layer, bbox, quad)

                # 4. Live Pen Tool (G) click-by-click path preview & closing ring
                if _PEN_DRAW_STATE.get("active") and _PEN_DRAW_STATE.get("layer_uid") == layer.uid:
                    _draw_pen_preview_overlay(layer, bbox, quad)

    # 5. AE 2025 Scrubby Zoom anchor crosshair & live magnification % badge
    if _SCRUB_ZOOM_HUD.get("active"):
        zx = float(_SCRUB_ZOOM_HUD.get("x", 0.0))
        zy = float(_SCRUB_ZOOM_HUD.get("y", 0.0))
        zpct = int(_SCRUB_ZOOM_HUD.get("pct", 100))
        zcol = (0.30, 0.68, 1.0, 0.95)
        draw_circle_outline(zx, zy, 8.0, zcol, segments=18)
        draw_line(zx - 12.0, zy, zx - 4.0, zy, zcol)
        draw_line(zx + 4.0, zy, zx + 12.0, zy, zcol)
        draw_line(zx, zy - 12.0, zx, zy - 4.0, zcol)
        draw_line(zx, zy + 4.0, zx, zy + 12.0, zcol)
        lbl = f"{zpct}%"
        bw = max(42.0, len(lbl) * 6.5 + 14.0)
        bx = zx + 14.0
        by = zy + 10.0
        draw_rounded_rect(bx, by, bw, 18.0, 4.0, (0.06, 0.07, 0.09, 0.92))
        draw_rounded_rect_outline(bx, by, bw, 18.0, 4.0, zcol)
        draw_text(bx + 7.0, by + 4.0, lbl, size=9, color=(0.94, 0.97, 1.0, 1.0))

    # 3b. Grease Pencil Paint live stroke preview & Brush / Eraser cursor ring!
    if _GP_PAINT_STATE.get("active") and len(_GP_PAINT_STATE.get("points_screen") or []) >= 2:
        pts_s = _GP_PAINT_STATE["points_screen"]
        pcol = _GP_PAINT_STATE.get("color", (1.0, 0.35, 0.20, 0.95))
        for i in range(len(pts_s) - 1):
            draw_line(pts_s[i][0], pts_s[i][1], pts_s[i + 1][0], pts_s[i + 1][1], pcol)
    if ui_state is not None and ml.active_tool in ("BRUSH", "ERASER") and ui_state.floating_menu is None:
        hx, hy = float(ui_state.hover_x), float(ui_state.hover_y)
        vx, vy, vw, vh = rects.viewer
        if vx <= hx <= vx + vw and vy <= hy <= vy + vh:
            is_er = (ml.active_tool == "ERASER")
            world_r = float(getattr(ml, "gp_eraser_size", 0.28) if is_er else getattr(ml, "gp_brush_size", 0.10))
            px_scale = (quad[0][1] - quad[3][1]) / 10.0 if quad is not None else 40.0
            ring_r = max(5.0, min(140.0, abs(world_r * px_scale)))
            if is_er:
                ring_col = (1.0, 0.38, 0.36, 0.92)
            else:
                bc = getattr(ml, "gp_brush_color", (1.0, 0.35, 0.20, 1.0))
                ring_col = (float(bc[0]), float(bc[1]), float(bc[2]), 0.92)
            draw_circle_outline(hx, hy, ring_r, ring_col, segments=24)
            draw_circle_outline(hx, hy, ring_r + 1.0, (0.04, 0.05, 0.07, 0.72), segments=24)
            if not is_er:
                soft_pct = max(0.0, min(100.0, float(getattr(ml, "gp_brush_softness", 0.0))))
                if soft_pct > 1.0 and ring_r >= 7.0:
                    inner_r = max(2.0, ring_r * (1.0 - 0.85 * (soft_pct / 100.0)))
                    draw_circle_outline(hx, hy, inner_r, (ring_col[0], ring_col[1], ring_col[2], 0.45), segments=20)

    gpu.state.blend_set("NONE")


_PEN_DRAW_STATE = {}
_GP_PAINT_STATE = {"active": False, "points_screen": [], "points_local": [], "color": (1.0, 0.35, 0.20, 1.0)}


def clear_pen_draw_state() -> None:
    _PEN_DRAW_STATE.clear()
    _GP_PAINT_STATE["active"] = False
    _GP_PAINT_STATE["points_screen"] = []
    _GP_PAINT_STATE["points_local"] = []
    _SCRUB_ZOOM_HUD["active"] = False


def _draw_pen_preview_overlay(layer, bbox, quad) -> None:
    """Draw the in-progress Pen Tool polyline, vertex squares, rubber-band segment, and close-path ring."""
    pts = _PEN_DRAW_STATE.get("points") or []
    if not pts:
        return
    col = (1.0, 0.82, 0.22, 0.96)
    col_rubber = (1.0, 0.90, 0.45, 0.72)
    screen_pts = [_mask_uv_to_screen(layer, bbox, quad, p[0], p[1]) for p in pts]

    for i in range(len(screen_pts) - 1):
        draw_line(screen_pts[i][0], screen_pts[i][1], screen_pts[i + 1][0], screen_pts[i + 1][1], col)

    huv = _PEN_DRAW_STATE.get("hover_uv")
    hover_close = bool(_PEN_DRAW_STATE.get("hover_close"))
    if huv is not None:
        hx, hy = _mask_uv_to_screen(layer, bbox, quad, huv[0], huv[1])
        lx, ly = screen_pts[-1]
        if hover_close and len(screen_pts) >= 3:
            fx, fy = screen_pts[0]
            draw_line(lx, ly, fx, fy, (0.35, 0.95, 0.55, 0.95))
            draw_circle_outline(fx, fy, 8.0, (0.35, 0.95, 0.55, 0.98), segments=18)
        else:
            draw_line(lx, ly, hx, hy, col_rubber)

    for idx_p, (px, py) in enumerate(screen_pts):
        r = 4.2 if idx_p == 0 else 3.4
        fill = (0.35, 0.95, 0.55, 1.0) if (idx_p == 0 and hover_close) else col
        draw_rounded_rect(px - r, py - r, r * 2.0, r * 2.0, 1.2, fill)
        draw_rounded_rect_outline(px - r, py - r, r * 2.0, r * 2.0, 1.2, (0.04, 0.05, 0.07, 0.95))


def _mask_uv_to_screen(layer, bbox, quad, u: float, v: float) -> tuple[float, float]:
    """Map normalized mask UV (0..1, 0..1) into logical viewport coordinates."""
    if layer.layer_type == "ADJUSTMENT" and quad is not None:
        return _bilerp_quad(quad[0], quad[1], quad[2], quad[3], u, v)
    x0, y0, x1, y1, _ox, _oy = bbox
    return (x0 + (x1 - x0) * u, y0 + (y1 - y0) * v)


def _screen_to_mask_uv(layer, bbox, quad, rx: float, ry: float) -> tuple[float, float]:
    """Convert logical viewport coordinates into normalized mask UV (0..1, 0..1)."""
    if layer.layer_type == "ADJUSTMENT" and quad is not None:
        tl, tr, br, bl = quad
        xs = (tl[0], tr[0], br[0], bl[0])
        ys = (tl[1], tr[1], br[1], bl[1])
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
    else:
        x0, y0, x1, y1, _ox, _oy = bbox
    w = max(12.0, x1 - x0)
    h = max(12.0, y1 - y0)
    return ((rx - x0) / w, (ry - y0) / h)


def _draw_layer_masks_overlay(scene, layer, bbox, quad) -> None:
    """Draw AE-style colored vector mask paths, feather preview, and draggable handles."""
    from . import masks_engine
    cur_f = float(scene.frame_current)
    act_mi = int(getattr(layer, "active_mask_index", 0))

    for m_idx, m in enumerate(layer.masks):
        pts = masks_engine.get_mask_outline_points(m, frame=cur_f, segments=44)
        if len(pts) < 3:
            continue
        mc = tuple(m.color)
        alpha = 0.95 if (m.enabled and m.mode != "NONE") else 0.40
        col = (mc[0], mc[1], mc[2], alpha)
        s_pts = [_mask_uv_to_screen(layer, bbox, quad, u, v) for u, v in pts]
        n = len(s_pts)
        for i in range(n):
            p0 = s_pts[i]
            p1 = s_pts[(i + 1) % n]
            draw_line(p0[0], p0[1], p1[0], p1[1], col)

        # Feather preview outline when feather > 0
        if float(m.feather) > 0.004 and m.enabled:
            fcol = (mc[0], mc[1], mc[2], 0.35)
            cu = sum(p[0] for p in pts) / n
            cv = sum(p[1] for p in pts) / n
            f_pts = []
            for u, v in pts:
                du, dv = u - cu, v - cv
                dl = math.hypot(du, dv)
                if dl > 1e-5:
                    f_pts.append(_mask_uv_to_screen(layer, bbox, quad, u + (du / dl) * float(m.feather), v + (dv / dl) * float(m.feather)))
                else:
                    f_pts.append(_mask_uv_to_screen(layer, bbox, quad, u, v))
            for i in range(0, n, 2):
                p0 = f_pts[i]
                p1 = f_pts[(i + 1) % n]
                draw_line(p0[0], p0[1], p1[0], p1[1], fcol)

        # Active mask gets draggable vertex/corner handles + center crosshair + badge
        if m_idx == act_mi:
            handles = masks_engine.get_mask_handles(m, frame=cur_f)
            for h in handles:
                hx, hy = _mask_uv_to_screen(layer, bbox, quad, h["u"], h["v"])
                if h["kind"] == "CENTER":
                    draw_line(hx - 6, hy, hx + 6, hy, col)
                    draw_line(hx, hy - 6, hx, hy + 6, col)
                    draw_rect_outline(hx - 3.5, hy - 3.5, 7.0, 7.0, col)
                else:
                    hr = 4.0 if h["kind"] == "VERTEX" else 3.5
                    draw_rect(hx - hr, hy - hr, hr * 2.0, hr * 2.0, col)
                    draw_rect_outline(hx - hr, hy - hr, hr * 2.0, hr * 2.0, (0.06, 0.06, 0.08, 0.95))
            # Mask label badge near top-left of mask
            mx_min = min(p[0] for p in s_pts)
            my_max = max(p[1] for p in s_pts)
            inv_tag = " · Inv" if m.inverted else ""
            draw_text(mx_min + 2, my_max + 5, f"{m.name} ({masks_engine.MASK_MODE_SHORT.get(m.mode, m.mode)}{inv_tag})", size=8, color=col)



def _screen_to_gp_local(scene, layer, region, rv3d, rx: float, ry: float, rects) -> tuple[float, float]:
    """Convert logical screen coordinates into a GREASE_PENCIL layer's 2D local space."""
    wx, wy = _screen_to_new_layer_2d_pos(scene, region, rv3d, rx, ry, rects)
    pos = getattr(layer, "position", (0.0, 0.0, 0.0))
    scl = getattr(layer, "scale", (100.0, 100.0, 100.0))
    rot_z = math.radians(float(getattr(layer, "rotation_z", 0.0)))
    dx = wx - float(pos[0])
    dy = wy - float(pos[1])
    c = math.cos(-rot_z)
    s = math.sin(-rot_z)
    rx1 = dx * c - dy * s
    ry1 = dx * s + dy * c
    sx = float(scl[0]) / 100.0
    sy = float(scl[1]) / 100.0
    if abs(sx) < 1e-4:
        sx = 1.0
    if abs(sy) < 1e-4:
        sy = 1.0
    return (rx1 / sx, ry1 / sy)


def handle_viewer_event(context, event, rx: float, ry: float, region, rv3d, rects: ae_studio_ui.StudioRects, viewer_state: dict, ui_state: ae_studio_ui.StudioUIState) -> bool:
    """Handle direct manipulation in the Viewer: zoom/pan, pick any layer, 1:1 move, 8-handle scale, rotate, Type/Shape/Brush/Eraser, double-click live text edit."""
    if getattr(event, "type", "").startswith("TIMER"):
        return False
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers") or region is None or rv3d is None:
        return False
    ml = scene.motion_layers

    # Continue active drag even if cursor leaves viewer bounds
    mode = viewer_state.get("mode")
    layer = layer_manager.get_active_layer(scene)
    if mode == "GP_BRUSH":
        from . import gp_paint
        if layer is None or layer.layer_type != "GREASE_PENCIL":
            _GP_PAINT_STATE["active"] = False
            viewer_state.clear()
            return False
        if event.type == "MOUSEMOVE":
            lx, ly = _screen_to_gp_local(scene, layer, region, rv3d, rx, ry, rects)
            _GP_PAINT_STATE["points_screen"].append((rx, ry))
            _GP_PAINT_STATE["points_local"].append((lx, ly))
            return True
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            pts_l = list(_GP_PAINT_STATE.get("points_local") or [])
            _GP_PAINT_STATE["active"] = False
            _GP_PAINT_STATE["points_screen"] = []
            _GP_PAINT_STATE["points_local"] = []
            viewer_state.clear()
            if pts_l:
                br_r = float(getattr(ml, "gp_brush_size", 0.10))
                br_c = tuple(getattr(ml, "gp_brush_color", (1.0, 0.35, 0.20, 1.0)))
                br_op = float(getattr(ml, "gp_brush_opacity", 100.0)) / 100.0
                br_sm = int(getattr(ml, "gp_brush_smoothing", 2))
                br_soft = float(getattr(ml, "gp_brush_softness", 0.0)) / 100.0
                br_taper = float(getattr(ml, "gp_brush_taper", 0.0)) / 100.0
                gp_paint.append_stroke(
                    scene, layer, pts_l,
                    radius=br_r, color=br_c, opacity=br_op, smoothing=br_sm,
                    softness=br_soft, taper=br_taper,
                )
                if ui_state is not None:
                    cnt = len(gp_paint.load_strokes(layer))
                    ui_state.set_status(f"Painted stroke #{cnt} on '{layer.name}' — animate Write-On or Use as Mask in Properties")
            return True
        return True

    if mode == "GP_ERASER":
        from . import gp_paint
        if layer is None or layer.layer_type != "GREASE_PENCIL":
            viewer_state.clear()
            return False
        if event.type == "MOUSEMOVE":
            lx, ly = _screen_to_gp_local(scene, layer, region, rv3d, rx, ry, rects)
            er_r = float(getattr(ml, "gp_eraser_size", 0.28))
            gp_paint.erase_at_local(scene, layer, lx, ly, erase_radius=er_r)
            return True
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            viewer_state.clear()
            if ui_state is not None:
                ui_state.set_status(f"Erased strokes on '{layer.name}'")
            return True
        return True

    if mode == "PEN_DRAW":
        from . import masks_engine

        pts = _PEN_DRAW_STATE.get("points", [])
        bbox_p = viewer_state.get("bbox")
        quad_p = viewer_state.get("quad")
        if layer is None or layer.locked or bbox_p is None or _PEN_DRAW_STATE.get("layer_uid") != layer.uid:
            clear_pen_draw_state()
            viewer_state.clear()
            return False

        def _commit_pen():
            if len(pts) >= 3:
                m = masks_engine.add_mask(scene, layer, shape_type="CUSTOM")
                masks_engine.set_path_points(m, [list(p) for p in pts])
                masks_engine.sync_layer_masks_live(scene, layer)
                layer_manager.push_undo_step("Draw Pen Mask")
                if ui_state is not None:
                    ui_state.set_status(f"Created freeform '{m.name}' ({len(pts)} pts) on '{layer.name}' — press M in Timeline to animate")
            elif ui_state is not None:
                ui_state.set_status("Pen Tool cancelled (need at least 3 points)")
            clear_pen_draw_state()
            viewer_state.clear()

        if event.type == "MOUSEMOVE":
            u1, v1 = _screen_to_mask_uv(layer, bbox_p, quad_p, rx, ry)
            _PEN_DRAW_STATE["hover_uv"] = (u1, v1)
            if len(pts) >= 3:
                fx, fy = _mask_uv_to_screen(layer, bbox_p, quad_p, pts[0][0], pts[0][1])
                _PEN_DRAW_STATE["hover_close"] = (math.hypot(rx - fx, ry - fy) <= 13.0)
            else:
                _PEN_DRAW_STATE["hover_close"] = False
            return True

        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            return True

        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            vx_p, vy_p, vw_p, vh_p = rects.viewer
            if not (vx_p <= rx <= vx_p + vw_p and vy_p <= ry <= vy_p + vh_p):
                # User clicked outside the viewer (e.g. switched tools) — commit if >= 3 pts, else cancel, and pass click through
                _commit_pen()
                return False
            if len(pts) >= 3:
                fx, fy = _mask_uv_to_screen(layer, bbox_p, quad_p, pts[0][0], pts[0][1])
                if math.hypot(rx - fx, ry - fy) <= 13.0:
                    _commit_pen()
                    return True
            u1, v1 = _screen_to_mask_uv(layer, bbox_p, quad_p, rx, ry)
            if pts:
                lx, ly = _mask_uv_to_screen(layer, bbox_p, quad_p, pts[-1][0], pts[-1][1])
                if math.hypot(rx - lx, ry - ly) <= 4.0:
                    if len(pts) >= 3:
                        _commit_pen()
                    return True
            pts.append([u1, v1])
            _PEN_DRAW_STATE["hover_uv"] = (u1, v1)
            if ui_state is not None:
                hint = "click 1st point / Enter / Right-Click to close" if len(pts) >= 3 else "click to add more points"
                ui_state.set_status(f"Pen Tool: {len(pts)} pts — {hint} (Backspace undo, Esc cancel)")
            return True

        if event.type in ("RIGHTMOUSE", "RET", "NUMPAD_ENTER") and event.value == "PRESS":
            _commit_pen()
            return True

        if event.type == "BACK_SPACE" and event.value == "PRESS":
            if pts:
                pts.pop()
            if not pts:
                clear_pen_draw_state()
                viewer_state.clear()
                if ui_state is not None:
                    ui_state.set_status("Pen Tool cancelled")
            elif ui_state is not None:
                ui_state.set_status(f"Pen Tool: {len(pts)} pts (Backspace undo, Esc cancel)")
            return True

        if event.type == "ESC" and event.value == "PRESS":
            clear_pen_draw_state()
            viewer_state.clear()
            if ui_state is not None:
                ui_state.set_status("Pen Tool cancelled")
            return True

        return False

    if mode:
        if event.type in ("LEFTMOUSE", "MIDDLEMOUSE") and event.value == "RELEASE":
            if mode in ("MOVE", "SCALE", "ROTATE") and viewer_state.get("moved") and layer is not None:
                idx = ml.active_layer_index
                prop_map = {"MOVE": "position", "SCALE": "scale", "ROTATE": "rotation"}
                pname = prop_map.get(mode)
                if pname and animation.has_property_keyframes(scene, idx, pname):
                    animation.insert_layer_keyframe(scene, idx, pname, scene.frame_current)
            elif mode in ("MASK_MOVE", "MASK_RESIZE", "MASK_VERTEX") and viewer_state.get("moved") and layer is not None:
                from . import masks_engine
                idx = ml.active_layer_index
                mi = viewer_state.get("mask_index", -1)
                if 0 <= mi < len(layer.masks):
                    m = layer.masks[mi]
                    if m.shape_type == "CUSTOM":
                        sub_p = animation.mask_prop_subpath(mi, "path_key_value")
                        if animation.has_property_keyframes(scene, idx, sub_p) or bool(m.path_keyframes_json):
                            masks_engine.set_path_keyframe(scene, idx, mi, scene.frame_current)
                            if ui_state is not None:
                                ui_state.set_status(f"Keyframed '{m.name}' Mask Path at frame {scene.frame_current}")
                    else:
                        pname = "position" if mode == "MASK_MOVE" else "size"
                        sub = animation.mask_prop_subpath(mi, pname)
                        if animation.has_property_keyframes(scene, idx, sub):
                            animation.insert_layer_keyframe(scene, idx, sub, scene.frame_current)
            elif mode == "MASK_DRAW" and layer is not None:
                if ui_state is not None:
                    mi = viewer_state.get("mask_index", -1)
                    if 0 <= mi < len(layer.masks):
                        ui_state.set_status(f"Created '{layer.masks[mi].name}' on '{layer.name}' (press M in Timeline to animate)")
            elif mode == "CAM_SCRUB_ZOOM":
                _SCRUB_ZOOM_HUD["active"] = False
                if not viewer_state.get("moved"):
                    # Single-click without drag: smooth cursor-centered zoom in (or Alt+Click zoom out)
                    mul = (1.0 / 1.35) if viewer_state.get("alt_out") else 1.35
                    pct = zoom_camera_at_point(
                        rv3d, region, viewer_state["start_mx"], viewer_state["start_my"], mul,
                    )
                    if ui_state is not None:
                        ui_state.set_status(f"Viewer Zoom: {pct}%")
            viewer_state.clear()
            return True

        if event.type == "MOUSEMOVE":
            dx = rx - viewer_state["start_mx"]
            dy = ry - viewer_state["start_my"]
            if mode == "CAM_SCRUB_ZOOM":
                if not viewer_state.get("moved") and math.hypot(dx, dy) > 2.5:
                    viewer_state["moved"] = True
                if viewer_state.get("moved"):
                    # AE 2025 Scrubby Zoom: drag right/up zooms in smoothly, left/down zooms out, pinned to click point
                    scale_mul = math.exp((dx - dy * 0.35) * 0.008)
                    pct = zoom_camera_at_point(
                        rv3d,
                        region,
                        viewer_state["start_mx"],
                        viewer_state["start_my"],
                        scale_mul,
                        base_zoom=viewer_state["orig_zoom"],
                        base_offset=viewer_state["orig_cam_off"],
                    )
                    _SCRUB_ZOOM_HUD.update({
                        "active": True,
                        "x": viewer_state["start_mx"],
                        "y": viewer_state["start_my"],
                        "pct": pct,
                    })
                    if ui_state is not None:
                        ui_state.set_status(f"Scrubby Zoom: {pct}%")
                return True
            if mode == "CAM_PAN":
                if hasattr(rv3d, "view_camera_offset"):
                    s = ae_studio_ui.get_ui_scale()
                    lw = max(100.0, region.width / s)
                    lh = max(100.0, region.height / s)
                    cur_zoom = float(getattr(rv3d, "view_camera_zoom", 0.0))
                    cur_fac = max(0.08, ((math.sqrt(2.0) + cur_zoom / 50.0) ** 2) * 0.25)
                    ox0, oy0 = viewer_state["orig_cam_off"]
                    rv3d.view_camera_offset = (
                        max(-2.5, min(2.5, ox0 - dx / (lw * 2.0 * cur_fac))),
                        max(-2.5, min(2.5, oy0 - dy / (lh * 2.0 * cur_fac))),
                    )
                return True

            if layer is None or layer.locked:
                return True

            if not viewer_state.get("moved"):
                if math.hypot(dx, dy) <= 2.0:
                    return True
                viewer_state["moved"] = True

            if mode in ("MASK_DRAW", "MASK_MOVE", "MASK_RESIZE", "MASK_VERTEX"):
                from . import masks_engine, properties
                mi = viewer_state.get("mask_index", -1)
                if not (0 <= mi < len(layer.masks)):
                    return True
                m = layer.masks[mi]
                bbox = viewer_state.get("bbox")
                quad = viewer_state.get("quad")
                if bbox is None:
                    return True
                u1, v1 = _screen_to_mask_uv(layer, bbox, quad, rx, ry)
                u0, v0 = viewer_state["start_uv"]
                du, dv = u1 - u0, v1 - v0

                prev_g = properties.begin_sync_guard()
                try:
                    edited_custom_pts = None
                    if mode == "MASK_DRAW":
                        cx = (u0 + u1) * 0.5
                        cy = (v0 + v1) * 0.5
                        mw = max(0.03, abs(u1 - u0))
                        mh = max(0.03, abs(v1 - v0))
                        if m.shape_type == "CUSTOM":
                            edited_custom_pts = masks_engine.default_rect_points(cx, cy, mw, mh)
                            masks_engine.set_path_points(m, edited_custom_pts)
                        else:
                            m.position = (cx, cy)
                            m.size = (mw, mh)
                    elif mode == "MASK_MOVE":
                        if m.shape_type == "CUSTOM":
                            orig_pts = viewer_state["orig_pts"]
                            edited_custom_pts = [[p[0] + du, p[1] + dv] for p in orig_pts]
                            masks_engine.set_path_points(m, edited_custom_pts)
                        else:
                            opx, opy = viewer_state["orig_mpos"]
                            m.position = (opx + du, opy + dv)
                    elif mode == "MASK_RESIZE":
                        cx, cy = float(m.position[0]), float(m.position[1])
                        hk = viewer_state.get("handle_kind", "CORNER")
                        ow, oh = viewer_state["orig_msize"]
                        # Un-rotate cursor delta into mask local frame
                        rad = math.radians(-float(m.rotation))
                        ca, sa = math.cos(rad), math.sin(rad)
                        lx = (u1 - cx) * ca - (v1 - cy) * sa
                        ly = (u1 - cx) * sa + (v1 - cy) * ca
                        if hk == "EDGE_X":
                            m.size = (max(0.02, abs(lx) * 2.0), oh)
                        elif hk == "EDGE_Y":
                            m.size = (ow, max(0.02, abs(ly) * 2.0))
                        else:
                            m.size = (max(0.02, abs(lx) * 2.0), max(0.02, abs(ly) * 2.0))
                    elif mode == "MASK_VERTEX":
                        v_idx = viewer_state.get("vertex_index", 0)
                        pts = [list(p) for p in viewer_state["orig_pts"]]
                        if 0 <= v_idx < len(pts):
                            pts[v_idx] = [u1, v1]
                            edited_custom_pts = pts
                            masks_engine.set_path_points(m, pts)

                    # CRITICAL: If Mask Path is animated, update the live pose at scene.frame_current in
                    # path_keyframes_json BEFORE sync_layer_masks_live runs, otherwise evaluate_layer_mask_paths
                    # would immediately overwrite path_json back to the old keyframe pose!
                    if edited_custom_pts is not None and m.shape_type == "CUSTOM":
                        sub_p = animation.mask_prop_subpath(mi, "path_key_value")
                        if bool(m.path_keyframes_json) or animation.has_property_keyframes(scene, ml.active_layer_index, sub_p):
                            kfs = masks_engine.parse_path_keyframes(m)
                            kfs[int(scene.frame_current)] = edited_custom_pts
                            masks_engine.save_path_keyframes(m, kfs)
                finally:
                    properties.end_sync_guard(prev_g)
                masks_engine.sync_layer_masks_live(scene, layer)
                return True

            if mode == "MOVE":
                ox, oy, oz = viewer_state["orig_pos"]
                start_pt = viewer_state.get("start_local")
                cur_pt = _screen_to_layer_local_point(scene, region, rv3d, layer, rx, ry) if start_pt is not None else None
                if start_pt is not None and cur_pt is not None:
                    dl = cur_pt - start_pt
                    if layer.is_3d:
                        layer.position = (ox + float(dl.x), oy + float(dl.y), oz + float(dl.z))
                    else:
                        layer.position = (ox + float(dl.x), oy + float(dl.y), oz)
                else:
                    sens = 0.0075
                    layer.position = (ox + dx * sens, oy + dy * sens, oz)
                layer_manager.sync_layer_transform_to_object(scene, layer)
            elif mode == "SCALE":
                cx, cy = viewer_state["center"]
                sx, sy, sz = viewer_state["orig_scale"]
                hkind = viewer_state.get("handle_kind", "CORNER")
                if hkind == "EDGE_X":
                    r0 = max(8.0, abs(viewer_state["start_mx"] - cx))
                    r1 = max(2.0, abs(rx - cx))
                    fx = max(0.02, r1 / r0)
                    layer.scale = (sx * fx, sy, sz)
                elif hkind == "EDGE_Y":
                    r0 = max(8.0, abs(viewer_state["start_my"] - cy))
                    r1 = max(2.0, abs(ry - cy))
                    fy = max(0.02, r1 / r0)
                    layer.scale = (sx, sy * fy, sz)
                else:
                    r0 = max(8.0, math.hypot(viewer_state["start_mx"] - cx, viewer_state["start_my"] - cy))
                    r1 = max(2.0, math.hypot(rx - cx, ry - cy))
                    factor = max(0.02, r1 / r0)
                    layer.scale = (sx * factor, sy * factor, sz * factor)
                layer_manager.sync_layer_transform_to_object(scene, layer)
            elif mode == "ANCHOR":
                ox, oy, oz = viewer_state["orig_pos"]
                ax0, ay0, az0 = viewer_state["orig_anchor"]
                start_pt = viewer_state.get("start_local")
                cur_pt = _screen_to_layer_local_point(scene, region, rv3d, layer, rx, ry) if start_pt is not None else None
                if start_pt is not None and cur_pt is not None:
                    dl = cur_pt - start_pt
                    ddx, ddy = float(dl.x), float(dl.y)
                else:
                    ddx, ddy = dx * 0.0075, dy * 0.0075
                # Shift anchor AND position together so layer stays visually pinned (exact AE Pan Behind!)
                layer.anchor_point = (ax0 + ddx, ay0 + ddy, az0)
                layer.position = (ox + ddx, oy + ddy, oz)
                layer_manager.sync_layer_transform_to_object(scene, layer)
            elif mode == "ROTATE":
                cx, cy = viewer_state["center"]
                a0 = math.atan2(viewer_state["start_my"] - cy, viewer_state["start_mx"] - cx)
                a1 = math.atan2(ry - cy, rx - cx)
                rx0, ry0, rz0 = viewer_state["orig_rot"]
                angle = rz0 + math.degrees(a1 - a0)
                if getattr(event, "shift", False):
                    angle = round(angle / 15.0) * 15.0
                layer.rotation = (rx0, ry0, angle)
                layer_manager.sync_layer_transform_to_object(scene, layer)
            return True
        return True

    # Only handle events inside the center Viewer canvas
    vx, vy, vw, vh = rects.viewer
    if not (vx <= rx <= vx + vw and vy <= ry <= vy + vh):
        return False

    # AE 2025 Smooth Continuous Cursor-Centered Scroll-Wheel Zoom (Camera mode)
    if not ml.viewer_orbit_mode and event.type in ("WHEELUPMOUSE", "WHEELDOWNMOUSE"):
        if hasattr(rv3d, "view_camera_zoom"):
            fine = bool(getattr(event, "shift", False))
            step_mul = 1.05 if fine else 1.12
            mul = step_mul if event.type == "WHEELUPMOUSE" else (1.0 / step_mul)
            pct = zoom_camera_at_point(rv3d, region, rx, ry, mul)
            if ui_state is not None:
                ui_state.set_status(f"Viewer Zoom: {pct}%")
            return True

    # Middle-mouse pan (in Camera mode) or native 3D Orbit (in Orbit mode)
    if event.type == "MIDDLEMOUSE" and event.value == "PRESS":
        if ml.viewer_orbit_mode:
            return False
        if hasattr(rv3d, "view_camera_offset"):
            viewer_state.update({
                "mode": "CAM_PAN",
                "start_mx": rx,
                "start_my": ry,
                "orig_cam_off": (float(rv3d.view_camera_offset[0]), float(rv3d.view_camera_offset[1])),
            })
            return True

    # Hand Tool (H) pans Camera smoothly or passes through in 3D Orbit mode
    if ml.active_tool == "HAND":
        if ml.viewer_orbit_mode:
            return False
        if event.type == "LEFTMOUSE" and event.value == "PRESS" and hasattr(rv3d, "view_camera_offset"):
            viewer_state.update({
                "mode": "CAM_PAN",
                "start_mx": rx,
                "start_my": ry,
                "orig_cam_off": (float(rv3d.view_camera_offset[0]), float(rv3d.view_camera_offset[1])),
            })
            return True
        return False

    if event.type == "LEFTMOUSE" and event.value == "PRESS":
        # Clicking in viewer finishes any active live text edit unless clicking the same text layer
        if ui_state is not None and ui_state.text_edit is not None:
            ae_studio_ui.stop_text_edit(ui_state)

        # AE 2025 Scrubby Zoom: Zoom Tool (Z) OR Ctrl+Alt+Drag from any tool!
        # Drag right/up to smoothly zoom in, left/down to zoom out (pinned to click point);
        # single-click zooms in (Alt+Click zooms out).
        ctrl_alt_scrub = (not ml.viewer_orbit_mode and bool(getattr(event, "ctrl", False)) and bool(getattr(event, "alt", False)))
        if ml.active_tool == "ZOOM" or ctrl_alt_scrub:
            if hasattr(rv3d, "view_camera_zoom"):
                orig_off = (
                    (float(rv3d.view_camera_offset[0]), float(rv3d.view_camera_offset[1]))
                    if hasattr(rv3d, "view_camera_offset")
                    else (0.0, 0.0)
                )
                viewer_state.update({
                    "mode": "CAM_SCRUB_ZOOM",
                    "moved": False,
                    "alt_out": bool(getattr(event, "alt", False)) and not ctrl_alt_scrub,
                    "start_mx": rx,
                    "start_my": ry,
                    "orig_zoom": float(rv3d.view_camera_zoom),
                    "orig_cam_off": orig_off,
                })
            return True

        # Rotation Tool (W): click & drag anywhere on active layer to rotate!
        if ml.active_tool == "ROTATE" and layer is not None and not layer.locked and layer.object_ref is not None:
            bbox = _project_layer_bbox_2d(region, rv3d, layer)
            center = (bbox[4], bbox[5]) if bbox is not None else (vx + vw * 0.5, vy + vh * 0.5)
            viewer_state.update({
                "mode": "ROTATE",
                "moved": False,
                "start_mx": rx,
                "start_my": ry,
                "center": center,
                "orig_rot": tuple(layer.rotation),
            })
            return True

        # Pan Behind / Anchor Point Tool (Y): reposition anchor point without moving layer visually!
        if ml.active_tool == "ANCHOR" and layer is not None and not layer.locked and layer.object_ref is not None:
            start_local = _screen_to_layer_local_point(scene, region, rv3d, layer, rx, ry)
            viewer_state.update({
                "mode": "ANCHOR",
                "moved": False,
                "start_mx": rx,
                "start_my": ry,
                "start_local": start_local,
                "orig_pos": tuple(layer.position),
                "orig_anchor": tuple(layer.anchor_point),
            })
            return True

        # Type Tool click -> live inline edit clicked Text layer OR create new Text layer at exact click position!
        if ml.active_tool == "TEXT":
            hit_idx = _pick_layer_at_point(scene, region, rv3d, rx, ry)
            if hit_idx >= 0 and ml.layers[hit_idx].layer_type == "TEXT":
                ml.active_layer_index = hit_idx
                ae_studio_ui.start_text_edit(scene, ui_state, hit_idx)
                return True
            new_l = layer_manager.create_layer(scene, "TEXT", text_body="NEW TITLE")
            nx, ny = _screen_to_new_layer_2d_pos(scene, region, rv3d, rx, ry, rects)
            new_l.position = (nx, ny, 0.0)
            layer_manager.sync_layer_transform_to_object(scene, new_l)
            ml.active_tool = "SELECT"
            ae_studio_ui.start_text_edit(scene, ui_state, ml.active_layer_index)
            return True

        # Shape Tool click -> create new Shape layer at exact click position!
        if ml.active_tool == "SHAPE":
            new_s = layer_manager.create_layer(scene, "SHAPE")
            nx, ny = _screen_to_new_layer_2d_pos(scene, region, rv3d, rx, ry, rects)
            new_s.position = (nx, ny, 0.0)
            layer_manager.sync_layer_transform_to_object(scene, new_s)
            ml.active_tool = "SELECT"
            ui_state.set_status(f"Created Shape '{new_s.name}'")
            return True

        # Brush / Paint Tool (B): freehand Grease Pencil stroke directly in the Comp Viewer!
        if ml.active_tool == "BRUSH":
            if layer is None or layer.layer_type != "GREASE_PENCIL":
                layer = layer_manager.create_layer(scene, "GREASE_PENCIL", name="Paint Layer")
            if layer.locked:
                if ui_state is not None:
                    ui_state.set_status(f"Layer '{layer.name}' is locked")
                return True
            lx, ly = _screen_to_gp_local(scene, layer, region, rv3d, rx, ry, rects)
            bc = getattr(ml, "gp_brush_color", (1.0, 0.35, 0.20, 1.0))
            _GP_PAINT_STATE["active"] = True
            _GP_PAINT_STATE["points_screen"] = [(rx, ry)]
            _GP_PAINT_STATE["points_local"] = [(lx, ly)]
            _GP_PAINT_STATE["color"] = (float(bc[0]), float(bc[1]), float(bc[2]), 0.95)
            viewer_state.update({"mode": "GP_BRUSH"})
            return True

        # Eraser Tool (Ctrl+B): erase Grease Pencil strokes live!
        if ml.active_tool == "ERASER":
            from . import gp_paint
            if layer is None or layer.layer_type != "GREASE_PENCIL":
                if ui_state is not None:
                    ui_state.set_status("Select a Paint / Grease Pencil layer to erase strokes")
                return True
            if layer.locked:
                if ui_state is not None:
                    ui_state.set_status(f"Layer '{layer.name}' is locked")
                return True
            lx, ly = _screen_to_gp_local(scene, layer, region, rv3d, rx, ry, rects)
            er_r = float(getattr(ml, "gp_eraser_size", 0.28))
            gp_paint.erase_at_local(scene, layer, lx, ly, erase_radius=er_r)
            viewer_state.update({"mode": "GP_ERASER"})
            return True

        # 0. Active layer's Mask handles (always prioritized so vertices/corners grab cleanly!)
        quad = project_camera_frame_2d(scene, region, rv3d)
        if ml.show_viewer_hud and layer is not None and layer.visible and not layer.locked and layer.object_ref is not None:
            bbox_m = _project_layer_bbox_2d(region, rv3d, layer, scene=scene)
            if bbox_m is not None and getattr(layer, "masks", None) and len(layer.masks) > 0:
                from . import masks_engine
                cur_f = float(scene.frame_current)
                # Test active mask first, then others
                m_order = []
                if 0 <= layer.active_mask_index < len(layer.masks):
                    m_order.append(layer.active_mask_index)
                for mi in range(len(layer.masks)):
                    if mi not in m_order:
                        m_order.append(mi)
                for mi in m_order:
                    m = layer.masks[mi]
                    for h in masks_engine.get_mask_handles(m, frame=cur_f):
                        hx, hy = _mask_uv_to_screen(layer, bbox_m, quad, h["u"], h["v"])
                        if abs(rx - hx) <= 9.0 and abs(ry - hy) <= 9.0:
                            layer.active_mask_index = mi
                            su, sv = _screen_to_mask_uv(layer, bbox_m, quad, rx, ry)
                            if h["kind"] == "CENTER":
                                _cur_pts = (
                                    masks_engine.interpolate_path_at_frame(m, cur_f)
                                    if (m.shape_type == "CUSTOM" and m.path_keyframes_json)
                                    else (masks_engine.parse_path_points(m) if m.shape_type == "CUSTOM" else [])
                                )
                                viewer_state.update({
                                    "mode": "MASK_MOVE",
                                    "moved": False,
                                    "mask_index": mi,
                                    "bbox": bbox_m,
                                    "quad": quad,
                                    "start_mx": rx,
                                    "start_my": ry,
                                    "start_uv": (su, sv),
                                    "orig_mpos": (float(m.position[0]), float(m.position[1])),
                                    "orig_pts": _cur_pts,
                                })
                            elif h["kind"] == "VERTEX":
                                _cur_pts = (
                                    masks_engine.interpolate_path_at_frame(m, cur_f)
                                    if m.path_keyframes_json
                                    else masks_engine.parse_path_points(m)
                                )
                                viewer_state.update({
                                    "mode": "MASK_VERTEX",
                                    "moved": False,
                                    "mask_index": mi,
                                    "vertex_index": h["index"],
                                    "bbox": bbox_m,
                                    "quad": quad,
                                    "start_mx": rx,
                                    "start_my": ry,
                                    "start_uv": (su, sv),
                                    "orig_pts": _cur_pts,
                                })
                            else:
                                viewer_state.update({
                                    "mode": "MASK_RESIZE",
                                    "moved": False,
                                    "mask_index": mi,
                                    "handle_kind": h["kind"],
                                    "bbox": bbox_m,
                                    "quad": quad,
                                    "start_mx": rx,
                                    "start_my": ry,
                                    "start_uv": (su, sv),
                                    "orig_msize": (float(m.size[0]), float(m.size[1])),
                                })
                            return True

        # Pen Tool (G): click-by-click freeform mask path drawing (Shift+Drag = Ellipse, Ctrl+Drag = Rect)
        if ml.active_tool == "MASK":
            if layer is None or layer.object_ref is None:
                ui_state.set_status("Select a layer first before drawing a Mask (G)")
                return True
            if layer.locked:
                ui_state.set_status(f"Layer '{layer.name}' is locked")
                return True
            bbox_d = _project_layer_bbox_2d(region, rv3d, layer, scene=scene)
            if bbox_d is not None:
                from . import masks_engine
                su, sv = _screen_to_mask_uv(layer, bbox_d, quad, rx, ry)
                if getattr(event, "shift", False) or getattr(event, "ctrl", False):
                    shape_t = "ELLIPSE" if getattr(event, "shift", False) else "RECT"
                    m = masks_engine.add_mask(scene, layer, shape_type=shape_t, position=(su, sv), size=(0.04, 0.04))
                    mi = len(layer.masks) - 1
                    viewer_state.update({
                        "mode": "MASK_DRAW",
                        "moved": False,
                        "mask_index": mi,
                        "bbox": bbox_d,
                        "quad": quad,
                        "start_mx": rx,
                        "start_my": ry,
                        "start_uv": (su, sv),
                    })
                    return True
                # Default Pen Tool: start real multi-point freeform path!
                _PEN_DRAW_STATE.clear()
                _PEN_DRAW_STATE.update({
                    "active": True,
                    "layer_uid": layer.uid,
                    "points": [[su, sv]],
                    "hover_uv": (su, sv),
                    "hover_close": False,
                })
                viewer_state.update({
                    "mode": "PEN_DRAW",
                    "bbox": bbox_d,
                    "quad": quad,
                })
                if ui_state is not None:
                    ui_state.set_status("Pen Tool: 1 pt — click to add vertices, click 1st point / Enter / Right-Click to close (Esc cancel)")
                return True

        # 1. Check active layer's Rotation knob & ALL 8 Scale handles first
        if ml.show_viewer_hud and layer is not None and layer.visible and not layer.locked and layer.object_ref is not None and layer.layer_type != "REFLECTIVE_FLOOR":
            bbox = _project_layer_bbox_2d(region, rv3d, layer, scene=scene)
            if bbox is not None:
                x0, y0, x1, y1, ox, oy = bbox
                bw = max(18.0, x1 - x0)
                bh = max(18.0, y1 - y0)

                rcx = x0 + bw * 0.5
                rcy = y0 + bh + 22.0
                if abs(rx - rcx) <= 10 and abs(ry - rcy) <= 10:
                    viewer_state.update({
                        "mode": "ROTATE",
                        "moved": False,
                        "start_mx": rx,
                        "start_my": ry,
                        "center": (ox, oy),
                        "orig_rot": tuple(layer.rotation),
                    })
                    return True

                for hkind, hx, hy in _get_handle_specs(x0, y0, bw, bh):
                    if abs(rx - hx) <= 9 and abs(ry - hy) <= 9:
                        viewer_state.update({
                            "mode": "SCALE",
                            "moved": False,
                            "handle_kind": hkind,
                            "start_mx": rx,
                            "start_my": ry,
                            "center": (ox, oy),
                            "orig_scale": tuple(layer.scale),
                        })
                        return True

        # 2. Pick ANY visible layer under cursor (prioritize active Adjustment Layer, then top-to-bottom normal layers!)
        hit_idx = _pick_layer_at_point(scene, region, rv3d, rx, ry)
        if hit_idx >= 0:
            from . import gpu_timeline
            gpu_timeline.clear_timeline_selection()
            ml.active_layer_index = hit_idx
            hit_layer = ml.layers[hit_idx]
            if hit_layer.object_ref is not None:
                try:
                    for o in scene.objects:
                        o.select_set(False)
                    hit_layer.object_ref.select_set(True)
                    context.view_layer.objects.active = hit_layer.object_ref
                except Exception:
                    pass

            now = time.monotonic()
            is_dbl = (
                _LAST_CLICK["layer_index"] == hit_idx
                and (now - _LAST_CLICK["time"]) < 0.45
                and math.hypot(rx - _LAST_CLICK["pos"][0], ry - _LAST_CLICK["pos"][1]) < 16.0
            )
            _LAST_CLICK["time"] = now
            _LAST_CLICK["pos"] = (rx, ry)
            _LAST_CLICK["layer_index"] = hit_idx

            if is_dbl and hit_layer.layer_type == "TEXT":
                _LAST_CLICK["time"] = 0.0
                ae_studio_ui.start_text_edit(scene, ui_state, hit_idx)
                return True
            if is_dbl and hit_layer.layer_type == "PRECOMP" and hit_layer.precomp_scene is not None:
                _LAST_CLICK["time"] = 0.0
                from . import comp_manager
                comp_manager.switch_composition(context, hit_layer.precomp_scene)
                if ui_state is not None:
                    ui_state.set_status(f"Opened Pre-Comp '{hit_layer.precomp_scene.name}'")
                return True

            if not hit_layer.locked:
                start_local = _screen_to_layer_local_point(scene, region, rv3d, hit_layer, rx, ry)
                viewer_state.update({
                    "mode": "MOVE",
                    "moved": False,
                    "start_mx": rx,
                    "start_my": ry,
                    "start_local": start_local,
                    "orig_pos": tuple(hit_layer.position),
                })
            return True

    return False


def _pick_layer_at_point(scene, region, rv3d, rx: float, ry: float) -> int:
    """Return top-most visible layer index whose 2D projected bbox contains (rx, ry).

    If an Adjustment Layer is currently active and clicked inside its bounds, pick it so it can
    be dragged cleanly in the Viewer; otherwise check normal layers first so unselected Adjustment
    Layers don't block selecting text/shapes underneath.
    """
    ml = scene.motion_layers
    pad = 8.0

    # 1. If the currently active layer is an ADJUSTMENT or NULL layer and the click is inside its bounds, grab it!
    act_idx = ml.active_layer_index
    if 0 <= act_idx < len(ml.layers):
        act = ml.layers[act_idx]
        if act.visible and act.object_ref is not None and act.layer_type in ("ADJUSTMENT", "NULL"):
            bbox = _project_layer_bbox_2d(region, rv3d, act, scene=scene)
            if bbox is not None:
                x0, y0, x1, y1, _ox, _oy = bbox
                if (x0 - pad) <= rx <= (x1 + pad) and (y0 - pad) <= ry <= (y1 + pad):
                    return act_idx

    # 2. Check all non-adjustment visible layers top-to-bottom
    fallback_adj = -1
    for idx, layer in enumerate(ml.layers):
        if not layer.visible or layer.object_ref is None:
            continue
        if layer.layer_type == "REFLECTIVE_FLOOR":
            continue
        bbox = _project_layer_bbox_2d(region, rv3d, layer, scene=scene)
        if bbox is None:
            continue
        x0, y0, x1, y1, _ox, _oy = bbox
        if (x0 - pad) <= rx <= (x1 + pad) and (y0 - pad) <= ry <= (y1 + pad):
            if layer.layer_type == "ADJUSTMENT":
                if fallback_adj < 0:
                    fallback_adj = idx
            else:
                return idx
    return fallback_adj
