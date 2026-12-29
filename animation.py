# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified Blender keyframe engine, Easy Ease (F9), and 16 one-click Animation Presets."""

import re
import uuid
import bpy

from . import compat

_LAYER_DP_RE = re.compile(r"^motion_layers\.layers\[(\d+)\](.*)$")
_EFFECT_DP_RE = re.compile(r"^motion_layers\.layers\[(\d+)\]\.effects\[(\d+)\](.*)$")
_MASK_DP_RE = re.compile(r"^motion_layers\.layers\[(\d+)\]\.masks\[(\d+)\](.*)$")


def _move_index_map(count: int, from_idx: int, to_idx: int) -> dict[int, int]:
    """Return {old_index: new_index} matching Blender CollectionProperty.move(from_idx, to_idx)."""
    order = list(range(count))
    moved = order.pop(from_idx)
    order.insert(to_idx, moved)
    return {old_i: new_i for new_i, old_i in enumerate(order)}


def remap_layer_fcurves(scene: bpy.types.Scene, index_map: dict[int, int]) -> None:
    """Update all layer F-Curve data_paths according to {old_idx: new_idx} (removing unmapped indices)."""
    all_fcs = compat.get_action_fcurves(scene)
    if not all_fcs:
        return
    to_remove = []
    for fc in list(all_fcs):
        m = _LAYER_DP_RE.match(fc.data_path)
        if not m:
            continue
        old_idx = int(m.group(1))
        rest = m.group(2)
        if old_idx not in index_map:
            to_remove.append(fc)
        else:
            new_idx = index_map[old_idx]
            if new_idx != old_idx:
                fc.data_path = f"motion_layers.layers[{new_idx}]{rest}"
                try:
                    fc.update()
                except Exception:
                    pass
    for fc in to_remove:
        try:
            all_fcs.remove(fc)
        except Exception:
            pass


def remap_layer_fcurves_for_move(scene: bpy.types.Scene, count: int, from_idx: int, to_idx: int) -> None:
    if count <= 1 or from_idx == to_idx or not (0 <= from_idx < count) or not (0 <= to_idx < count):
        return
    remap_layer_fcurves(scene, _move_index_map(count, from_idx, to_idx))


def remap_layer_fcurves_for_remove(scene: bpy.types.Scene, old_count: int, remove_idx: int) -> None:
    if old_count <= 0 or not (0 <= remove_idx < old_count):
        return
    imap = {i: (i if i < remove_idx else i - 1) for i in range(old_count) if i != remove_idx}
    remap_layer_fcurves(scene, imap)


def remap_effect_fcurves(scene: bpy.types.Scene, layer_index: int, effect_map: dict[int, int]) -> None:
    """Update effect F-Curve data_paths on layer_index according to {old_eidx: new_eidx}."""
    all_fcs = compat.get_action_fcurves(scene)
    if not all_fcs:
        return
    to_remove = []
    for fc in list(all_fcs):
        m = _EFFECT_DP_RE.match(fc.data_path)
        if not m or int(m.group(1)) != layer_index:
            continue
        old_e = int(m.group(2))
        rest = m.group(3)
        if old_e not in effect_map:
            to_remove.append(fc)
        else:
            new_e = effect_map[old_e]
            if new_e != old_e:
                fc.data_path = f"motion_layers.layers[{layer_index}].effects[{new_e}]{rest}"
                try:
                    fc.update()
                except Exception:
                    pass
    for fc in to_remove:
        try:
            all_fcs.remove(fc)
        except Exception:
            pass


def remap_effect_fcurves_for_move(scene: bpy.types.Scene, layer_index: int, count: int, from_idx: int, to_idx: int) -> None:
    if count <= 1 or from_idx == to_idx or not (0 <= from_idx < count) or not (0 <= to_idx < count):
        return
    remap_effect_fcurves(scene, layer_index, _move_index_map(count, from_idx, to_idx))


def remap_effect_fcurves_for_remove(scene: bpy.types.Scene, layer_index: int, old_count: int, remove_idx: int) -> None:
    if old_count <= 0 or not (0 <= remove_idx < old_count):
        return
    emap = {i: (i if i < remove_idx else i - 1) for i in range(old_count) if i != remove_idx}
    remap_effect_fcurves(scene, layer_index, emap)


