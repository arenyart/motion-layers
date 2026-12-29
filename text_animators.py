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


# Accurate proportional character width factors (fraction of font_size) used as fallback
# when Blender has not evaluated font curve bound_box yet (e.g., headless/unit tests)
_NARROW_CHARS = frozenset("ilI1!|.,;:'`")
_SLIM_CHARS = frozenset("fjrt()[]{}\\/-\"")
_WIDE_CHARS = frozenset("MWmw@#%&")


def _fallback_char_width(ch: str, char_size: float) -> float:
    if ch == " ":
        return char_size * 0.28
    if ch in _NARROW_CHARS:
        return char_size * 0.26
    if ch in _SLIM_CHARS:
        return char_size * 0.36
    if ch in _WIDE_CHARS:
        return char_size * 0.84
    if ch.isupper():
        return char_size * 0.64
    return char_size * 0.54


def _measure_local_glyph_width(cobj) -> float:
    """Measure a character FONT object's width in pure local space (immune to parent/layer scale)."""
    bb = getattr(cobj, "bound_box", None)
    if bb is not None and len(bb) >= 8:
        try:
            xs = [float(v[0]) for v in bb]
            w = max(xs) - min(xs)
            if w > 1e-4:
                return w
        except Exception:
            pass
    return 0.0


def rebuild_text_animator(scene: bpy.types.Scene, layer) -> None:
    """Build or remove per-character Font objects parented under the text layer with true proportional kerning & baseline alignment."""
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

    char_size = max(0.05, float(layer.font_size))
    letter_sp = max(0.2, float(getattr(layer, "letter_spacing", 1.0)))
    word_sp = max(0.2, float(getattr(layer, "word_spacing", 1.0)))
    line_sp = max(0.3, float(getattr(layer, "line_spacing", 1.1)))
    line_h = char_size * 1.15 * line_sp
    side_bearing = char_size * 0.095 * letter_sp
    space_adv = char_size * 0.28 * letter_sp * word_sp

    # Compute total non-whitespace character count for stagger indexing
    visible_chars = [ch for ch in text if ch not in ("\n", "\r")]
    total_chars = max(1, len(visible_chars))

    # Pass 1: Create all character objects on a consistent typographic baseline (BOTTOM_BASELINE)
    # so descenders (g, y, p, q), lowercase, capitals, and punctuation (. , -) never jump vertically!
    line_items = []
    global_idx = 0
    for line in lines:
        row = []
        for col_idx, ch in enumerate(line):
            if ch == " ":
                row.append((col_idx, ch, None, global_idx))
                global_idx += 1
                continue

            cdata = bpy.data.curves.new(name=f"{_char_prefix(layer.uid)}{global_idx:03d}", type="FONT")
            cdata.align_x = "CENTER"
            if hasattr(cdata, "align_y"):
                try:
                    cdata.align_y = "BOTTOM_BASELINE"
                except Exception:
                    cdata.align_y = "BOTTOM"
            if font_data is not None:
                cdata.font = font_data
            layer_manager.apply_text_style_to_curve(cdata, layer, body_override=ch, is_char_copy=True)
            if mat is not None:
                cdata.materials.append(mat)

            cobj = bpy.data.objects.new(f"{_char_prefix(layer.uid)}{global_idx:03d}", cdata)
            coll.objects.link(cobj)
            cobj.parent = main_obj
            row.append((col_idx, ch, cobj, global_idx))
            global_idx += 1
        line_items.append(row)

    # Single view_layer update evaluates ALL character Font curves in one pass (<1ms) so bound_box is exact!
    try:
        vl = getattr(bpy.context, "view_layer", None)
        if vl is not None and hasattr(vl, "update"):
            vl.update()
    except Exception:
        pass

    # Pass 2: Place every character using exact proportional glyph widths + matching vertical alignment
    num_lines = len(line_items)
    align_y = str(getattr(layer, "text_align_y", "CENTER"))
    cap_h = char_size * 0.70

    for line_idx, row in enumerate(line_items):
        line_len = len(row)
        advances = []
        for _col_idx, ch, cobj, _gidx in row:
            if cobj is None:
                advances.append(space_adv)
            else:
                gw = _measure_local_glyph_width(cobj)
                if gw > 1e-4:
                    advances.append(gw + side_bearing)
                else:
                    advances.append(_fallback_char_width(ch, char_size) * letter_sp)

        line_w = sum(advances)
        if layer.text_align_x == "CENTER":
            cursor_x = -line_w * 0.5
        elif layer.text_align_x == "RIGHT":
            cursor_x = -line_w
        else:
            cursor_x = 0.0

        if align_y in ("TOP", "TOP_BASELINE"):
            base_y = -cap_h - line_idx * line_h
        elif align_y in ("BOTTOM", "BOTTOM_BASELINE"):
            base_y = (num_lines - 1 - line_idx) * line_h
        else:
            # Vertically center the full cap-height block around y = 0
            base_y = ((num_lines - 1) * 0.5 - line_idx) * line_h - cap_h * 0.5

        for (col_idx, _ch, cobj, gidx), adv in zip(row, advances):
            base_x = cursor_x + adv * 0.5
            cursor_x += adv
            if cobj is None:
                continue
            cobj["ml_char_index"] = gidx
            cobj["ml_char_total"] = total_chars
            cobj["ml_base_x"] = base_x
            cobj["ml_base_y"] = base_y
            cobj["ml_char_norm"] = (col_idx - (line_len - 1) * 0.5) if line_len > 1 else 0.0
            cobj.location = (base_x, base_y, 0.0)


