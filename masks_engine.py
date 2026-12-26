# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Animated Masks Engine:
- Rectangle (with corner roundness), Ellipse, Polygon, Star, and editable Freeform Path masks
- Multiple masks per layer with Add / Subtract / Intersect / None modes + Invert
- Keyframeable Mask Position, Size, Rotation, Feather, Expansion, Opacity, Roundness & Mask Path vertices!
- Fast vectorized NumPy anti-aliased Signed Distance Field (SDF) rasterizer (~1-2ms live per frame!)
- Works universally on Solids, Shapes, Text, Images, Videos, AND Adjustment Layers (via Compositor)!
"""

import json
import math
import uuid
import bpy

from . import properties


MASK_IMG_PREFIX = "ML_MaskTex_"
ADJ_MASK_IMG_PREFIX = "ML_AdjMask_"

# Cached signatures so static frames cost 0ms (uid_key -> tuple)
_MASK_IMG_SIG: dict[str, tuple] = {}

MASK_PARAM_SPECS = (
    ("Mask Path", "path_key_value", "PATH", 1.0, None, None, "Path"),
    ("Mask Position", "position", "VEC2", 0.005, -1.0, 2.0, "{:.2f}"),
    ("Mask Size", "size", "VEC2", 0.005, 0.01, 4.0, "{:.2f}"),
    ("Mask Rotation", "rotation", "FLOAT", 1.0, -3600.0, 3600.0, "{:.1f}\u00b0"),
    ("Mask Feather", "feather", "FLOAT", 0.004, 0.0, 0.5, "{:.3f}"),
    ("Mask Opacity", "opacity", "FLOAT", 1.0, 0.0, 100.0, "{:.0f}%"),
    ("Mask Expansion", "expansion", "FLOAT", 0.004, -0.5, 0.5, "{:.3f}"),
)

MASK_MODE_SHORT = {
    "ADD": "Add",
    "SUBTRACT": "Sub",
    "INTERSECT": "Int",
    "NONE": "None",
}

MASK_MODE_ORDER = ("ADD", "SUBTRACT", "INTERSECT", "NONE")


# ---------------------------------------------------------------------------
# Mask Path JSON & Keyframe Interpolation Helpers
# ---------------------------------------------------------------------------

def default_rect_points(cx: float = 0.5, cy: float = 0.5, w: float = 0.55, h: float = 0.55) -> list[list[float]]:
    hw, hh = w * 0.5, h * 0.5
    return [
        [cx - hw, cy - hh],
        [cx + hw, cy - hh],
        [cx + hw, cy + hh],
        [cx - hw, cy + hh],
    ]


def parse_path_points(mask) -> list[list[float]]:
    raw = getattr(mask, "path_json", "") or ""
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, list) and len(data) >= 3:
                pts = [[float(p[0]), float(p[1])] for p in data if isinstance(p, (list, tuple)) and len(p) >= 2]
                if len(pts) >= 3:
                    return pts
        except Exception:
            pass
    cx, cy = float(mask.position[0]), float(mask.position[1])
    w, h = float(mask.size[0]), float(mask.size[1])
    return default_rect_points(cx, cy, w, h)


def set_path_points(mask, pts: list) -> None:
    clean = [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in pts]
    mask.path_json = json.dumps(clean, separators=(",", ":"))


def parse_path_keyframes(mask) -> dict[int, list[list[float]]]:
    raw = getattr(mask, "path_keyframes_json", "") or ""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {}
        out: dict[int, list[list[float]]] = {}
        for k, v in data.items():
            if isinstance(v, list) and len(v) >= 3:
                pts = [[float(p[0]), float(p[1])] for p in v if isinstance(p, (list, tuple)) and len(p) >= 2]
                if len(pts) >= 3:
                    out[int(round(float(k)))] = pts
        return out
    except Exception:
        return {}


def save_path_keyframes(mask, kfs: dict[int, list[list[float]]]) -> None:
    if not kfs:
        mask.path_keyframes_json = ""
        return
    clean = {
        str(int(f)): [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in pts]
        for f, pts in sorted(kfs.items())
    }
    mask.path_keyframes_json = json.dumps(clean, separators=(",", ":"))


def _resample_polygon(pts: list[list[float]], target_n: int) -> list[list[float]]:
    """Resample a closed polygon uniformly by perimeter to target_n vertices for smooth morphing."""
    n = len(pts)
    if n == target_n or n < 3 or target_n < 3:
        return [list(p) for p in pts]
    seg_lens = []
    total = 0.0
    for i in range(n):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        seg_lens.append(d)
        total += d
    if total <= 1e-8:
        return [list(pts[0]) for _ in range(target_n)]
    out = []
    for k in range(target_n):
        target_d = (k / float(target_n)) * total
        acc = 0.0
        for i in range(n):
            sl = seg_lens[i]
            if acc + sl >= target_d or i == n - 1:
                t = ((target_d - acc) / sl) if sl > 1e-8 else 0.0
                t = max(0.0, min(1.0, t))
                p0 = pts[i]
                p1 = pts[(i + 1) % n]
                out.append([p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t])
                break
            acc += sl
    return out


def interpolate_path_at_frame(mask, frame: float) -> list[list[float]]:
    """Evaluate keyframed freeform Mask Path vertices at a given frame (with smooth interpolation)."""
    kfs = parse_path_keyframes(mask)
    if not kfs:
        return parse_path_points(mask)
    frames = sorted(kfs.keys())
    f = float(frame)
    if f <= frames[0]:
        return [list(p) for p in kfs[frames[0]]]
    if f >= frames[-1]:
        return [list(p) for p in kfs[frames[-1]]]
    f0 = frames[0]
    f1 = frames[-1]
    for i in range(len(frames) - 1):
        if frames[i] <= f <= frames[i + 1]:
            f0, f1 = frames[i], frames[i + 1]
            break
    span = max(1e-6, float(f1 - f0))
    t = max(0.0, min(1.0, (f - f0) / span))
    # Smooth cubic Hermite ease for organic After Effects-like path morphing
    t_ease = t * t * (3.0 - 2.0 * t)
    p0 = kfs[f0]
    p1 = kfs[f1]
    if len(p0) != len(p1):
        n = max(len(p0), len(p1))
        p0 = _resample_polygon(p0, n)
        p1 = _resample_polygon(p1, n)
    return [
        [a[0] + (b[0] - a[0]) * t_ease, a[1] + (b[1] - a[1]) * t_ease]
        for a, b in zip(p0, p1)
    ]


def evaluate_layer_mask_paths(layer, frame: float) -> bool:
    """Update CUSTOM mask path_json from keyframed poses at `frame`. Returns True if any mask changed."""
    masks = getattr(layer, "masks", None)
    if not masks:
        return False
    changed = False
    prev = properties.begin_sync_guard()
    try:
        for mask in masks:
            if mask.shape_type == "CUSTOM" and mask.path_keyframes_json:
                pts = interpolate_path_at_frame(mask, frame)
                new_json = json.dumps([[round(p[0], 5), round(p[1], 5)] for p in pts], separators=(",", ":"))
                if mask.path_json != new_json:
                    mask.path_json = new_json
                    changed = True
    finally:
        properties.end_sync_guard(prev)
    return changed


def set_path_keyframe(scene, layer_index: int, mask_index: int, frame: int | None = None) -> bool:
    """Save the current Mask Path vertices as a keyframe at `frame` and insert a Blender timeline marker key."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if not (0 <= mask_index < len(layer.masks)):
        return False
    mask = layer.masks[mask_index]
    f = int(scene.frame_current if frame is None else frame)
    converted = False
    if mask.shape_type != "CUSTOM":
        convert_mask_to_custom(scene, layer, mask_index, rebuild=False)
        converted = True
    kfs = parse_path_keyframes(mask)
    kfs[f] = parse_path_points(mask)
    prev = properties.begin_sync_guard()
    try:
        save_path_keyframes(mask, kfs)
        mask.path_key_value = float(len(kfs))
    finally:
        properties.end_sync_guard(prev)
    from . import animation
    sub = animation.mask_prop_subpath(mask_index, "path_key_value")
    ok = animation.insert_layer_keyframe(scene, layer_index, sub, frame=f)
    if converted:
        sync_layer_masks_live(scene, layer, frame=f)
    return ok