def remap_mask_fcurves(scene: bpy.types.Scene, layer_index: int, mask_map: dict[int, int]) -> None:
    """Update mask F-Curve data_paths on layer_index according to {old_midx: new_midx}."""
    all_fcs = compat.get_action_fcurves(scene)
    if not all_fcs:
        return
    to_remove = []
    for fc in list(all_fcs):
        m = _MASK_DP_RE.match(fc.data_path)
        if not m or int(m.group(1)) != layer_index:
            continue
        old_m = int(m.group(2))
        rest = m.group(3)
        if old_m not in mask_map:
            to_remove.append(fc)
        else:
            new_m = mask_map[old_m]
            if new_m != old_m:
                fc.data_path = f"motion_layers.layers[{layer_index}].masks[{new_m}]{rest}"
                try:
                    fc.update()
                except Exception:
                    pass
    for fc in to_remove:
        try:
            all_fcs.remove(fc)
        except Exception:
            pass


def remap_mask_fcurves_for_remove(scene: bpy.types.Scene, layer_index: int, old_count: int, remove_idx: int) -> None:
    if old_count <= 0 or not (0 <= remove_idx < old_count):
        return
    mmap = {i: (i if i < remove_idx else i - 1) for i in range(old_count) if i != remove_idx}
    remap_mask_fcurves(scene, layer_index, mmap)


def copy_layer_fcurves(scene: bpy.types.Scene, src_index: int, dst_index: int) -> None:
    """Clone all keyframes (Transform, Effects, Text Animator) from src_index to dst_index."""
    if src_index == dst_index:
        return
    all_fcs = compat.get_action_fcurves(scene)
    if not all_fcs:
        return
    prefix = f"motion_layers.layers[{src_index}]."
    src_fcs = [fc for fc in list(all_fcs) if fc.data_path.startswith(prefix) and len(fc.keyframe_points) > 0]
    for sfc in src_fcs:
        sub = sfc.data_path[len(prefix):]
        dst_dp = f"motion_layers.layers[{dst_index}].{sub}"
        arr_idx = getattr(sfc, "array_index", 0)
        try:
            dfc = all_fcs.new(dst_dp, index=arr_idx)
        except Exception:
            try:
                dfc = all_fcs.new(dst_dp, arr_idx)
            except Exception:
                continue
        for skp in sfc.keyframe_points:
            try:
                dkp = dfc.keyframe_points.insert(skp.co.x, skp.co.y)
                dkp.interpolation = skp.interpolation
                dkp.handle_left_type = skp.handle_left_type
                dkp.handle_right_type = skp.handle_right_type
                dkp.handle_left = tuple(skp.handle_left)
                dkp.handle_right = tuple(skp.handle_right)
            except Exception:
                pass
        try:
            dfc.update()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Data-Path Builders & Keyframe Queries (Blender 4.2 – 5.3+ Slotted Actions)
# ---------------------------------------------------------------------------

def layer_prop_data_path(layer_index: int, prop_name: str) -> str:
    return f"motion_layers.layers[{layer_index}].{prop_name}"


def effect_prop_subpath(effect_index: int, prop_name: str) -> str:
    return f"effects[{effect_index}].{prop_name}"


def mask_prop_subpath(mask_index: int, prop_name: str) -> str:
    return f"masks[{mask_index}].{prop_name}"


def text_anim_prop_subpath(prop_name: str) -> str:
    return f"text_animator.{prop_name}"


def get_property_fcurves(scene: bpy.types.Scene, layer_index: int, prop_name: str) -> list:
    dp = layer_prop_data_path(layer_index, prop_name)
    return compat.find_fcurves_by_data_path(scene, dp)


def has_property_keyframes(scene: bpy.types.Scene, layer_index: int, prop_name: str) -> bool:
    return any(len(fc.keyframe_points) > 0 for fc in get_property_fcurves(scene, layer_index, prop_name))


def has_keyframe_at_frame(scene: bpy.types.Scene, layer_index: int, prop_name: str, frame: int) -> bool:
    for fc in get_property_fcurves(scene, layer_index, prop_name):
        for kp in fc.keyframe_points:
            if abs(kp.co.x - frame) < 0.25:
                return True
    return False


def get_animated_layer_subpaths(scene: bpy.types.Scene, layer_index: int) -> list[str]:
    """Return ordered unique animated sub-paths (Transform, effects[i].param, text_animator.param) on a layer."""
    prefix = f"motion_layers.layers[{layer_index}]."
    seen: list[str] = []
    for fc in compat.get_action_fcurves(scene):
        if len(fc.keyframe_points) == 0:
            continue
        if fc.data_path.startswith(prefix):
            sub = fc.data_path[len(prefix):]
            if sub and sub not in seen:
                seen.append(sub)
    return seen