def seed_text_animator_keyframes(scene: bpy.types.Scene, layer_index: int) -> int:
    """Seed editable Range Start (0% -> 100%) keyframes on the Timeline when enabling a Text Animator."""
    if scene is None or not hasattr(scene, "motion_layers"):
        return 0
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return 0
    layer = ml.layers[layer_index]
    if layer.layer_type != "TEXT":
        return 0
    anim = layer.text_animator
    from . import animation, properties
    sub_rs = animation.text_anim_prop_subpath("range_start")
    sub_re = animation.text_anim_prop_subpath("range_end")
    sub_ro = animation.text_anim_prop_subpath("range_offset")
    # Do not overwrite if user already keyframed any range selector property
    if (
        animation.has_property_keyframes(scene, layer_index, sub_rs)
        or animation.has_property_keyframes(scene, layer_index, sub_re)
        or animation.has_property_keyframes(scene, layer_index, sub_ro)
    ):
        return 0

    f0 = int(scene.frame_current)
    dur = max(12, int(getattr(anim, "duration_frames", 30)))
    f1 = f0 + dur
    prev = properties.begin_sync_guard()
    try:
        anim.start_frame = f0
        anim.range_start = 0.0
        anim.range_end = 100.0
        anim.range_offset = 0.0
    finally:
        properties.end_sync_guard(prev)

    inserted = 0
    if animation.insert_layer_keyframe(scene, layer_index, sub_rs, frame=f0):
        inserted += 1
    prev = properties.begin_sync_guard()
    try:
        anim.range_start = 100.0
    finally:
        properties.end_sync_guard(prev)
    if animation.insert_layer_keyframe(scene, layer_index, sub_rs, frame=f1):
        inserted += 1
    # Restore current frame's value cleanly
    prev = properties.begin_sync_guard()
    try:
        anim.range_start = 0.0
    finally:
        properties.end_sync_guard(prev)
    return inserted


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

    # Check if Range Selector (range_start / range_end / range_offset) is keyframed on the Timeline!
    # When keyframed, the keyframed Range Selector directly drives character progress (true AE behavior).
    range_keyed = False
    try:
        ml = getattr(scene, "motion_layers", None)
        if ml is not None:
            l_idx = next((i for i, l in enumerate(ml.layers) if l == layer), -1)
            if l_idx >= 0:
                from . import animation
                ta_anim = animation.get_animated_text_anim_params(scene, l_idx)
                range_keyed = any(p in ta_anim for p in ("range_start", "range_end", "range_offset"))
    except Exception:
        range_keyed = False

    rs_norm = (float(anim.range_start) + float(anim.range_offset)) / 100.0
    re_norm = (float(anim.range_end) + float(anim.range_offset)) / 100.0
    lo_r, hi_r = min(rs_norm, re_norm), max(rs_norm, re_norm)
    stagger_clamped = max(0.0, min(0.95, float(anim.stagger)))
    char_dur_norm = max(1e-4, 1.0 - stagger_clamped)

    for order_i, cobj in enumerate(char_objs):
        bx = float(cobj.get("ml_base_x", 0.0))
        by = float(cobj.get("ml_base_y", 0.0))
        cnorm = float(cobj.get("ml_char_norm", 0.0))

        if range_keyed:
            if hi_r <= lo_r + 1e-4:
                p = 1.0
            else:
                u = order_i / max(1, total - 1) if total > 1 else 0.0
                # Left-to-right reveal as lo_r (Range Start + Offset) sweeps 0.0 -> 1.0
                t_lo = max(0.0, min(1.0, (lo_r - u * stagger_clamped) / char_dur_norm))
                # Right-to-left reveal as hi_r (Range End + Offset) sweeps 1.0 -> 0.0
                u_rev = (1.0 - u) if total > 1 else 0.0
                t_hi = max(0.0, min(1.0, ((1.0 - hi_r) - u_rev * stagger_clamped) / char_dur_norm))
                p = eval_ease(max(t_lo, t_hi), anim.ease_type)
        else:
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
