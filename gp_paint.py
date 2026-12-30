# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Grease Pencil Paint, Write-On Animation & Brush Mask Engine.

Works across Blender 4.2 LTS (GPENCIL v2) and Blender 4.3 – 5.3+ (GREASEPENCIL v3):
  - Freehand Brush painting & Eraser directly inside Motion Studio's Comp Viewer
  - Canonical stroke storage (`layer.gp_strokes_json`) synced to a real Blender
    Grease Pencil object so EEVEE / Cycles viewport & final renders are crisp
  - Keyframeable Write-On animation (`Start %`, `End %`, `Offset %`, Sequential
    stroke-by-stroke or Simultaneous all-strokes reveal)
  - Grease Pencil as Track Matte / Mask: fast antialiased capsule rasterizer
    outputs an alpha/luma matte image (`ML_GPMask_<uid>`) in comp UV space so
    any layer (Text, Image, Video, Solid, Shape, SVG) can be revealed or cut out
    by animated Grease Pencil paint strokes!
"""

import json
import math
import bpy
from mathutils import Vector

from . import compat


# ---------------------------------------------------------------------------
# Constants & Runtime Mask Signature Cache
# ---------------------------------------------------------------------------

MASK_TEX_WIDTH = 512
_MASK_SIG_CACHE: dict[str, tuple] = {}


def clear_runtime_caches() -> None:
    _MASK_SIG_CACHE.clear()


# ---------------------------------------------------------------------------
# Canonical Stroke JSON Helpers
# ---------------------------------------------------------------------------

def load_strokes(layer) -> list[dict]:
    raw = getattr(layer, "gp_strokes_json", "") or ""
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def save_strokes(layer, strokes: list[dict]) -> None:
    try:
        layer.gp_strokes_json = json.dumps(strokes, separators=(",", ":"))
    except Exception:
        pass


def smooth_points(pts: list[tuple[float, float]], iterations: int = 2) -> list[tuple[float, float]]:
    """Chaikin-style gentle smoothing preserving endpoints for clean freehand curves."""
    if len(pts) < 3 or iterations <= 0:
        return list(pts)
    cur = [(float(x), float(y)) for x, y in pts]
    for _ in range(int(iterations)):
        if len(cur) < 3:
            break
        nxt = [cur[0]]
        for i in range(1, len(cur) - 1):
            x0, y0 = cur[i - 1]
            x1, y1 = cur[i]
            x2, y2 = cur[i + 1]
            nxt.append((0.25 * x0 + 0.5 * x1 + 0.25 * x2, 0.25 * y0 + 0.5 * y1 + 0.25 * y2))
        nxt.append(cur[-1])
        cur = nxt
    return cur


def decimate_points(pts: list[tuple[float, float]], min_dist: float = 0.015) -> list[tuple[float, float]]:
    """Remove redundant nearly-duplicate points while keeping stroke start & end exact."""
    if len(pts) <= 2:
        return [(float(x), float(y)) for x, y in pts]
    out = [(float(pts[0][0]), float(pts[0][1]))]
    md2 = float(min_dist) * float(min_dist)
    for x, y in pts[1:-1]:
        fx, fy = float(x), float(y)
        dx = fx - out[-1][0]
        dy = fy - out[-1][1]
        if dx * dx + dy * dy >= md2:
            out.append((fx, fy))
    ex, ey = float(pts[-1][0]), float(pts[-1][1])
    if (ex - out[-1][0]) ** 2 + (ey - out[-1][1]) ** 2 >= 1e-8 or len(out) == 1:
        out.append((ex, ey))
    return out


# ---------------------------------------------------------------------------
# Write-On Trimming (Pure Math — Sequential or Simultaneous)
# ---------------------------------------------------------------------------

def _stroke_arc_lengths(pts: list) -> list[float]:
    lens = [0.0]
    total = 0.0
    for i in range(1, len(pts)):
        dx = float(pts[i][0]) - float(pts[i - 1][0])
        dy = float(pts[i][1]) - float(pts[i - 1][1])
        total += math.hypot(dx, dy)
        lens.append(total)
    return lens


def _slice_polyline(pts: list, t0: float, t1: float) -> list[tuple[float, float]]:
    """Extract exact sub-polyline between normalized arc-length fractions [t0, t1] in [0, 1]."""
    if not pts or t1 <= t0 + 1e-6:
        return []
    if len(pts) == 1:
        return [(float(pts[0][0]), float(pts[0][1]))] if t0 <= 0.5 <= t1 else []
    t0 = max(0.0, min(1.0, float(t0)))
    t1 = max(0.0, min(1.0, float(t1)))
    if t0 <= 1e-6 and t1 >= 1.0 - 1e-6:
        return [(float(p[0]), float(p[1])) for p in pts]

    lens = _stroke_arc_lengths(pts)
    total = lens[-1]
    if total <= 1e-8:
        return [(float(pts[0][0]), float(pts[0][1]))]
    d0 = t0 * total
    d1 = t1 * total

    def _sample_at(d: float) -> tuple[float, float]:
        if d <= 0.0:
            return (float(pts[0][0]), float(pts[0][1]))
        if d >= total:
            return (float(pts[-1][0]), float(pts[-1][1]))
        for i in range(1, len(lens)):
            if lens[i] >= d:
                seg = max(1e-8, lens[i] - lens[i - 1])
                f = (d - lens[i - 1]) / seg
                x = float(pts[i - 1][0]) + (float(pts[i][0]) - float(pts[i - 1][0])) * f
                y = float(pts[i - 1][1]) + (float(pts[i][1]) - float(pts[i - 1][1])) * f
                return (x, y)
        return (float(pts[-1][0]), float(pts[-1][1]))

    out = [_sample_at(d0)]
    for i in range(1, len(lens) - 1):
        if d0 < lens[i] < d1:
            out.append((float(pts[i][0]), float(pts[i][1])))
    out.append(_sample_at(d1))
    return out


def trim_strokes_write_on(
    strokes: list[dict],
    start_pct: float = 0.0,
    end_pct: float = 100.0,
    offset_pct: float = 0.0,
    mode: str = "SEQUENTIAL",
) -> list[dict]:
    """Return strokes trimmed by After Effects-style Write-On Start/End/Offset."""
    if not strokes:
        return []
    s = max(0.0, min(100.0, float(start_pct))) / 100.0
    e = max(0.0, min(100.0, float(end_pct))) / 100.0
    if e < s:
        s, e = e, s
    if e - s <= 1e-5:
        return []
    off = (float(offset_pct) % 100.0) / 100.0
    intervals = []
    if off <= 1e-6:
        intervals.append((s, e))
    else:
        a = s + off
        b = e + off
        if b <= 1.0:
            intervals.append((a, b))
        elif a >= 1.0:
            intervals.append((a - 1.0, b - 1.0))
        else:
            intervals.append((a, 1.0))
            intervals.append((0.0, b - 1.0))

    result: list[dict] = []
    if mode == "SIMULTANEOUS":
        for st in strokes:
            pts = st.get("points") or []
            if not pts:
                continue
            for a, b in intervals:
                sub = _slice_polyline(pts, a, b)
                if sub:
                    ns = dict(st)
                    ns["points"] = sub
                    result.append(ns)
        return result

    # SEQUENTIAL: proportional to stroke arc length so pen speed stays constant across strokes!
    stroke_lens = []
    total_len = 0.0
    for st in strokes:
        pts = st.get("points") or []
        sl = _stroke_arc_lengths(pts)[-1] if len(pts) >= 2 else 0.05
        sl = max(0.02, sl)
        stroke_lens.append(sl)
        total_len += sl
    if total_len <= 1e-8:
        return []

    cursor = 0.0
    for st, sl in zip(strokes, stroke_lens):
        st_u0 = cursor / total_len
        st_u1 = (cursor + sl) / total_len
        cursor += sl
        span = max(1e-8, st_u1 - st_u0)
        pts = st.get("points") or []
        if not pts:
            continue
        for a, b in intervals:
            ov0 = max(st_u0, a)
            ov1 = min(st_u1, b)
            if ov1 > ov0 + 1e-6:
                local_t0 = (ov0 - st_u0) / span
                local_t1 = (ov1 - st_u0) / span
                sub = _slice_polyline(pts, local_t0, local_t1)
                if sub:
                    ns = dict(st)
                    ns["points"] = sub
                    result.append(ns)
    return result


# ---------------------------------------------------------------------------
# Grease Pencil Object & Material Management (v3 GREASEPENCIL & v2 GPENCIL)
# ---------------------------------------------------------------------------

def _is_gp_v3_object(obj=None) -> bool:
    """Return True for Grease Pencil v3 (Blender 4.3-4.5 grease_pencils_v3 AND Blender 5.0+ grease_pencils)."""
    if obj is not None:
        otype = getattr(obj, "type", "")
        if otype == "GREASEPENCIL":
            return True
        if otype == "GPENCIL":
            return False
    return hasattr(bpy.data, "grease_pencils_v3") or compat.is_blender_5_or_newer()


_SOFT_BANDS = (
    (1, "S25", 0.28),
    (2, "S50", 0.52),
    (3, "S75", 0.78),
    (4, "S100", 1.00),
)


def _softness_to_material_slot(softness: float) -> int:
    """Map softness in [0..1] to material slot 0 (SOLID hard LINE) or 1..4 (feathered TEXTURE LINE)."""
    s = max(0.0, min(1.0, float(softness)))
    if s <= 0.01:
        return 0
    if s <= 0.35:
        return 1
    if s <= 0.62:
        return 2
    if s <= 0.85:
        return 3
    return 4


def _get_or_create_soft_stroke_image(tag: str, softness: float):
    """Create a tiny 8x64 continuous vertical alpha-gradient image for smooth LINE-mode soft brush edges."""
    img_name = f"ML_GPSoftTex_{tag}"
    img = bpy.data.images.get(img_name)
    if img is not None:
        return img
    w, h = 8, 64
    try:
        img = bpy.data.images.new(img_name, width=w, height=h, alpha=True)
    except Exception:
        return None

    s = max(0.05, min(1.0, float(softness)))
    hard_core = max(0.0, 1.0 - s)
    pixels = [0.0] * (w * h * 4)
    for y in range(h):
        v = (float(y) + 0.5) / float(h)
        d = abs(v - 0.5) * 2.0  # 0.0 at stroke center spine, 1.0 at outer edges
        if d <= hard_core:
            a = 1.0
        else:
            t = max(0.0, min(1.0, (1.0 - d) / max(1e-5, 1.0 - hard_core)))
            # Smooth Gaussian-like airbrush falloff
            a = (t * t * (3.0 - 2.0 * t)) ** 1.35
        row_off = y * w * 4
        for x in range(w):
            i = row_off + x * 4
            pixels[i] = 1.0
            pixels[i + 1] = 1.0
            pixels[i + 2] = 1.0
            pixels[i + 3] = a
    try:
        if hasattr(img.pixels, "foreach_set"):
            img.pixels.foreach_set(pixels)
        else:
            img.pixels[:] = pixels
        if hasattr(img, "use_fake_user"):
            img.use_fake_user = True
        if hasattr(img, "update"):
            img.update()
        if hasattr(img, "pack"):
            try:
                img.pack()
            except Exception:
                pass
    except Exception:
        pass
    return img


def _get_or_create_gp_material(mat_name: str, rgba=(1.0, 0.35, 0.20, 1.0), soft_tag: str = "", softness: float = 0.0):
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)
    if getattr(mat, "grease_pencil", None) is None and hasattr(bpy.data.materials, "create_gpencil_data"):
        try:
            bpy.data.materials.create_gpencil_data(mat)
        except Exception:
            pass
    gp_mat = getattr(mat, "grease_pencil", None)
    if gp_mat is not None:
        try:
            gp_mat.show_stroke = True
            gp_mat.show_fill = False
            if hasattr(gp_mat, "mode"):
                gp_mat.mode = "LINE"
            if soft_tag and softness > 0.01:
                soft_img = _get_or_create_soft_stroke_image(soft_tag, softness)
                if hasattr(gp_mat, "stroke_style"):
                    gp_mat.stroke_style = "TEXTURE"
                if soft_img is not None and hasattr(gp_mat, "stroke_image"):
                    gp_mat.stroke_image = soft_img
                if hasattr(gp_mat, "mix_stroke_factor"):
                    gp_mat.mix_stroke_factor = 1.0
                if hasattr(gp_mat, "pixel_size"):
                    gp_mat.pixel_size = 100.0
            else:
                if hasattr(gp_mat, "stroke_style"):
                    gp_mat.stroke_style = "SOLID"
            gp_mat.color = (float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3]) if len(rgba) > 3 else 1.0)
        except Exception:
            pass
    return mat


def _ensure_gp_materials(gp_data, uid: str, rgba) -> None:
    """Ensure slot 0 is crisp SOLID LINE and slots 1..4 are continuous feathered TEXTURE LINE brushes."""
    mats = [_get_or_create_gp_material(f"ML_GPMat_{uid}", rgba)]
    for _slot, tag, sval in _SOFT_BANDS:
        mats.append(_get_or_create_gp_material(f"ML_GPMat_{uid}_{tag}", rgba, soft_tag=tag, softness=sval))
    try:
        for idx, m in enumerate(mats):
            if len(gp_data.materials) <= idx:
                gp_data.materials.append(m)
            elif gp_data.materials[idx] != m:
                gp_data.materials[idx] = m
    except Exception:
        pass


def create_gp_object(scene: bpy.types.Scene, layer, collection) -> bpy.types.Object:
    """Create a real Blender Grease Pencil object (v3 in 4.3–5.3+, v2 in 4.2) for a MotionLayer."""
    data_name = f"ML_GPData_{layer.uid}"
    if hasattr(bpy.data, "grease_pencils_v3"):
        gp_data = bpy.data.grease_pencils_v3.new(data_name)
    else:
        gp_data = bpy.data.grease_pencils.new(data_name)

    obj = bpy.data.objects.new(f"ML_GP_{layer.uid}", gp_data)
    collection.objects.link(obj)

    col = tuple(getattr(layer, "solid_color", (1.0, 0.35, 0.20, 1.0)))
    _ensure_gp_materials(gp_data, layer.uid, col)

    # Create default layer & frame (v3 does not accept set_active kwarg; frame <= 1 ensures visibility from frame 0/1)
    is_v3 = _is_gp_v3_object(obj)
    f_init = min(1, int(getattr(scene, "frame_start", 1)))
    try:
        if is_v3:
            gp_lyr = gp_data.layers.new("Paint Strokes")
        else:
            gp_lyr = gp_data.layers.new("Paint Strokes", set_active=True)
        if hasattr(gp_lyr, "use_lights"):
            gp_lyr.use_lights = False
        if hasattr(gp_lyr, "opacity"):
            gp_lyr.opacity = 1.0
        gp_lyr.frames.new(f_init)
    except Exception:
        try:
            gp_lyr = gp_data.layers.new("Paint Strokes")
            if hasattr(gp_lyr, "use_lights"):
                gp_lyr.use_lights = False
            if hasattr(gp_lyr, "opacity"):
                gp_lyr.opacity = 1.0
            gp_lyr.frames.new(f_init)
        except Exception:
            pass

    return obj


def _ensure_gp_v3_attr(drawing, name: str, data_type: str, domain: str):
    """Return or create a Grease Pencil v3 attribute on `drawing` (needed on fresh Blender 5.x drawings)."""
    attrs = getattr(drawing, "attributes", None)
    if attrs is None:
        return None
    attr = attrs.get(name) if hasattr(attrs, "get") else None
    if attr is None:
        try:
            attr = attrs.new(name, data_type, domain)
        except Exception:
            attr = attrs.get(name) if hasattr(attrs, "get") else None
    return attr


def _taper_factor(u: float, taper: float) -> float:
    """Return smooth radius multiplier in (0..1] along stroke parameter u in [0..1] for taper in [0..1]."""
    t = max(0.0, min(1.0, float(taper)))
    if t <= 1e-4:
        return 1.0
    edge = 0.45 * t
    d_end = min(max(0.0, float(u)), max(0.0, 1.0 - float(u)))
    if d_end >= edge:
        return 1.0
    s = d_end / max(1e-5, edge)
    s_smooth = s * s * (3.0 - 2.0 * s)
    min_tip = max(0.08, 1.0 - 0.92 * t)
    return min_tip + (1.0 - min_tip) * s_smooth


def _sync_gp_v3_drawing(gp_data, trimmed_strokes: list[dict], stroke_scale: float, opacity_mul: float, default_col) -> None:
    """Rebuild Grease Pencil v3 drawing strokes from trimmed canonical strokes (Blender 4.3–5.3+)."""
    gp_lyr = gp_data.layers[0] if len(gp_data.layers) > 0 else gp_data.layers.new("Paint Strokes")
    # CRITICAL: Blender GPv3 layers default to use_lights=True, which dims white strokes to grey without scene lamps!
    if hasattr(gp_lyr, "use_lights"):
        gp_lyr.use_lights = False
    if hasattr(gp_lyr, "opacity"):
        gp_lyr.opacity = 1.0
    if len(gp_lyr.frames) == 0:
        frame = gp_lyr.frames.new(1)
    else:
        frame = gp_lyr.frames[0]
    drawing = getattr(frame, "drawing", None)
    if drawing is None:
        return

    # Clear previous strokes cleanly
    try:
        cur_n = len(drawing.strokes)
        if cur_n > 0 and hasattr(drawing, "remove_strokes"):
            drawing.remove_strokes()
    except Exception:
        pass

    valid = [st for st in trimmed_strokes if len(st.get("points") or []) >= 2]
    if not valid:
        if hasattr(gp_data, "update_tag"):
            gp_data.update_tag()
        return

    sizes = [len(st["points"]) for st in valid]
    try:
        drawing.add_strokes(sizes)
    except Exception:
        return

    # Ensure required point & curve attributes exist on fresh Blender 5.x GPv3 drawings!
    # Soft strokes use continuous LINE + alpha-gradient TEXTURE material slots (1..4) for zero-dot feathered edges.
    pos_attr = _ensure_gp_v3_attr(drawing, "position", "FLOAT_VECTOR", "POINT")
    rad_attr = _ensure_gp_v3_attr(drawing, "radius", "FLOAT", "POINT")
    op_attr = _ensure_gp_v3_attr(drawing, "opacity", "FLOAT", "POINT")
    soft_attr = _ensure_gp_v3_attr(drawing, "softness", "FLOAT", "CURVE")
    vcol_attr = _ensure_gp_v3_attr(drawing, "vertex_color", "FLOAT_COLOR", "POINT")
    mat_attr = _ensure_gp_v3_attr(drawing, "material_index", "INT", "CURVE")

    if pos_attr is not None and rad_attr is not None and hasattr(pos_attr, "data"):
        # Fast, rock-solid Blender 5.x attributes API path
        flat_pos = []
        flat_rad = []
        flat_op = []
        flat_col = []
        flat_soft = []
        flat_mat = []
        for st in valid:
            pts = st["points"]
            n_pts = len(pts)
            base_r = max(0.004, float(st.get("radius", 0.08)) * float(stroke_scale))
            base_op = max(0.0, min(1.0, float(st.get("opacity", 1.0)) * float(opacity_mul)))
            softness = max(0.0, min(1.0, float(st.get("softness", 0.0))))
            taper = max(0.0, min(1.0, float(st.get("taper", 0.0))))
            scol = st.get("color", default_col)
            r, g, b = float(scol[0]), float(scol[1]), float(scol[2])
            flat_soft.append(softness)
            flat_mat.append(_softness_to_material_slot(softness))
            denom = max(1, n_pts - 1)
            for p_idx, (px, py) in enumerate(pts):
                u = float(p_idx) / float(denom)
                pt_r = max(0.002, base_r * _taper_factor(u, taper))
                flat_pos.extend((float(px), float(py), 0.0))
                flat_rad.append(pt_r)
                flat_op.append(base_op)
                # 4th component of vertex_color in GPv3 is mix factor (1.0 = full stroke color)
                flat_col.extend((r, g, b, 1.0))
        try:
            pos_attr.data.foreach_set("vector", flat_pos)
        except Exception:
            for i in range(len(flat_rad)):
                pos_attr.data[i].vector = (flat_pos[i * 3], flat_pos[i * 3 + 1], 0.0)
        try:
            rad_attr.data.foreach_set("value", flat_rad)
        except Exception:
            for i, rv in enumerate(flat_rad):
                rad_attr.data[i].value = rv
        if op_attr is not None and hasattr(op_attr, "data"):
            try:
                op_attr.data.foreach_set("value", flat_op)
            except Exception:
                for i, ov in enumerate(flat_op):
                    op_attr.data[i].value = ov
        if soft_attr is not None and hasattr(soft_attr, "data"):
            try:
                soft_attr.data.foreach_set("value", flat_soft)
            except Exception:
                for i, sv in enumerate(flat_soft):
                    soft_attr.data[i].value = sv
        if vcol_attr is not None and hasattr(vcol_attr, "data"):
            try:
                vcol_attr.data.foreach_set("color", flat_col)
            except Exception:
                for i in range(len(flat_rad)):
                    vcol_attr.data[i].color = (flat_col[i * 4], flat_col[i * 4 + 1], flat_col[i * 4 + 2], 1.0)
        if mat_attr is not None and hasattr(mat_attr, "data"):
            try:
                mat_attr.data.foreach_set("value", flat_mat)
            except Exception:
                for i, mv in enumerate(flat_mat):
                    mat_attr.data[i].value = mv
    else:
        # Fallback slice API (also used in unit test mocks)
        try:
            for st_idx, st in enumerate(valid):
                if st_idx >= len(drawing.strokes):
                    break
                gp_st = drawing.strokes[st_idx]
                pts = st["points"]
                n_pts = len(pts)
                denom = max(1, n_pts - 1)
                base_r = max(0.004, float(st.get("radius", 0.08)) * float(stroke_scale))
                base_op = max(0.0, min(1.0, float(st.get("opacity", 1.0)) * float(opacity_mul)))
                softness = max(0.0, min(1.0, float(st.get("softness", 0.0))))
                taper = max(0.0, min(1.0, float(st.get("taper", 0.0))))
                if hasattr(gp_st, "material_index"):
                    gp_st.material_index = _softness_to_material_slot(softness)
                if hasattr(gp_st, "softness"):
                    gp_st.softness = softness
                scol = st.get("color", default_col)
                rgba = (float(scol[0]), float(scol[1]), float(scol[2]), 1.0)
                for p_idx, (px, py) in enumerate(pts):
                    if p_idx >= len(gp_st.points):
                        break
                    u = float(p_idx) / float(denom)
                    pt_r = max(0.002, base_r * _taper_factor(u, taper))
                    pt = gp_st.points[p_idx]
                    pt.position = (float(px), float(py), 0.0)
                    if hasattr(pt, "radius"):
                        pt.radius = pt_r
                    if hasattr(pt, "opacity"):
                        pt.opacity = base_op
                    if hasattr(pt, "vertex_color"):
                        pt.vertex_color = rgba
        except Exception:
            pass

    if hasattr(gp_data, "update_tag"):
        try:
            gp_data.update_tag()
        except Exception:
            pass


def _sync_gp_v2_drawing(gp_data, trimmed_strokes: list[dict], stroke_scale: float, opacity_mul: float, default_col) -> None:
    """Rebuild legacy Blender 4.2 GPENCIL drawing strokes from trimmed canonical strokes."""
    gp_lyr = gp_data.layers[0] if len(gp_data.layers) > 0 else gp_data.layers.new("Paint Strokes", set_active=True)
    if hasattr(gp_lyr, "use_lights"):
        gp_lyr.use_lights = False
    if len(gp_lyr.frames) == 0:
        frame = gp_lyr.frames.new(1)
    else:
        frame = gp_lyr.frames[0]

    try:
        frame.clear()
    except Exception:
        pass

    valid = [st for st in trimmed_strokes if len(st.get("points") or []) >= 2]
    for st in valid:
        pts = st["points"]
        n_pts = len(pts)
        denom = max(1, n_pts - 1)
        base_r = max(0.002, float(st.get("radius", 0.08)) * float(stroke_scale))
        base_op = max(0.0, min(1.0, float(st.get("opacity", 1.0)) * float(opacity_mul)))
        softness = max(0.0, min(1.0, float(st.get("softness", 0.0))))
        hardness = max(0.05, min(1.0, 1.0 - softness))
        taper = max(0.0, min(1.0, float(st.get("taper", 0.0))))
        scol = st.get("color", default_col)
        rgba = (float(scol[0]), float(scol[1]), float(scol[2]), float(scol[3]) if len(scol) > 3 else 1.0)
        try:
            gp_st = frame.strokes.new()
            gp_st.line_width = max(1, int(round(base_r * 320.0)))
            if hasattr(gp_st, "material_index"):
                gp_st.material_index = _softness_to_material_slot(softness)
            if hasattr(gp_st, "hardness"):
                gp_st.hardness = hardness
            gp_st.points.add(n_pts)
            for i, (px, py) in enumerate(pts):
                u = float(i) / float(denom)
                pt = gp_st.points[i]
                pt.co = (float(px), float(py), 0.0)
                pt.pressure = _taper_factor(u, taper)
                pt.strength = base_op
                if hasattr(pt, "vertex_color"):
                    pt.vertex_color = rgba
        except Exception:
            pass


def get_trimmed_strokes_for_layer(layer) -> list[dict]:
    """Return the Write-On trimmed strokes for `layer`."""
    strokes = load_strokes(layer)
    if not strokes:
        return []
    return trim_strokes_write_on(
        strokes,
        start_pct=float(getattr(layer, "gp_write_on_start", 0.0)),
        end_pct=float(getattr(layer, "gp_write_on_end", 100.0)),
        offset_pct=float(getattr(layer, "gp_write_on_offset", 0.0)),
        mode=str(getattr(layer, "gp_write_on_mode", "SEQUENTIAL")),
    )


def sync_gp_layer(scene: bpy.types.Scene, layer, update_mask: bool = True) -> None:
    """Sync canonical strokes + Write-On state to the real Blender GP object and mask image."""
    if layer is None or layer.layer_type != "GREASE_PENCIL":
        return
    obj = layer.object_ref
    if obj is None or obj.data is None:
        return

    trimmed = get_trimmed_strokes_for_layer(layer)
    stroke_scale = max(0.05, float(getattr(layer, "gp_stroke_scale", 1.0)))
    opacity_mul = max(0.0, min(1.0, float(getattr(layer, "opacity", 100.0)) / 100.0))
    use_ov = bool(getattr(layer, "gp_use_color_override", False))
    default_col = tuple(getattr(layer, "solid_color", (1.0, 0.35, 0.20, 1.0)))

    # Keep SOLID (slot 0) and feathered LINE TEXTURE (slots 1..4) materials synced to active color
    mat_col = default_col
    if not use_ov and trimmed:
        mat_col = tuple(trimmed[-1].get("color", default_col))
    _ensure_gp_materials(obj.data, layer.uid, mat_col)

    if use_ov:
        trimmed_for_draw = [dict(st, color=list(default_col)) for st in trimmed]
    else:
        trimmed_for_draw = trimmed

    if _is_gp_v3_object(obj):
        _sync_gp_v3_drawing(obj.data, trimmed_for_draw, stroke_scale, opacity_mul, default_col)
    else:
        _sync_gp_v2_drawing(obj.data, trimmed_for_draw, stroke_scale, opacity_mul, default_col)

    if hasattr(obj, "update_tag"):
        try:
            obj.update_tag()
        except Exception:
            pass

    if update_mask and is_layer_used_as_track_matte(scene, layer):
        sync_gp_mask_image(scene, layer, trimmed=trimmed)


# ---------------------------------------------------------------------------
# Brush Presets (After Effects Paint-style quick presets)
# ---------------------------------------------------------------------------

BRUSH_PRESETS = {
    "MARKER": {
        "label": "Marker",
        "size": 0.10,
        "opacity": 100.0,
        "softness": 0.0,
        "taper": 0.0,
        "smoothing": 2,
    },
    "AIRBRUSH": {
        "label": "Airbrush",
        "size": 0.36,
        "opacity": 45.0,
        "softness": 85.0,
        "taper": 15.0,
        "smoothing": 3,
    },
    "CALLIGRAPHY": {
        "label": "Calligraphy",
        "size": 0.14,
        "opacity": 100.0,
        "softness": 5.0,
        "taper": 90.0,
        "smoothing": 3,
    },
    "CHALK": {
        "label": "Chalk",
        "size": 0.20,
        "opacity": 75.0,
        "softness": 45.0,
        "taper": 35.0,
        "smoothing": 1,
    },
}


def apply_brush_preset(scene: bpy.types.Scene, preset_id: str) -> str:
    """Apply a built-in brush preset to `scene.motion_layers` and return its display label."""
    key = str(preset_id or "MARKER").upper()
    spec = BRUSH_PRESETS.get(key)
    if spec is None or scene is None or not hasattr(scene, "motion_layers"):
        return ""
    ml = scene.motion_layers
    ml.gp_brush_size = float(spec["size"])
    ml.gp_brush_opacity = float(spec["opacity"])
    ml.gp_brush_softness = float(spec["softness"])
    ml.gp_brush_taper = float(spec["taper"])
    ml.gp_brush_smoothing = int(spec["smoothing"])
    ml.active_tool = "BRUSH"
    return str(spec["label"])


# ---------------------------------------------------------------------------
# Interactive Paint & Eraser Mutations
# ---------------------------------------------------------------------------

def append_stroke(
    scene: bpy.types.Scene,
    layer,
    points_local: list[tuple[float, float]],
    radius: float = 0.08,
    color=(1.0, 0.35, 0.20, 1.0),
    opacity: float = 1.0,
    smoothing: int = 2,
    softness: float = 0.0,
    taper: float = 0.0,
) -> bool:
    """Append a smoothed freehand stroke to a GREASE_PENCIL layer and sync Blender GP + mask."""
    if layer is None or layer.layer_type != "GREASE_PENCIL" or not points_local:
        return False
    pts = decimate_points(points_local, min_dist=0.012)
    if len(pts) == 1:
        # Single tap dot -> create tiny 2-point stroke so it renders & rasterizes cleanly
        pts = [pts[0], (pts[0][0] + 0.004, pts[0][1])]
    elif smoothing > 0:
        pts = smooth_points(pts, iterations=int(smoothing))

    strokes = load_strokes(layer)
    strokes.append({
        "points": [[round(float(x), 4), round(float(y), 4)] for x, y in pts],
        "radius": round(max(0.005, float(radius)), 4),
        "color": [round(float(c), 4) for c in color[:4]],
        "opacity": round(max(0.0, min(1.0, float(opacity))), 4),
        "softness": round(max(0.0, min(1.0, float(softness))), 4),
        "taper": round(max(0.0, min(1.0, float(taper))), 4),
    })
    save_strokes(layer, strokes)
    sync_gp_layer(scene, layer, update_mask=True)
    return True


def erase_at_local(scene: bpy.types.Scene, layer, lx: float, ly: float, erase_radius: float = 0.25) -> int:
    """Erase stroke points within `erase_radius` of `(lx, ly)` in layer-local space (splitting strokes cleanly!)."""
    if layer is None or layer.layer_type != "GREASE_PENCIL":
        return 0
    strokes = load_strokes(layer)
    if not strokes:
        return 0
    er2 = float(erase_radius) * float(erase_radius)
    new_strokes: list[dict] = []
    removed_pts = 0

    for st in strokes:
        pts = st.get("points") or []
        seg: list = []
        for p in pts:
            dx = float(p[0]) - float(lx)
            dy = float(p[1]) - float(ly)
            if dx * dx + dy * dy <= er2:
                removed_pts += 1
                if len(seg) >= 2:
                    ns = dict(st)
                    ns["points"] = seg
                    new_strokes.append(ns)
                seg = []
            else:
                seg.append(p)
        if len(seg) >= 2:
            ns = dict(st)
            ns["points"] = seg
            new_strokes.append(ns)

    if removed_pts > 0:
        save_strokes(layer, new_strokes)
        sync_gp_layer(scene, layer, update_mask=True)
    return removed_pts


def undo_last_stroke(scene: bpy.types.Scene, layer) -> bool:
    if layer is None or layer.layer_type != "GREASE_PENCIL":
        return False
    strokes = load_strokes(layer)
    if not strokes:
        return False
    strokes.pop()
    save_strokes(layer, strokes)
    sync_gp_layer(scene, layer, update_mask=True)
    return True


def clear_strokes(scene: bpy.types.Scene, layer) -> bool:
    if layer is None or layer.layer_type != "GREASE_PENCIL":
        return False
    save_strokes(layer, [])
    sync_gp_layer(scene, layer, update_mask=True)
    return True


def sync_from_native_gp(scene: bpy.types.Scene, layer) -> int:
    """Import any strokes drawn in Blender's native Grease Pencil Draw Mode into canonical JSON."""
    if layer is None or layer.layer_type != "GREASE_PENCIL" or layer.object_ref is None:
        return 0
    gp_data = layer.object_ref.data
    if gp_data is None or not hasattr(gp_data, "layers") or len(gp_data.layers) == 0:
        return 0

    imported: list[dict] = []
    default_col = list(getattr(layer, "solid_color", (1.0, 0.35, 0.20, 1.0)))
    try:
        gp_lyr = gp_data.layers[0]
        if len(gp_lyr.frames) == 0:
            return 0
        frame = gp_lyr.frames[-1]
        if _is_gp_v3_object(layer.object_ref) and hasattr(frame, "drawing") and frame.drawing is not None:
            for st in frame.drawing.strokes:
                pts = [[round(float(p.position[0]), 4), round(float(p.position[1]), 4)] for p in st.points]
                if len(pts) >= 2:
                    r0 = float(getattr(st.points[0], "radius", 0.08))
                    op0 = float(getattr(st.points[0], "opacity", 1.0))
                    vc = getattr(st.points[0], "vertex_color", None)
                    col = [float(vc[0]), float(vc[1]), float(vc[2]), float(vc[3])] if vc is not None and len(vc) >= 4 else default_col
                    imported.append({"points": pts, "radius": max(0.005, r0), "color": col, "opacity": op0})
        elif hasattr(frame, "strokes"):
            for st in frame.strokes:
                pts = [[round(float(p.co[0]), 4), round(float(p.co[1]), 4)] for p in st.points]
                if len(pts) >= 2:
                    r0 = max(0.005, float(getattr(st, "line_width", 25)) / 320.0)
                    op0 = float(getattr(st.points[0], "strength", 1.0))
                    imported.append({"points": pts, "radius": r0, "color": default_col, "opacity": op0})
    except Exception:
        return 0

    if imported:
        save_strokes(layer, imported)
        sync_gp_layer(scene, layer, update_mask=True)
    return len(imported)