def delete_path_keyframe(scene, layer_index: int, mask_index: int, frame: int | None = None) -> bool:
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if not (0 <= mask_index < len(layer.masks)):
        return False
    mask = layer.masks[mask_index]
    f = int(scene.frame_current if frame is None else frame)
    kfs = parse_path_keyframes(mask)
    if f in kfs:
        del kfs[f]
        prev = properties.begin_sync_guard()
        try:
            save_path_keyframes(mask, kfs)
        finally:
            properties.end_sync_guard(prev)
    from . import animation
    sub = animation.mask_prop_subpath(mask_index, "path_key_value")
    return animation.delete_layer_keyframe_at_frame(scene, layer_index, sub, frame=f)


def toggle_path_stopwatch(scene, layer_index: int, mask_index: int) -> bool:
    """Toggle Mask Path animation on/off (AE stopwatch behavior)."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if not (0 <= mask_index < len(layer.masks)):
        return False
    mask = layer.masks[mask_index]
    from . import animation
    sub = animation.mask_prop_subpath(mask_index, "path_key_value")
    if animation.has_property_keyframes(scene, layer_index, sub) or bool(mask.path_keyframes_json):
        # Clear all path keyframes
        prev = properties.begin_sync_guard()
        try:
            mask.path_keyframes_json = ""
        finally:
            properties.end_sync_guard(prev)
        animation.toggle_property_stopwatch(scene, layer_index, sub)
        return False
    set_path_keyframe(scene, layer_index, mask_index, scene.frame_current)
    return True


def move_path_keyframe(mask, old_frame: int, new_frame: int) -> bool:
    """Synchronize path_keyframes_json when dragging a Mask Path keyframe diamond on the Timeline."""
    if old_frame == new_frame or not mask.path_keyframes_json:
        return False
    kfs = parse_path_keyframes(mask)
    if old_frame in kfs:
        pts = kfs.pop(old_frame)
        kfs[int(new_frame)] = pts
        prev = properties.begin_sync_guard()
        try:
            save_path_keyframes(mask, kfs)
        finally:
            properties.end_sync_guard(prev)
        return True
    return False


# ---------------------------------------------------------------------------
# Mask Geometry & Viewer Outline / Handles (Normalized 0..1 Space)
# ---------------------------------------------------------------------------

def _rotate_uv(u: float, v: float, cx: float, cy: float, angle_deg: float) -> tuple[float, float]:
    if abs(angle_deg) < 1e-6:
        return (u, v)
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    dx, dy = u - cx, v - cy
    return (cx + dx * ca - dy * sa, cy + dx * sa + dy * ca)


def get_mask_outline_points(mask, frame: float | None = None, segments: int = 40) -> list[tuple[float, float]]:
    """Return closed 2D outline polygon vertices in normalized (0..1, 0..1) mask space."""
    st = mask.shape_type
    cx, cy = float(mask.position[0]), float(mask.position[1])
    w, h = max(0.005, float(mask.size[0])), max(0.005, float(mask.size[1]))
    hw, hh = w * 0.5, h * 0.5
    rot = float(mask.rotation)

    if st == "CUSTOM":
        pts = interpolate_path_at_frame(mask, frame) if (frame is not None and mask.path_keyframes_json) else parse_path_points(mask)
        return [(float(p[0]), float(p[1])) for p in pts]

    if st == "RECT":
        r = max(0.0, min(1.0, float(mask.roundness))) * min(hw, hh)
        if r <= 1e-4:
            raw = [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)]
        else:
            raw = []
            corners = [
                (cx + hw - r, cy - hh + r, -math.pi * 0.5, 0.0),
                (cx + hw - r, cy + hh - r, 0.0, math.pi * 0.5),
                (cx - hw + r, cy + hh - r, math.pi * 0.5, math.pi),
                (cx - hw + r, cy - hh + r, math.pi, math.pi * 1.5),
            ]
            steps = max(3, segments // 8)
            for ccx, ccy, a0, a1 in corners:
                for k in range(steps + 1):
                    a = a0 + (a1 - a0) * (k / float(steps))
                    raw.append((ccx + math.cos(a) * r, ccy + math.sin(a) * r))
        return [_rotate_uv(x, y, cx, cy, rot) for x, y in raw]

    if st == "ELLIPSE":
        n = max(16, int(segments))
        raw = [
            (cx + math.cos(math.tau * i / n) * hw, cy + math.sin(math.tau * i / n) * hh)
            for i in range(n)
        ]
        return [_rotate_uv(x, y, cx, cy, rot) for x, y in raw]

    if st == "POLYGON":
        n = max(3, int(mask.sides))
        raw = [
            (cx + math.cos(math.pi * 0.5 + math.tau * i / n) * hw,
             cy + math.sin(math.pi * 0.5 + math.tau * i / n) * hh)
            for i in range(n)
        ]
        return [_rotate_uv(x, y, cx, cy, rot) for x, y in raw]

    # STAR
    pts_n = max(3, int(mask.sides))
    inner = max(0.12, min(0.92, float(mask.roundness) if float(mask.roundness) > 0.05 else 0.45))
    raw = []
    for i in range(pts_n * 2):
        a = math.pi * 0.5 + math.pi * i / pts_n
        rad_mul = 1.0 if (i % 2 == 0) else inner
        raw.append((cx + math.cos(a) * hw * rad_mul, cy + math.sin(a) * hh * rad_mul))
    return [_rotate_uv(x, y, cx, cy, rot) for x, y in raw]


def get_mask_handles(mask, frame: float | None = None) -> list[dict]:
    """Return interactive handle dicts in normalized (0..1) UV space for the Viewer HUD."""
    st = mask.shape_type
    if st == "CUSTOM":
        pts = get_mask_outline_points(mask, frame=frame)
        handles = [
            {"kind": "VERTEX", "index": i, "u": p[0], "v": p[1]}
            for i, p in enumerate(pts)
        ]
        if pts:
            cu = sum(p[0] for p in pts) / len(pts)
            cv = sum(p[1] for p in pts) / len(pts)
            handles.append({"kind": "CENTER", "index": -1, "u": cu, "v": cv})
        return handles

    cx, cy = float(mask.position[0]), float(mask.position[1])
    hw = max(0.005, float(mask.size[0]) * 0.5)
    hh = max(0.005, float(mask.size[1]) * 0.5)
    rot = float(mask.rotation)
    corners = [
        ("CORNER", 0, cx - hw, cy - hh),
        ("CORNER", 1, cx + hw, cy - hh),
        ("CORNER", 2, cx + hw, cy + hh),
        ("CORNER", 3, cx - hw, cy + hh),
        ("EDGE_Y", 4, cx, cy - hh),
        ("EDGE_Y", 5, cx, cy + hh),
        ("EDGE_X", 6, cx - hw, cy),
        ("EDGE_X", 7, cx + hw, cy),
    ]
    handles = []
    for kind, idx, u, v in corners:
        ru, rv = _rotate_uv(u, v, cx, cy, rot)
        handles.append({"kind": kind, "index": idx, "u": ru, "v": rv})
    handles.append({"kind": "CENTER", "index": -1, "u": cx, "v": cy})
    return handles


# ---------------------------------------------------------------------------
# Mask Lifecycle (Add / Remove / Convert / Duplicate)
# ---------------------------------------------------------------------------

def has_active_masks(layer) -> bool:
    masks = getattr(layer, "masks", None)
    if not masks:
        return False
    return any(m.enabled and m.mode != "NONE" for m in masks)


def add_mask(
    scene,
    layer,
    shape_type: str = "RECT",
    position: tuple[float, float] = (0.5, 0.5),
    size: tuple[float, float] = (0.55, 0.55),
    points: list | None = None,
    mode: str = "ADD",
    name: str | None = None,
):
    """Create a new animated Mask on `layer`, expand Masks in Timeline, and sync shader/compositor."""
    idx_num = len(layer.masks) + 1
    prev = properties.begin_sync_guard()
    try:
        m = layer.masks.add()
        m.uid = uuid.uuid4().hex[:8]
        m.name = name or f"Mask {idx_num}"
        m.shape_type = shape_type
        m.mode = mode
        m.enabled = True
        m.expanded = True
        m.inverted = False
        m.color = properties.MASK_COLOR_PALETTE[(idx_num - 1) % len(properties.MASK_COLOR_PALETTE)]
        m.position = (float(position[0]), float(position[1]))
        m.size = (max(0.02, float(size[0])), max(0.02, float(size[1])))
        m.rotation = 0.0
        m.feather = 0.0
        m.expansion = 0.0
        m.opacity = 100.0
        m.roundness = 0.45 if shape_type == "STAR" else 0.0
        m.sides = 5 if shape_type in ("STAR", "POLYGON") else 6
        if shape_type == "CUSTOM":
            pts = points if (points and len(points) >= 3) else default_rect_points(position[0], position[1], size[0], size[1])
            set_path_points(m, pts)
        layer.active_mask_index = len(layer.masks) - 1
        layer.show_masks = True
        layer.expanded = True
    finally:
        properties.end_sync_guard(prev)

    from . import effects_engine
    effects_engine.rebuild_layer_material(scene, layer)
    return m


def remove_mask(scene, layer, mask_index: int) -> bool:
    """Remove a mask from `layer`, remap remaining mask F-Curves, and rebuild shader/compositor."""
    if not (0 <= mask_index < len(layer.masks)):
        return False
    from . import animation, effects_engine, layer_manager
    old_cnt = len(layer.masks)
    li = layer_manager.get_layer_index(scene, layer)
    layer.masks.remove(mask_index)
    if li >= 0:
        animation.remap_mask_fcurves_for_remove(scene, li, old_cnt, mask_index)
    layer.active_mask_index = min(mask_index, max(0, len(layer.masks) - 1))
    if len(layer.masks) == 0:
        _MASK_IMG_SIG.pop(f"{MASK_IMG_PREFIX}{layer.uid}", None)
        _MASK_IMG_SIG.pop(f"{ADJ_MASK_IMG_PREFIX}{layer.uid}", None)
    effects_engine.rebuild_layer_material(scene, layer)
    return True


def convert_mask_to_custom(scene, layer, mask_index: int, rebuild: bool = True) -> bool:
    """Convert a parametric mask (Rect/Ellipse/Polygon/Star) into an editable Freeform Path mask."""
    if not (0 <= mask_index < len(layer.masks)):
        return False
    m = layer.masks[mask_index]
    if m.shape_type == "CUSTOM":
        return True
    segs = 8 if m.shape_type == "ELLIPSE" else (4 if m.shape_type == "RECT" else 16)
    pts = get_mask_outline_points(m, segments=segs)
    prev = properties.begin_sync_guard()
    try:
        set_path_points(m, pts)
        m.shape_type = "CUSTOM"
        m.rotation = 0.0
    finally:
        properties.end_sync_guard(prev)
    if rebuild:
        sync_layer_masks_live(scene, layer)
    return True


def copy_layer_masks(src_layer, dst_layer) -> None:
    """Duplicate all masks from src_layer onto dst_layer (used by duplicate_layer / split_layer)."""
    if not getattr(src_layer, "masks", None):
        return
    prev = properties.begin_sync_guard()
    try:
        for sm in src_layer.masks:
            dm = dst_layer.masks.add()
            dm.uid = uuid.uuid4().hex[:8]
            for attr in (
                "name", "enabled", "expanded", "shape_type", "mode", "inverted", "color",
                "position", "size", "rotation", "feather", "expansion", "opacity",
                "roundness", "sides", "path_json", "path_keyframes_json", "path_key_value",
            ):
                try:
                    val = getattr(sm, attr)
                    setattr(dm, attr, tuple(val) if hasattr(val, "__iter__") and not isinstance(val, str) else val)
                except Exception:
                    pass
        dst_layer.active_mask_index = min(src_layer.active_mask_index, max(0, len(dst_layer.masks) - 1))
        dst_layer.show_masks = src_layer.show_masks
    finally:
        properties.end_sync_guard(prev)


# ---------------------------------------------------------------------------
# Fast Vectorized Anti-Aliased SDF Mask Rasterizer (NumPy + Pure Python fallback)
# ---------------------------------------------------------------------------

def _layer_masks_signature(layer, frame: float | None = None) -> tuple:
    items = []
    for m in getattr(layer, "masks", ()):
        if not m.enabled or m.mode == "NONE":
            continue
        pjson = m.path_json if m.shape_type == "CUSTOM" else ""
        if m.shape_type == "CUSTOM" and frame is not None and m.path_keyframes_json:
            pts = interpolate_path_at_frame(m, frame)
            pjson = tuple((round(p[0], 4), round(p[1], 4)) for p in pts)
        items.append((
            m.uid, m.shape_type, m.mode, bool(m.inverted),
            round(float(m.position[0]), 4), round(float(m.position[1]), 4),
            round(float(m.size[0]), 4), round(float(m.size[1]), 4),
            round(float(m.rotation), 3), round(float(m.feather), 4),
            round(float(m.expansion), 4), round(float(m.opacity), 2),
            round(float(m.roundness), 4), int(m.sides), pjson,
        ))
    return tuple(items)


def _eval_mask_alpha_numpy(masks, w: int, h: int, frame: float | None = None):
    """Evaluate stacked multi-mask anti-aliased alpha matte in pure vectorized NumPy (~1.5ms)."""
    import numpy as np

    xs = (np.arange(w, dtype=np.float32) + 0.5) / float(w)
    ys = (np.arange(h, dtype=np.float32) + 0.5) / float(h)
    ux, vy = np.meshgrid(xs, ys)
    px_aa = 1.5 / float(max(w, h))

    active = [m for m in masks if m.enabled and m.mode != "NONE"]
    if not active:
        return np.ones((h, w), dtype=np.float32)

    # Exact AE behavior: if first active mask is ADD, start from 0.0; if SUBTRACT/INTERSECT, start from 1.0!
    acc = np.zeros((h, w), dtype=np.float32) if active[0].mode == "ADD" else np.ones((h, w), dtype=np.float32)

    for m in active:
        st = m.shape_type
        cx, cy = float(m.position[0]), float(m.position[1])
        mw = max(0.004, float(m.size[0]))
        mh = max(0.004, float(m.size[1]))
        hw, hh = mw * 0.5, mh * 0.5
        rot = float(m.rotation)
        exp = float(m.expansion)
        feath = max(px_aa, float(m.feather))
        op = max(0.0, min(1.0, float(m.opacity) / 100.0))

        if st == "RECT":
            dx = ux - cx
            dy = vy - cy
            if abs(rot) > 1e-4:
                rad = math.radians(-rot)
                ca, sa = math.cos(rad), math.sin(rad)
                rx = dx * ca - dy * sa
                ry = dx * sa + dy * ca
            else:
                rx, ry = dx, dy
            r = max(0.0, min(1.0, float(m.roundness))) * min(hw, hh)
            qx = np.abs(rx) - (hw - r)
            qy = np.abs(ry) - (hh - r)
            outside = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0))
            inside = np.minimum(np.maximum(qx, qy), 0.0)
            sd = outside + inside - r - exp

        elif st == "ELLIPSE":
            dx = ux - cx
            dy = vy - cy
            if abs(rot) > 1e-4:
                rad = math.radians(-rot)
                ca, sa = math.cos(rad), math.sin(rad)
                rx = dx * ca - dy * sa
                ry = dx * sa + dy * ca
            else:
                rx, ry = dx, dy
            # Normalized ellipse distance scaled by harmonic/min radius for uniform world feathering
            nx = rx / hw
            ny = ry / hh
            rad_n = np.hypot(nx, ny)
            scale_r = min(hw, hh)
            sd = (rad_n - 1.0) * scale_r - exp

        else:
            # POLYGON, STAR, or CUSTOM Freeform Path — exact signed distance to arbitrary N-vertex polygon!
            pts = get_mask_outline_points(m, frame=frame, segments=24)
            n = len(pts)
            min_d2 = np.full((h, w), 1e9, dtype=np.float32)
            inside_mask = np.zeros((h, w), dtype=bool)
            for i in range(n):
                ax, ay = float(pts[i][0]), float(pts[i][1])
                bx, by = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
                ex, ey = bx - ax, by - ay
                wx, wy = ux - ax, vy - ay
                denom = ex * ex + ey * ey
                if denom > 1e-10:
                    t = np.clip((wx * ex + wy * ey) / denom, 0.0, 1.0)
                else:
                    t = 0.0
                px_d = wx - ex * t
                py_d = wy - ey * t
                d2 = px_d * px_d + py_d * py_d
                min_d2 = np.minimum(min_d2, d2)

                # Even-odd raycast parity test (handles arbitrary concave stars & freeform masks!)
                cond_y = (ay > vy) != (by > vy)
                if abs(by - ay) > 1e-10:
                    x_int = ax + (vy - ay) * (bx - ax) / (by - ay)
                    inside_mask ^= (cond_y & (ux < x_int))

            dist = np.sqrt(min_d2)
            sd = np.where(inside_mask, -dist, dist) - exp

        # Smoothstep anti-aliased / feathered coverage: sd <= -feath -> 1.0, sd >= +feath -> 0.0
        t_cov = np.clip((feath - sd) / max(1e-6, 2.0 * feath), 0.0, 1.0)
        cov = t_cov * t_cov * (3.0 - 2.0 * t_cov)

        if m.inverted:
            cov = 1.0 - cov
        cov = cov * op

        if m.mode == "ADD":
            acc = np.maximum(acc, cov)
        elif m.mode == "SUBTRACT":
            acc = np.clip(acc - cov, 0.0, 1.0)
        elif m.mode == "INTERSECT":
            acc = np.minimum(acc, cov)

    return np.clip(acc, 0.0, 1.0)


def _eval_mask_alpha_python(masks, w: int, h: int, frame: float | None = None):
    """Pure-Python fallback rasterizer (used only in minimal test environments without NumPy)."""
    import array
    active = [m for m in masks if m.enabled and m.mode != "NONE"]
    if not active:
        return array.array("f", [1.0]) * (w * h * 4)
    polys = [get_mask_outline_points(m, frame=frame, segments=20) for m in active]
    out = array.array("f", [1.0]) * (w * h * 4)
    px_aa = 1.5 / float(max(w, h))
    init_v = 0.0 if active[0].mode == "ADD" else 1.0
    for yi in range(h):
        vy = (yi + 0.5) / float(h)
        row_off = yi * w * 4
        for xi in range(w):
            ux = (xi + 0.5) / float(w)
            acc = init_v
            for m, pts in zip(active, polys):
                min_d2 = 1e9
                inside = False
                n = len(pts)
                for i in range(n):
                    ax, ay = pts[i]
                    bx, by = pts[(i + 1) % n]
                    ex, ey = bx - ax, by - ay
                    wx, wy = ux - ax, vy - ay
                    denom = ex * ex + ey * ey
                    t = max(0.0, min(1.0, (wx * ex + wy * ey) / denom)) if denom > 1e-10 else 0.0
                    d2 = (wx - ex * t) ** 2 + (wy - ey * t) ** 2
                    if d2 < min_d2:
                        min_d2 = d2
                    if ((ay > vy) != (by > vy)) and abs(by - ay) > 1e-10:
                        if ux < ax + (vy - ay) * (bx - ax) / (by - ay):
                            inside = not inside
                d = math.sqrt(min_d2)
                sd = (-d if inside else d) - float(m.expansion)
                feath = max(px_aa, float(m.feather))
                tc = max(0.0, min(1.0, (feath - sd) / max(1e-6, 2.0 * feath)))
                cov = tc * tc * (3.0 - 2.0 * tc)
                if m.inverted:
                    cov = 1.0 - cov
                cov *= max(0.0, min(1.0, float(m.opacity) / 100.0))
                if m.mode == "ADD":
                    acc = max(acc, cov)
                elif m.mode == "SUBTRACT":
                    acc = max(0.0, acc - cov)
                elif m.mode == "INTERSECT":
                    acc = min(acc, cov)
            idx = row_off + xi * 4
            out[idx] = acc
            out[idx + 1] = acc
            out[idx + 2] = acc
            out[idx + 3] = 1.0
    return out


def render_layer_mask_image(scene, layer, frame: float | None = None, for_compositor: bool = False):
    """Create or update the live GPU mask alpha image datablock for `layer` (~1.5ms)."""
    images = getattr(bpy.data, "images", None)
    if images is None or not hasattr(images, "new"):
        return None
    prefix = ADJ_MASK_IMG_PREFIX if for_compositor else MASK_IMG_PREFIX
    img_name = f"{prefix}{layer.uid}"
    w, h = (320, 180) if for_compositor else (256, 256)

    sig = _layer_masks_signature(layer, frame=frame)
    img = images.get(img_name)
    if img is not None and _MASK_IMG_SIG.get(img_name) == sig and getattr(img, "has_data", True):
        return img

    if img is None:
        try:
            img = images.new(img_name, width=w, height=h, alpha=False)
        except Exception:
            return None

    # CRITICAL: In Blender, assigning colorspace_settings.name reloads/wipes unpacked generated image pixels!
    # Always set Non-Color BEFORE foreach_set and only if not already Non-Color.
    try:
        cs = getattr(img, "colorspace_settings", None)
        if cs is not None and getattr(cs, "name", "") != "Non-Color":
            cs.name = "Non-Color"
    except Exception:
        pass

    try:
        import numpy as np
        alpha = _eval_mask_alpha_numpy(layer.masks, w, h, frame=frame)
        buf = np.ones((h, w, 4), dtype=np.float32)
        buf[:, :, 0] = alpha
        buf[:, :, 1] = alpha
        buf[:, :, 2] = alpha
        img.pixels.foreach_set(buf.ravel())
    except Exception:
        pix = _eval_mask_alpha_python(layer.masks, w, h, frame=frame)
        try:
            img.pixels.foreach_set(pix)
        except Exception:
            pass

    try:
        img.update()
    except Exception:
        pass

    _MASK_IMG_SIG[img_name] = sig
    return img


def eval_mask_alpha_at_uv(layer, u: float, v: float, frame: float | None = None) -> float:
    """Exact point evaluation of a layer's stacked masks at normalized UV (u, v) — great for tests & hit checks."""
    active = [m for m in getattr(layer, "masks", ()) if m.enabled and m.mode != "NONE"]
    if not active:
        return 1.0
    acc = 0.0 if active[0].mode == "ADD" else 1.0
    for m in active:
        pts = get_mask_outline_points(m, frame=frame, segments=32)
        min_d2 = 1e9
        inside = False
        n = len(pts)
        for i in range(n):
            ax, ay = pts[i]
            bx, by = pts[(i + 1) % n]
            ex, ey = bx - ax, by - ay
            wx, wy = u - ax, v - ay
            denom = ex * ex + ey * ey
            t = max(0.0, min(1.0, (wx * ex + wy * ey) / denom)) if denom > 1e-10 else 0.0
            d2 = (wx - ex * t) ** 2 + (wy - ey * t) ** 2
            if d2 < min_d2:
                min_d2 = d2
            if ((ay > v) != (by > v)) and abs(by - ay) > 1e-10:
                if u < ax + (v - ay) * (bx - ax) / (by - ay):
                    inside = not inside
        d = math.sqrt(min_d2)
        sd = (-d if inside else d) - float(m.expansion)
        feath = max(0.002, float(m.feather))
        tc = max(0.0, min(1.0, (feath - sd) / max(1e-6, 2.0 * feath)))
        cov = tc * tc * (3.0 - 2.0 * tc)
        if m.inverted:
            cov = 1.0 - cov
        cov *= max(0.0, min(1.0, float(m.opacity) / 100.0))
        if m.mode == "ADD":
            acc = max(acc, cov)
        elif m.mode == "SUBTRACT":
            acc = max(0.0, acc - cov)
        elif m.mode == "INTERSECT":
            acc = min(acc, cov)
    return max(0.0, min(1.0, acc))