def get_animated_effect_params(scene: bpy.types.Scene, layer_index: int, effect_index: int) -> list[str]:
    """Return animated parameter attribute names on a specific effect (e.g. ['intensity', 'radius'])."""
    eprefix = f"effects[{effect_index}]."
    out: list[str] = []
    for sub in get_animated_layer_subpaths(scene, layer_index):
        if sub.startswith(eprefix):
            p = sub[len(eprefix):]
            if p and p not in out:
                out.append(p)
    return out


def get_animated_mask_params(scene: bpy.types.Scene, layer_index: int, mask_index: int) -> list[str]:
    """Return animated parameter attribute names on a specific mask (e.g. ['position', 'feather', 'path_key_value'])."""
    mprefix = f"masks[{mask_index}]."
    out: list[str] = []
    for sub in get_animated_layer_subpaths(scene, layer_index):
        if sub.startswith(mprefix):
            p = sub[len(mprefix):]
            if p and p not in out:
                out.append(p)
    return out


def get_animated_text_anim_params(scene: bpy.types.Scene, layer_index: int) -> list[str]:
    """Return animated Text Animator attribute names on a layer (e.g. ['range_start', 'range_offset'])."""
    tprefix = "text_animator."
    out: list[str] = []
    for sub in get_animated_layer_subpaths(scene, layer_index):
        if sub.startswith(tprefix):
            p = sub[len(tprefix):]
            if p and p not in out:
                out.append(p)
    return out


def layer_has_any_keyframes(scene: bpy.types.Scene, layer_index: int) -> bool:
    return len(get_animated_layer_subpaths(scene, layer_index)) > 0


def get_layer_keyframe_frames(scene: bpy.types.Scene, layer_index: int, prop_name: str | None = None) -> list[int]:
    """Return sorted unique frame numbers where the given layer (or property) has Blender keyframes."""
    prefix = f"motion_layers.layers[{layer_index}]."
    exact = f"{prefix}{prop_name}" if prop_name else None
    frames: set[int] = set()
    for fc in compat.get_action_fcurves(scene):
        if exact is not None:
            if fc.data_path != exact:
                continue
        elif not fc.data_path.startswith(prefix):
            continue
        for kp in fc.keyframe_points:
            frames.add(int(round(kp.co.x)))
    return sorted(frames)