# ---------------------------------------------------------------------------
# Grease Pencil -> Antialiased Alpha/Luma Track Matte Image Rasterizer
# ---------------------------------------------------------------------------

def is_layer_used_as_track_matte(scene: bpy.types.Scene, gp_layer) -> bool:
    """Return True if any layer in `scene` uses `gp_layer` as its Track Matte."""
    if scene is None or gp_layer is None or not hasattr(scene, "motion_layers"):
        return False
    ml = scene.motion_layers
    gp_idx = -1
    for i, l in enumerate(ml.layers):
        if l.uid == gp_layer.uid:
            gp_idx = i
            break
    for i, l in enumerate(ml.layers):
        if l.track_matte_type == "NONE":
            continue
        if l.track_matte_layer_uid:
            if l.track_matte_layer_uid == gp_layer.uid:
                return True
        elif i - 1 == gp_idx:
            return True
    return False


def get_gp_mask_image_name(layer) -> str:
    return f"ML_GPMask_{layer.uid}"


def _comp_dimensions(scene: bpy.types.Scene) -> tuple[float, float]:
    """Return composition plane world width & height (matching layer_manager's 10.0-unit height rig)."""
    rx = max(1, int(getattr(scene.render, "resolution_x", 1920)))
    ry = max(1, int(getattr(scene.render, "resolution_y", 1080)))
    comp_h = 10.0
    comp_w = comp_h * (float(rx) / float(ry))
    return comp_w, comp_h


