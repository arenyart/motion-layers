# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-character Text Animators with Range Selector, Stagger, and Easing curves."""

import math
import bpy


def eval_ease(t: float, ease_type: str = "EASE_OUT") -> float:
    """Evaluate normalized easing function for t in [0, 1]."""
    t = max(0.0, min(1.0, float(t)))
    if ease_type == "LINEAR":
        return t
    if ease_type == "EASE_OUT":
        inv = 1.0 - t
        return 1.0 - inv * inv * inv
    if ease_type == "EASE_IN_OUT":
        if t < 0.5:
            return 4.0 * t * t * t
        inv = -2.0 * t + 2.0
        return 1.0 - (inv * inv * inv) * 0.5
    if ease_type == "BACK_OVERSHOOT":
        c1 = 1.70158
        c3 = c1 + 1.0
        u = t - 1.0
        return 1.0 + c3 * (u ** 3) + c1 * (u ** 2)
    if ease_type == "BOUNCE":
        n1 = 7.5625
        d1 = 2.75
        if t < 1.0 / d1:
            return n1 * t * t
        if t < 2.0 / d1:
            u = t - 1.5 / d1
            return n1 * u * u + 0.75
        if t < 2.5 / d1:
            u = t - 2.25 / d1
            return n1 * u * u + 0.9375
        u = t - 2.625 / d1
        return n1 * u * u + 0.984375
    return t


def compute_char_progress(
    char_index: int,
    total_chars: int,
    frame: float,
    start_frame: float,
    duration_frames: float,
    stagger: float,
    range_start: float = 0.0,
    range_end: float = 100.0,
    range_offset: float = 0.0,
    ease_type: str = "EASE_OUT",
) -> float:
    """Compute eased 0..1 progress for a single character index at a given frame."""
    if total_chars <= 0:
        return 1.0
    duration = max(1.0, float(duration_frames))
    char_norm = char_index / max(1, total_chars - 1) if total_chars > 1 else 0.0

    # Range selector filtering (0..100%)
    rs = (range_start + range_offset) / 100.0
    re = (range_end + range_offset) / 100.0
    lo, hi = min(rs, re), max(rs, re)
    if char_norm < lo or char_norm > hi:
        return 1.0

    stagger = max(0.0, min(0.95, float(stagger)))
    total_stagger_span = duration * stagger
    char_duration = max(1.0, duration - total_stagger_span)
    char_start = start_frame + char_norm * total_stagger_span
    raw_t = (frame - char_start) / char_duration
    return eval_ease(raw_t, ease_type)


def _char_prefix(layer_uid: str) -> str:
    return f"ML_Char_{layer_uid}_"


def get_char_objects(layer) -> list[bpy.types.Object]:
    """Return sorted character child objects belonging to a text layer."""
    prefix = _char_prefix(layer.uid)
    objs = [o for o in bpy.data.objects if o.name.startswith(prefix)]
    objs.sort(key=lambda o: o.get("ml_char_index", 0))
    return objs


def clear_char_objects(layer) -> None:
    """Remove generated per-character objects when animator is disabled or rebuilt."""
    for obj in get_char_objects(layer):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and data.users == 0:
            try:
                bpy.data.curves.remove(data)
            except Exception:
                pass


def rebuild_text_animator(scene: bpy.types.Scene, layer) -> None:
    """Build or remove per-character Font objects parented under the text layer."""
    if layer.layer_type != "TEXT" or layer.object_ref is None:
        return

    clear_char_objects(layer)
    anim = layer.text_animator
    main_obj = layer.object_ref

    if not anim.enabled or anim.preset == "NONE":
        # Restore primary text body
        if main_obj.type == "FONT":
            main_obj.data.body = layer.text_body
        return

    # Hide primary text body cleanly (use empty string so bounding parent stays alive!)
    if main_obj.type == "FONT":
        main_obj.data.body = ""

    from . import layer_manager
    coll = layer_manager.get_or_create_collection(scene)

    text = layer.text_body or ""
    lines = text.splitlines() or [""]
    font_data = main_obj.data.font if main_obj.type == "FONT" else None
    mat = main_obj.data.materials[0] if (main_obj.type == "FONT" and len(main_obj.data.materials) > 0) else None

    char_size = max(0.05, layer.font_size)
    adv_x = char_size * 0.62 * layer.letter_spacing
    line_h = char_size * 1.15 * layer.line_spacing

    # Compute total non-whitespace character count for stagger indexing
    visible_chars = [ch for ch in text if ch not in ("\n", "\r")]
    total_chars = max(1, len(visible_chars))

    global_idx = 0
    num_lines = len(lines)
    for line_idx, line in enumerate(lines):
        line_len = len(line)
        line_w = line_len * adv_x
        if layer.text_align_x == "CENTER":
            start_x = -line_w * 0.5 + adv_x * 0.5
        elif layer.text_align_x == "RIGHT":
            start_x = -line_w + adv_x * 0.5
        else:
            start_x = adv_x * 0.5

        base_y = ((num_lines - 1) * 0.5 - line_idx) * line_h

        for col_idx, ch in enumerate(line):
            if ch == " ":
                global_idx += 1
                continue

            cdata = bpy.data.curves.new(name=f"{_char_prefix(layer.uid)}{global_idx:03d}", type="FONT")
            cdata.align_x = "CENTER"
            cdata.align_y = "CENTER"
            if font_data is not None:
                cdata.font = font_data
            layer_manager.apply_text_style_to_curve(cdata, layer, body_override=ch, is_char_copy=True)
            if mat is not None:
                cdata.materials.append(mat)

            cobj = bpy.data.objects.new(f"{_char_prefix(layer.uid)}{global_idx:03d}", cdata)
            coll.objects.link(cobj)
            cobj.parent = main_obj

            base_x = start_x + col_idx * adv_x
            cobj["ml_char_index"] = global_idx
            cobj["ml_char_total"] = total_chars
            cobj["ml_base_x"] = base_x
            cobj["ml_base_y"] = base_y
            cobj["ml_char_norm"] = (col_idx - (line_len - 1) * 0.5) if line_len > 1 else 0.0
            cobj.location = (base_x, base_y, 0.0)
            global_idx += 1