def insert_layer_keyframe(scene: bpy.types.Scene, layer_index: int, prop_name: str, frame: int | None = None) -> bool:
    """Insert a real Blender keyframe on a layer property (creating Action+Slot cleanly on 5.x)."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    f = scene.frame_current if frame is None else int(frame)
    dp = layer_prop_data_path(layer_index, prop_name)
    try:
        scene.keyframe_insert(data_path=dp, frame=f)
        return True
    except Exception:
        return False


def delete_layer_keyframe_at_frame(scene: bpy.types.Scene, layer_index: int, prop_name: str, frame: int | None = None) -> bool:
    f = scene.frame_current if frame is None else int(frame)
    dp = layer_prop_data_path(layer_index, prop_name)
    try:
        scene.keyframe_delete(data_path=dp, frame=f)
        return True
    except Exception:
        return False


def toggle_property_stopwatch(scene: bpy.types.Scene, layer_index: int, prop_name: str) -> bool:
    """After Effects Stopwatch behavior:
      - If no keyframes exist: enable animation & insert first keyframe at playhead.
      - If keyframes exist: clear all keyframes on that property.
    Returns True if animation is now active, False if cleared.
    """
    fcurves = get_property_fcurves(scene, layer_index, prop_name)
    if fcurves:
        all_fcs = compat.get_action_fcurves(scene)
        for fc in list(fcurves):
            try:
                all_fcs.remove(fc)
            except Exception:
                pass
        return False
    insert_layer_keyframe(scene, layer_index, prop_name, scene.frame_current)
    return True


def jump_to_adjacent_keyframe(scene: bpy.types.Scene, direction: int = 1) -> int | None:
    """Jump playhead to next (+1) or previous (-1) keyframe across active or all layers (J/K)."""
    ml = scene.motion_layers
    frames: set[int] = set()
    if 0 <= ml.active_layer_index < len(ml.layers):
        frames.update(get_layer_keyframe_frames(scene, ml.active_layer_index))
    if not frames:
        for idx in range(len(ml.layers)):
            frames.update(get_layer_keyframe_frames(scene, idx))
    if not frames:
        return None

    cur = scene.frame_current
    sorted_frames = sorted(frames)
    if direction > 0:
        for f in sorted_frames:
            if f > cur:
                scene.frame_set(f)
                return f
    else:
        for f in reversed(sorted_frames):
            if f < cur:
                scene.frame_set(f)
                return f
    return None


# ---------------------------------------------------------------------------
# Easy Ease (F9)
# ---------------------------------------------------------------------------

def apply_easy_ease(scene: bpy.types.Scene, layer_index: int | None = None, prop_name: str | None = None, influence: float = 0.38) -> int:
    """Apply smooth After Effects-style Easy Ease (Bezier horizontal velocity handles) to keyframes.

    Returns the number of keyframe points eased.
    """
    all_fcs = compat.get_action_fcurves(scene)
    prefix = f"motion_layers.layers[{layer_index}]." if layer_index is not None else "motion_layers.layers["
    exact = f"{prefix}{prop_name}" if (layer_index is not None and prop_name) else None

    eased_count = 0
    for fc in all_fcs:
        if exact is not None:
            if fc.data_path != exact:
                continue
        elif not fc.data_path.startswith(prefix):
            continue

        kps = fc.keyframe_points
        n = len(kps)
        if n == 0:
            continue

        for i, kp in enumerate(kps):
            kp.interpolation = "BEZIER"
            kp.handle_left_type = "FREE"
            kp.handle_right_type = "FREE"

            x, y = kp.co.x, kp.co.y
            prev_dx = (x - kps[i - 1].co.x) if i > 0 else 6.0
            next_dx = (kps[i + 1].co.x - x) if i < n - 1 else 6.0

            kp.handle_left = (x - prev_dx * influence, y)
            kp.handle_right = (x + next_dx * influence, y)
            eased_count += 1

        try:
            fc.update()
        except Exception:
            pass

    return eased_count


# ---------------------------------------------------------------------------
# 16 One-Click Animation Presets
# ---------------------------------------------------------------------------

ANIMATION_PRESETS = [
    ("POP_IN", "Pop In", "Snappy scale 0% -> 112% -> 100% with overshoot", "Entrance"),
    ("SLIDE_LEFT", "Slide In Left", "Slide smoothly from left with fade in", "Entrance"),
    ("SLIDE_RIGHT", "Slide In Right", "Slide smoothly from right with fade in", "Entrance"),
    ("SLIDE_UP", "Slide Up & Fade", "Rise gracefully from below with fade in", "Entrance"),
    ("SLIDE_DOWN", "Drop Down & Fade", "Drop smoothly from above with fade in", "Entrance"),
    ("FADE_IN", "Fade In", "Clean opacity fade from 0% to 100%", "Opacity"),
    ("FADE_OUT", "Fade Out", "Clean opacity fade from 100% to 0%", "Opacity"),
    ("SCALE_BOUNCE", "Scale Bounce", "Elastic bouncy scale pop", "Entrance"),
    ("SPIN_IN", "Spin & Pop In", "180° rotation spin combined with scale pop", "Entrance"),
    ("FLIP_3D_IN", "3D Flip In", "Switches to 3D and flips 90° on Y-axis", "3D"),
    ("GLITCH_IN", "Glitch In", "Digital RGB split + glitch burst entrance", "Stylize"),
    ("RISE_BY_LETTER", "Rise Up (By Letter)", "Per-character rising kinetic typography", "Text"),
    ("TYPE_ON", "Typewriter (By Letter)", "Crisp per-character typewriter reveal", "Text"),
    ("NEON_FLICKER", "Neon Glow & Flicker", "Applies Neon Glow effect with startup flicker", "Stylize"),
    ("SUBTLE_FLOAT", "Subtle Hover Float", "Gentle continuous vertical bobbing motion", "Ambient"),
    ("STROKE_DRAW_ON", "Stroke Draw On", "Animates Shape Trim End from 0% to 100%", "Shape"),
]


def apply_animation_preset(scene: bpy.types.Scene, layer_index: int, preset_id: str, duration: int = 24) -> bool:
    """Apply a built-in animation preset at the current playhead using real Blender keyframes."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False

    layer = ml.layers[layer_index]
    f0 = int(scene.frame_current)
    f1 = f0 + max(4, int(duration))
    f_mid = f0 + int(duration * 0.72)

    orig_pos = tuple(layer.position)
    orig_scale = tuple(layer.scale)
    orig_rot = tuple(layer.rotation)
    orig_op = float(layer.opacity)

    if preset_id == "POP_IN":
        layer.scale = (0.0, 0.0, 0.0)
        insert_layer_keyframe(scene, layer_index, "scale", f0)
        layer.scale = (orig_scale[0] * 1.12, orig_scale[1] * 1.12, orig_scale[2] * 1.12)
        insert_layer_keyframe(scene, layer_index, "scale", f_mid)
        layer.scale = orig_scale
        insert_layer_keyframe(scene, layer_index, "scale", f1)
        layer.show_scale = True
        apply_easy_ease(scene, layer_index, "scale")

    elif preset_id in ("SLIDE_LEFT", "SLIDE_RIGHT", "SLIDE_UP", "SLIDE_DOWN"):
        dx, dy = 0.0, 0.0
        if preset_id == "SLIDE_LEFT":
            dx = -2.2
        elif preset_id == "SLIDE_RIGHT":
            dx = 2.2
        elif preset_id == "SLIDE_UP":
            dy = -1.4
        elif preset_id == "SLIDE_DOWN":
            dy = 1.4

        layer.position = (orig_pos[0] + dx, orig_pos[1] + dy, orig_pos[2])
        layer.opacity = 0.0
        insert_layer_keyframe(scene, layer_index, "position", f0)
        insert_layer_keyframe(scene, layer_index, "opacity", f0)

        layer.position = orig_pos
        layer.opacity = orig_op
        insert_layer_keyframe(scene, layer_index, "position", f1)
        insert_layer_keyframe(scene, layer_index, "opacity", f0 + max(4, duration // 2))
        layer.show_position = True
        layer.show_opacity = True
        apply_easy_ease(scene, layer_index, "position")
        apply_easy_ease(scene, layer_index, "opacity")

    elif preset_id == "FADE_IN":
        layer.opacity = 0.0
        insert_layer_keyframe(scene, layer_index, "opacity", f0)
        layer.opacity = orig_op
        insert_layer_keyframe(scene, layer_index, "opacity", f1)
        layer.show_opacity = True
        apply_easy_ease(scene, layer_index, "opacity")

    elif preset_id == "FADE_OUT":
        layer.opacity = orig_op
        insert_layer_keyframe(scene, layer_index, "opacity", f0)
        layer.opacity = 0.0
        insert_layer_keyframe(scene, layer_index, "opacity", f1)
        layer.show_opacity = True
        apply_easy_ease(scene, layer_index, "opacity")

    elif preset_id == "SCALE_BOUNCE":
        keys = [
            (f0, 0.0),
            (f0 + int(duration * 0.45), 1.18),
            (f0 + int(duration * 0.72), 0.92),
            (f0 + int(duration * 0.88), 1.04),
            (f1, 1.0),
        ]
        for fk, mul in keys:
            layer.scale = (orig_scale[0] * mul, orig_scale[1] * mul, orig_scale[2] * mul)
            insert_layer_keyframe(scene, layer_index, "scale", fk)
        layer.show_scale = True
        apply_easy_ease(scene, layer_index, "scale")

    elif preset_id == "SPIN_IN":
        layer.scale = (0.0, 0.0, 0.0)
        layer.rotation = (orig_rot[0], orig_rot[1], orig_rot[2] - 180.0)
        insert_layer_keyframe(scene, layer_index, "scale", f0)
        insert_layer_keyframe(scene, layer_index, "rotation", f0)
        layer.scale = orig_scale
        layer.rotation = orig_rot
        insert_layer_keyframe(scene, layer_index, "scale", f1)
        insert_layer_keyframe(scene, layer_index, "rotation", f1)
        layer.show_scale = True
        layer.show_rotation = True
        apply_easy_ease(scene, layer_index, "scale")
        apply_easy_ease(scene, layer_index, "rotation")

    elif preset_id == "FLIP_3D_IN":
        if not layer.is_3d:
            layer.is_3d = True
        layer.rotation = (orig_rot[0], orig_rot[1] - 90.0, orig_rot[2])
        layer.opacity = 0.0
        insert_layer_keyframe(scene, layer_index, "rotation", f0)
        insert_layer_keyframe(scene, layer_index, "opacity", f0)
        layer.rotation = orig_rot
        layer.opacity = orig_op
        insert_layer_keyframe(scene, layer_index, "rotation", f1)
        insert_layer_keyframe(scene, layer_index, "opacity", f0 + max(4, duration // 2))
        layer.show_rotation = True
        apply_easy_ease(scene, layer_index, "rotation")

    elif preset_id == "GLITCH_IN":
        # Add Glitch + RGB Split effects and keyframe opacity burst
        eff = layer.effects.add()
        eff.uid = uuid.uuid4().hex[:8]
        eff.effect_type = "GLITCH_DISPLACE"
        eff.name = "Glitch In"
        eff.amount = 1.4
        eff_idx = len(layer.effects) - 1
        insert_layer_keyframe(scene, layer_index, f"effects[{eff_idx}].amount", f0)
        eff.amount = 0.0
        insert_layer_keyframe(scene, layer_index, f"effects[{eff_idx}].amount", f0 + max(8, duration // 2))

        for off, op_v in ((0, 0.0), (2, 100.0), (4, 15.0), (6, 100.0), (8, 40.0), (10, orig_op)):
            layer.opacity = op_v
            insert_layer_keyframe(scene, layer_index, "opacity", f0 + off)
        layer.show_opacity = True
        from . import effects_engine
        effects_engine.rebuild_layer_material(scene, layer)

    elif preset_id == "RISE_BY_LETTER":
        if layer.layer_type == "TEXT":
            layer.text_animator.enabled = True
            layer.text_animator.preset = "RISE_UP"
            layer.text_animator.start_frame = f0
            layer.text_animator.duration_frames = max(12, duration)
            layer.text_animator.ease_type = "BACK_OVERSHOOT"
            from . import text_animators
            text_animators.rebuild_text_animator(scene, layer)
            text_animators.seed_text_animator_keyframes(scene, layer_index)
            text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
            layer.expanded = True
            layer.show_animated_only = False
        else:
            return apply_animation_preset(scene, layer_index, "SLIDE_UP", duration)

    elif preset_id == "TYPE_ON":
        if layer.layer_type == "TEXT":
            layer.text_animator.enabled = True
            layer.text_animator.preset = "TYPEWRITER"
            layer.text_animator.start_frame = f0
            layer.text_animator.duration_frames = max(12, duration)
            layer.text_animator.stagger = 0.90
            from . import text_animators
            text_animators.rebuild_text_animator(scene, layer)
            text_animators.seed_text_animator_keyframes(scene, layer_index)
            text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
            layer.expanded = True
            layer.show_animated_only = False
        else:
            return apply_animation_preset(scene, layer_index, "FADE_IN", duration)

    elif preset_id == "NEON_FLICKER":
        eff = layer.effects.add()
        eff.uid = uuid.uuid4().hex[:8]
        eff.effect_type = "NEON_GLOW"
        eff.name = "Neon Glow"
        eff.intensity = 2.6
        eff.speed = 3.5
        eff.amount = 0.45
        eff.color_a = (0.15, 0.85, 1.0, 1.0)
        eff.color_b = (1.0, 1.0, 1.0, 1.0)
        for off, op_v in ((0, 0.0), (3, 90.0), (5, 20.0), (8, 100.0), (10, 35.0), (13, 100.0)):
            layer.opacity = op_v
            insert_layer_keyframe(scene, layer_index, "opacity", f0 + off)
        from . import effects_engine
        effects_engine.rebuild_layer_material(scene, layer)

    elif preset_id == "SUBTLE_FLOAT":
        span = max(24, duration * 2)
        layer.position = orig_pos
        insert_layer_keyframe(scene, layer_index, "position", f0)
        layer.position = (orig_pos[0], orig_pos[1] + 0.22, orig_pos[2])
        insert_layer_keyframe(scene, layer_index, "position", f0 + span // 2)
        layer.position = orig_pos
        insert_layer_keyframe(scene, layer_index, "position", f0 + span)
        layer.show_position = True
        apply_easy_ease(scene, layer_index, "position")

    elif preset_id == "STROKE_DRAW_ON":
        if layer.layer_type == "SHAPE":
            layer.stroke_enabled = True
            layer.trim_start = 0.0
            layer.trim_end = 0.0
            insert_layer_keyframe(scene, layer_index, "trim_end", f0)
            layer.trim_end = 100.0
            insert_layer_keyframe(scene, layer_index, "trim_end", f1)
            layer.show_trim = True
            apply_easy_ease(scene, layer_index, "trim_end")
        else:
            return apply_animation_preset(scene, layer_index, "POP_IN", duration)

    else:
        return False

    layer.expanded = True
    scene.frame_set(f0)
    return True