def _local_pt_to_comp_uv(layer, lx: float, ly: float, comp_w: float, comp_h: float) -> tuple[float, float]:
    """Transform a GP layer-local (lx, ly) point through the layer's 2D transform into comp UV [0..1]x[0..1]."""
    pos = getattr(layer, "position", (0.0, 0.0, 0.0))
    scl = getattr(layer, "scale", (100.0, 100.0, 100.0))
    rot_z = math.radians(float(getattr(layer, "rotation_z", 0.0)))
    sx = float(scl[0]) / 100.0
    sy = float(scl[1]) / 100.0
    x1 = lx * sx
    y1 = ly * sy
    c = math.cos(rot_z)
    s = math.sin(rot_z)
    wx = x1 * c - y1 * s + float(pos[0])
    wy = x1 * s + y1 * c + float(pos[1])
    u = (wx / comp_w) + 0.5
    v = (wy / comp_h) + 0.5
    return u, v


def rasterize_strokes_to_mask_buffer(
    scene: bpy.types.Scene,
    layer,
    trimmed_strokes: list[dict],
    width: int = MASK_TEX_WIDTH,
) -> tuple[int, int, list[float]]:
    """Rasterize Write-On trimmed GP strokes into an antialiased RGBA float pixel buffer in comp UV space."""
    comp_w, comp_h = _comp_dimensions(scene)
    aspect = comp_h / max(1e-5, comp_w)
    w = max(64, int(width))
    h = max(36, int(round(w * aspect)))
    total_px = w * h
    alpha_buf = [0.0] * total_px

    if not trimmed_strokes:
        return w, h, [0.0] * (total_px * 4)

    stroke_scale = max(0.05, float(getattr(layer, "gp_stroke_scale", 1.0)))
    opacity_mul = max(0.0, min(1.0, float(getattr(layer, "opacity", 100.0)) / 100.0))
    feather_norm = max(0.0, float(getattr(layer, "gp_mask_feather", 0.0)))
    scl = getattr(layer, "scale", (100.0, 100.0, 100.0))
    avg_scale = max(0.05, (abs(float(scl[0])) + abs(float(scl[1]))) * 0.005)

    # Softness in pixels (at least 1.5px for crisp antialiasing + user feather)
    aa_px = max(1.5, feather_norm * float(h) * 0.12)
    px_per_world = float(h) / comp_h

    for st in trimmed_strokes:
        pts = st.get("points") or []
        if len(pts) < 2:
            continue
        r_px = max(1.0, float(st.get("radius", 0.08)) * stroke_scale * avg_scale * px_per_world)
        st_op = max(0.0, min(1.0, float(st.get("opacity", 1.0)) * opacity_mul))
        if st_op <= 1e-4:
            continue
        st_soft = max(0.0, min(1.0, float(st.get("softness", 0.0))))
        st_aa_px = max(aa_px, r_px * st_soft * 0.95)
        outer = r_px + st_aa_px * 0.65
        inner = max(0.0, r_px - st_aa_px * 0.85)
        inv_falloff = 1.0 / max(1e-5, outer - inner)

        # Convert stroke points to pixel coordinates once
        p_coords = []
        for lx, ly in pts:
            u, v = _local_pt_to_comp_uv(layer, float(lx), float(ly), comp_w, comp_h)
            p_coords.append((u * w, v * h))

        for i in range(len(p_coords) - 1):
            x0, y0 = p_coords[i]
            x1, y1 = p_coords[i + 1]
            min_x = max(0, int(math.floor(min(x0, x1) - outer)))
            max_x = min(w - 1, int(math.ceil(max(x0, x1) + outer)))
            min_y = max(0, int(math.floor(min(y0, y1) - outer)))
            max_y = min(h - 1, int(math.ceil(max(y0, y1) + outer)))
            if min_x > max_x or min_y > max_y:
                continue

            vx = x1 - x0
            vy = y1 - y0
            vlen2 = vx * vx + vy * vy
            outer2 = outer * outer

            for py in range(min_y, max_y + 1):
                row_off = py * w
                dy0 = (py + 0.5) - y0
                for px in range(min_x, max_x + 1):
                    dx0 = (px + 0.5) - x0
                    if vlen2 <= 1e-6:
                        d2 = dx0 * dx0 + dy0 * dy0
                    else:
                        t = (dx0 * vx + dy0 * vy) / vlen2
                        if t <= 0.0:
                            d2 = dx0 * dx0 + dy0 * dy0
                        elif t >= 1.0:
                            dx1 = (px + 0.5) - x1
                            dy1 = (py + 0.5) - y1
                            d2 = dx1 * dx1 + dy1 * dy1
                        else:
                            cx = dx0 - t * vx
                            cy = dy0 - t * vy
                            d2 = cx * cx + cy * cy
                    if d2 >= outer2:
                        continue
                    d = math.sqrt(d2)
                    if d <= inner:
                        cov = st_op
                    else:
                        u_f = max(0.0, min(1.0, (outer - d) * inv_falloff))
                        # Smoothstep antialiasing
                        cov = st_op * (u_f * u_f * (3.0 - 2.0 * u_f))
                    idx = row_off + px
                    if cov > alpha_buf[idx]:
                        alpha_buf[idx] = cov

    # Pack grayscale RGBA (R=G=B=A=cov) so BOTH Alpha Matte & Luma Matte work identically!
    rgba_buf = [0.0] * (total_px * 4)
    for i, a in enumerate(alpha_buf):
        if a > 0.0:
            j = i * 4
            rgba_buf[j] = a
            rgba_buf[j + 1] = a
            rgba_buf[j + 2] = a
            rgba_buf[j + 3] = a
    return w, h, rgba_buf