def evaluate_text_animator(scene: bpy.types.Scene, layer, frame: float) -> None:
    """Update per-character transforms for the active frame."""
    if layer.layer_type != "TEXT":
        return
    anim = layer.text_animator
    if not anim.enabled or anim.preset == "NONE":
        return

    char_objs = get_char_objects(layer)
    if not char_objs:
        return

    preset = anim.preset
    amp = anim.amplitude
    total = len(char_objs)

    for order_i, cobj in enumerate(char_objs):
        bx = float(cobj.get("ml_base_x", 0.0))
        by = float(cobj.get("ml_base_y", 0.0))
        cnorm = float(cobj.get("ml_char_norm", 0.0))

        p = compute_char_progress(
            char_index=order_i,
            total_chars=total,
            frame=frame,
            start_frame=anim.start_frame,
            duration_frames=anim.duration_frames,
            stagger=anim.stagger,
            range_start=anim.range_start,
            range_end=anim.range_end,
            range_offset=anim.range_offset,
            ease_type=anim.ease_type,
        )
        inv = 1.0 - p

        lx, ly, lz = bx, by, 0.0
        rx, ry, rz = 0.0, 0.0, 0.0
        sx, sy, sz = 1.0, 1.0, 1.0
        hidden = False

        if preset == "RISE_UP":
            ly = by - inv * amp * 1.4
            s = max(0.001, p)
            sx = sy = sz = s
            hidden = p <= 0.005
        elif preset == "POP_IN":
            s = max(0.001, p)
            sx = sy = sz = s
            hidden = p <= 0.005
        elif preset == "SLIDE_LEFT":
            lx = bx - inv * amp * 2.5
            hidden = p <= 0.005
        elif preset == "SLIDE_RIGHT":
            lx = bx + inv * amp * 2.5
            hidden = p <= 0.005
        elif preset == "TYPEWRITER":
            hidden = p < 0.5
        elif preset == "FADE_IN":
            s = 0.85 + 0.15 * p
            sx = sy = sz = s
            hidden = p <= 0.01
        elif preset == "WAVE":
            phase = frame * anim.wave_frequency - order_i * 0.55
            ly = by + math.sin(phase) * amp * 0.45 * p
            rz = math.cos(phase) * 0.12 * p
        elif preset == "GLITCH_SCRAMBLE":
            if p < 0.98:
                jitter = math.sin(frame * 17.3 + order_i * 11.1) * inv * amp * 0.6
                jitter_y = math.cos(frame * 23.7 + order_i * 7.3) * inv * amp * 0.35
                lx = bx + jitter
                ly = by + jitter_y
                hidden = (math.sin(frame * 31.0 + order_i * 5.0) < -0.2) and (p < 0.6)
        elif preset == "TRACKING_EXPAND":
            lx = bx + cnorm * anim.tracking * inv * 1.5
            s = max(0.001, p)
            sx = sy = sz = s
            hidden = p <= 0.005
        elif preset == "SPIN_IN":
            ry = inv * math.pi * 0.5
            s = max(0.001, p)
            sx = sy = sz = s
            hidden = p <= 0.005

        cobj.location = (lx, ly, lz)
        cobj.rotation_euler = (rx, ry, rz)
        cobj.scale = (sx, sy, sz)
        cobj.hide_viewport = hidden
        cobj.hide_render = hidden