# ---------------------------------------------------------------------------
# Shader & Live Frame Sync Hooks
# ---------------------------------------------------------------------------

def apply_layer_masks_shader(scene, nodes, links, layer, mask_uv_socket, alpha_out):
    """Multiply `alpha_out` by the layer's live GPU mask texture inside its Shader Node Tree."""
    if not has_active_masks(layer):
        return alpha_out
    img = render_layer_mask_image(scene, layer, frame=scene.frame_current, for_compositor=False)
    if img is None:
        return alpha_out
    tex = nodes.new("ShaderNodeTexImage")
    tex.name = "ML_MaskTex"
    tex.image = img
    tex.extension = "EXTEND"
    links.new(mask_uv_socket, tex.inputs["Vector"])

    mul = nodes.new("ShaderNodeMath")
    mul.name = "ML_MaskAlphaMul"
    mul.operation = "MULTIPLY"
    mul.use_clamp = True
    links.new(alpha_out, mul.inputs[0])
    links.new(tex.outputs["Color"], mul.inputs[1])
    return mul.outputs[0]


def sync_layer_masks_live(scene, layer, frame: float | None = None) -> None:
    """Fast live sync on mask edit or frame change: updates pixels in ~1.5ms if wired, or rebuilds if topology changed."""
    if scene is None or layer is None:
        return
    f = scene.frame_current if frame is None else frame
    evaluate_layer_mask_paths(layer, f)

    from . import effects_engine
    active = has_active_masks(layer)

    if layer.layer_type == "ADJUSTMENT":
        if active:
            render_layer_mask_image(scene, layer, frame=f, for_compositor=True)
        # Check if compositor already has our mask image node for this layer
        tree = getattr(scene, "compositing_node_group", None) if hasattr(scene, "compositing_node_group") else (
            getattr(scene, "node_tree", None) if getattr(scene, "use_nodes", False) else None
        )
        has_node = (tree is not None and any(getattr(n, "name", "") == f"ML_AdjMaskNode_{layer.uid}" for n in tree.nodes))
        if bool(active) != bool(has_node):
            effects_engine.sync_adjustment_compositor(scene, frame=int(round(f)))
        return

    mat = bpy.data.materials.get(f"ML_Mat_{layer.uid}")
    has_node = (mat is not None and mat.node_tree is not None and mat.node_tree.nodes.get("ML_MaskTex") is not None)
    if active and has_node:
        # Fast path: only update the pixel buffer (ZERO shader rebuild!)
        render_layer_mask_image(scene, layer, frame=f, for_compositor=False)
    elif bool(active) != bool(has_node):
        effects_engine.rebuild_layer_material(scene, layer)