def sync_gp_mask_image(scene: bpy.types.Scene, layer, trimmed: list[dict] | None = None, force: bool = False):
    """Create or update the `ML_GPMask_<uid>` Blender Image used when a GP layer is a Track Matte."""
    if layer is None or layer.layer_type != "GREASE_PENCIL":
        return None
    img_name = get_gp_mask_image_name(layer)
    sig = (
        getattr(layer, "gp_strokes_json", ""),
        round(float(getattr(layer, "gp_write_on_start", 0.0)), 3),
        round(float(getattr(layer, "gp_write_on_end", 100.0)), 3),
        round(float(getattr(layer, "gp_write_on_offset", 0.0)), 3),
        str(getattr(layer, "gp_write_on_mode", "SEQUENTIAL")),
        round(float(getattr(layer, "gp_stroke_scale", 1.0)), 3),
        round(float(getattr(layer, "gp_mask_feather", 0.0)), 3),
        round(float(getattr(layer, "opacity", 100.0)), 2),
        tuple(round(float(v), 3) for v in getattr(layer, "position", (0, 0, 0))),
        tuple(round(float(v), 2) for v in getattr(layer, "scale", (100, 100, 100))),
        round(float(getattr(layer, "rotation_z", 0.0)), 2),
    )
    img = bpy.data.images.get(img_name)
    if not force and img is not None and _MASK_SIG_CACHE.get(layer.uid) == sig:
        return img

    if trimmed is None:
        trimmed = get_trimmed_strokes_for_layer(layer)
    w, h, rgba = rasterize_strokes_to_mask_buffer(scene, layer, trimmed, width=MASK_TEX_WIDTH)

    if img is None or (getattr(img, "size", (0, 0))[0] != w or getattr(img, "size", (0, 0))[1] != h):
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass
        img = bpy.data.images.new(name=img_name, width=w, height=h, alpha=True)
    try:
        img.pixels.foreach_set(rgba)
    except Exception:
        try:
            img.pixels[:] = rgba
        except Exception:
            pass
    try:
        if hasattr(img, "update"):
            img.update()
    except Exception:
        pass
    _MASK_SIG_CACHE[layer.uid] = sig
    return img


# ---------------------------------------------------------------------------
# One-Click AE Helpers: Animate Write-On & Use GP as Mask for Layer Below
# ---------------------------------------------------------------------------

def animate_write_on(scene: bpy.types.Scene, layer_index: int, duration_frames: int = 48) -> bool:
    """Keyframe `gp_write_on_end` from 0% at current frame to 100% over `duration_frames`."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if layer.layer_type != "GREASE_PENCIL":
        return False

    f0 = int(scene.frame_current)
    f1 = min(int(scene.frame_end), f0 + max(4, int(duration_frames)))
    if f1 <= f0:
        f1 = f0 + 24

    layer.gp_write_on_start = 0.0
    layer.gp_write_on_end = 0.0
    dp = f'motion_layers.layers[{layer_index}].gp_write_on_end'
    try:
        scene.keyframe_insert(data_path=dp, frame=f0)
    except Exception:
        pass
    layer.gp_write_on_end = 100.0
    try:
        scene.keyframe_insert(data_path=dp, frame=f1)
    except Exception:
        pass
    # Leave playhead at f0 so user can immediately press Space to watch the Write-On!
    layer.gp_write_on_end = 0.0
    layer.expanded = True
    layer.show_write_on = True
    sync_gp_layer(scene, layer, update_mask=True)
    return True


def setup_gp_as_mask_for_layer_below(scene: bpy.types.Scene, gp_layer_index: int, inverted: bool = False) -> tuple[bool, str]:
    """Configure the layer directly below a Grease Pencil layer to use it as an Alpha Track Matte."""
    ml = scene.motion_layers
    if not (0 <= gp_layer_index < len(ml.layers)):
        return False, "No active Paint layer"
    gp_layer = ml.layers[gp_layer_index]
    if gp_layer.layer_type != "GREASE_PENCIL":
        return False, "Active layer is not a Paint / Grease Pencil layer"
    below_idx = gp_layer_index + 1
    if below_idx >= len(ml.layers):
        return False, "Place a layer directly below this Paint layer to mask it"

    target = ml.layers[below_idx]
    target.track_matte_type = "ALPHA_INV" if inverted else "ALPHA"
    target.track_matte_layer_uid = gp_layer.uid
    # Standard After Effects behavior: hide the matte source layer itself so only the masked target shows
    gp_layer.visible = False

    sync_gp_mask_image(scene, gp_layer, force=True)
    from . import effects_engine, layer_manager
    effects_engine.rebuild_layer_material(scene, target)
    layer_manager.sync_all_visibility(scene)
    mode_lbl = "Alpha Inverted Matte" if inverted else "Alpha Matte"
    return True, f"'{gp_layer.name}' -> {mode_lbl} for '{target.name}'"
