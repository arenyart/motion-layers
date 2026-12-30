# SPDX-License-Identifier: GPL-3.0-or-later
"""GPU Shader & Compositor Engine: 30 Effects, 14 Blend Modes, Track Mattes, Reflective Floor, and Adjustment Layers."""

import math
import bpy

from . import compat, fx_extras


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_or_create_material(name: str) -> bpy.types.Material:
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name=name)
    compat.ensure_material_nodes(mat)
    return mat


def _assign_material(obj: bpy.types.Object, mat: bpy.types.Material) -> None:
    if obj is None or obj.data is None or not hasattr(obj.data, "materials"):
        return
    if len(obj.data.materials) == 0:
        obj.data.materials.append(mat)
    else:
        obj.data.materials[0] = mat


def _resolve_matte_layer(scene: bpy.types.Scene, layer):
    """Find the track matte source layer ('ABOVE' = layer directly above in stack)."""
    if layer.track_matte_type == "NONE":
        return None
    ml = scene.motion_layers
    uid = layer.track_matte_layer_uid
    if uid and uid != "ABOVE":
        for item in ml.layers:
            if item.uid == uid and item.uid != layer.uid:
                return item
    # Default: layer directly above (index - 1)
    for idx, item in enumerate(ml.layers):
        if item.uid == layer.uid and idx > 0:
            return ml.layers[idx - 1]
    return None


def _math_node(nodes, links, op: str, a=None, b=None, clamp: bool = False):
    node = nodes.new("ShaderNodeMath")
    node.operation = op
    node.use_clamp = clamp
    if isinstance(a, (int, float)):
        node.inputs[0].default_value = float(a)
    elif a is not None:
        links.new(a, node.inputs[0])
    if isinstance(b, (int, float)):
        node.inputs[1].default_value = float(b)
    elif b is not None:
        links.new(b, node.inputs[1])
    return node, node.outputs[0]


_SCALAR_VEC_MATH_OPS = frozenset({"LENGTH", "DISTANCE", "DOT_PRODUCT"})


def _vec_math_node(nodes, links, op: str, a=None, b=None, scale: float | None = None):
    node = nodes.new("ShaderNodeVectorMath")
    node.operation = op
    if isinstance(a, (tuple, list)):
        node.inputs[0].default_value = tuple(a)
    elif a is not None:
        links.new(a, node.inputs[0])
    if isinstance(b, (tuple, list)):
        node.inputs[1].default_value = tuple(b)
    elif b is not None:
        links.new(b, node.inputs[1])
    if scale is not None and "Scale" in node.inputs:
        if isinstance(scale, (int, float)):
            node.inputs["Scale"].default_value = float(scale)
        else:
            links.new(scale, node.inputs["Scale"])
    if op in _SCALAR_VEC_MATH_OPS:
        out_sock = node.outputs["Value"] if "Value" in node.outputs else (
            node.outputs[1] if len(node.outputs) > 1 else node.outputs[0]
        )
        return node, out_sock
    return node, node.outputs[0]


# ---------------------------------------------------------------------------
# Base Source & UV Distortion Pipeline
# ---------------------------------------------------------------------------

def _apply_uv_effects(nodes, links, uv_out, time_out, effects):
    """Apply coordinate/UV distortion effects before sampling textures/generators."""
    cur_uv = uv_out
    for eff in effects:
        if not eff.enabled:
            continue
        etype = eff.effect_type

        if etype == "MOSAIC":
            # Quantize UV grid cleanly
            cells = max(2.0, float(eff.scale) * 8.0)
            _, scaled = _vec_math_node(nodes, links, "SCALE", cur_uv, scale=cells)
            _, floored = _vec_math_node(nodes, links, "FLOOR", scaled)
            _, cur_uv = _vec_math_node(nodes, links, "SCALE", floored, scale=1.0 / cells)

        elif etype == "TURBULENT_DISPLACE":
            noise = nodes.new("ShaderNodeTexNoise")
            noise.noise_dimensions = "4D"
            noise.inputs["Scale"].default_value = max(0.2, float(eff.scale))
            noise.inputs["Detail"].default_value = 4.0
            links.new(cur_uv, noise.inputs["Vector"])
            _, t_scaled = _math_node(nodes, links, "MULTIPLY", time_out, max(0.01, eff.speed) * 0.05)
            links.new(t_scaled, noise.inputs["W"])
            _, centered = _vec_math_node(nodes, links, "SUBTRACT", noise.outputs["Color"], (0.5, 0.5, 0.0))
            _, disp = _vec_math_node(nodes, links, "SCALE", centered, scale=eff.amount * 0.16)
            _, cur_uv = _vec_math_node(nodes, links, "ADD", cur_uv, disp)

        elif etype == "WAVE_WARP":
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(cur_uv, sep.inputs["Vector"])
            _, freq_y = _math_node(nodes, links, "MULTIPLY", sep.outputs["Y"], max(0.5, eff.scale) * math.tau)
            _, phase = _math_node(nodes, links, "MULTIPLY", time_out, eff.speed * 0.25)
            _, arg = _math_node(nodes, links, "ADD", freq_y, phase)
            _, wave = _math_node(nodes, links, "SINE", arg)
            _, dx = _math_node(nodes, links, "MULTIPLY", wave, eff.amount * 0.08)
            _, new_x = _math_node(nodes, links, "ADD", sep.outputs["X"], dx)
            comb = nodes.new("ShaderNodeCombineXYZ")
            links.new(new_x, comb.inputs["X"])
            links.new(sep.outputs["Y"], comb.inputs["Y"])
            links.new(sep.outputs["Z"], comb.inputs["Z"])
            cur_uv = comb.outputs["Vector"]

        elif etype == "SCANIMATE":
            # 1970s/80s Scanimate analog CRT beam deflection: H-oscillator wave + V-fold + beam twist/shear
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(cur_uv, sep.inputs["Vector"])
            mix_f = max(0.0, min(1.0, float(eff.mix)))
            # Horizontal scanline oscillator wave
            _, freq_y = _math_node(nodes, links, "MULTIPLY", sep.outputs["Y"], max(0.2, float(eff.scale)) * math.tau)
            _, phase_h = _math_node(nodes, links, "MULTIPLY", time_out, float(eff.speed) * 0.28)
            _, arg_h = _math_node(nodes, links, "ADD", freq_y, phase_h)
            _, wave_h = _math_node(nodes, links, "SINE", arg_h)
            _, dx_osc = _math_node(nodes, links, "MULTIPLY", wave_h, float(eff.amount) * 0.10 * mix_f)
            # Vertical analog beam fold / wave
            _, freq_x = _math_node(nodes, links, "MULTIPLY", sep.outputs["X"], max(0.2, float(getattr(eff, "scale_y", 1.8))) * math.tau)
            _, phase_v = _math_node(nodes, links, "MULTIPLY", time_out, float(eff.speed) * 0.20)
            _, arg_v = _math_node(nodes, links, "ADD", freq_x, phase_v)
            _, wave_v = _math_node(nodes, links, "SINE", arg_v)
            _, dy_osc = _math_node(nodes, links, "MULTIPLY", wave_v, float(eff.intensity) * 0.08 * mix_f)
            # Analog beam twist / diagonal shear
            ang_rad = math.radians(max(-60.0, min(60.0, float(eff.angle))))
            shear_k = math.tan(ang_rad) * 0.22 * mix_f
            _, yc = _math_node(nodes, links, "SUBTRACT", sep.outputs["Y"], 0.5)
            _, xc = _math_node(nodes, links, "SUBTRACT", sep.outputs["X"], 0.5)
            _, dx_tw = _math_node(nodes, links, "MULTIPLY", yc, shear_k)
            _, dy_tw = _math_node(nodes, links, "MULTIPLY", xc, shear_k * 0.35)
            _, dx_tot = _math_node(nodes, links, "ADD", dx_osc, dx_tw)
            _, dy_tot = _math_node(nodes, links, "ADD", dy_osc, dy_tw)
            _, new_x = _math_node(nodes, links, "ADD", sep.outputs["X"], dx_tot)
            _, new_y = _math_node(nodes, links, "ADD", sep.outputs["Y"], dy_tot)
            comb = nodes.new("ShaderNodeCombineXYZ")
            links.new(new_x, comb.inputs["X"])
            links.new(new_y, comb.inputs["Y"])
            links.new(sep.outputs["Z"], comb.inputs["Z"])
            cur_uv = comb.outputs["Vector"]

        elif etype == "GLITCH_DISPLACE":
            # Horizontal scanline slice stepping with crisp WhiteNoise bands
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(cur_uv, sep.inputs["Vector"])
            bands = max(4.0, float(eff.scale))
            step = max(1.0, round(6.0 / max(0.1, float(eff.speed))))
            _, y_band = _math_node(nodes, links, "MULTIPLY", sep.outputs["Y"], bands)
            _, y_snap = _math_node(nodes, links, "FLOOR", y_band)
            _, t_div = _math_node(nodes, links, "DIVIDE", time_out, step)
            _, t_step = _math_node(nodes, links, "FLOOR", t_div)
            comb_seed = nodes.new("ShaderNodeCombineXYZ")
            links.new(y_snap, comb_seed.inputs["X"])
            links.new(t_step, comb_seed.inputs["Y"])
            wn = nodes.new("ShaderNodeTexWhiteNoise")
            wn.noise_dimensions = "3D"
            links.new(comb_seed.outputs["Vector"], wn.inputs["Vector"])
            _, shifted = _math_node(nodes, links, "SUBTRACT", wn.outputs["Value"], 0.5)
            _, abs_s = _math_node(nodes, links, "ABSOLUTE", shifted)
            _, sel = _math_node(nodes, links, "GREATER_THAN", abs_s, 0.22)
            _, dx_raw = _math_node(nodes, links, "MULTIPLY", shifted, eff.amount * 0.35 * max(0.0, min(1.0, float(eff.mix))))
            _, dx = _math_node(nodes, links, "MULTIPLY", dx_raw, sel)
            _, new_x = _math_node(nodes, links, "ADD", sep.outputs["X"], dx)
            comb = nodes.new("ShaderNodeCombineXYZ")
            links.new(new_x, comb.inputs["X"])
            links.new(sep.outputs["Y"], comb.inputs["Y"])
            cur_uv = comb.outputs["Vector"]

        elif etype == "MIRROR":
            # Reflect UV across an arbitrary axis passing through (offset_x, offset_y) at angle
            rad = math.radians(float(eff.angle))
            nx, ny = math.cos(rad), math.sin(rad)
            cx_v = max(0.0, min(1.0, float(eff.offset_x)))
            cy_v = max(0.0, min(1.0, float(eff.offset_y)))
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", cur_uv, (cx_v, cy_v, 0.0))
            _, d_signed = _vec_math_node(nodes, links, "DOT_PRODUCT", rel, (nx, ny, 0.0))
            # Mirror negative half onto positive half (or vice versa when invert=True)
            _, d_neg = _math_node(nodes, links, "MINIMUM" if not eff.invert else "MAXIMUM", d_signed, 0.0)
            _, two_d = _math_node(nodes, links, "MULTIPLY", d_neg, -2.0)
            _, shift = _vec_math_node(nodes, links, "SCALE", (nx, ny, 0.0), scale=two_d)
            _, cur_uv = _vec_math_node(nodes, links, "ADD", cur_uv, shift)

        elif etype == "TWIRL":
            # Spiral rotational UV vortex around (offset_x, offset_y)
            cx_v = max(0.0, min(1.0, float(eff.offset_x)))
            cy_v = max(0.0, min(1.0, float(eff.offset_y)))
            rad_max = max(0.05, float(eff.radius))
            twirl_ang = float(eff.amount) * math.pi * (-1.0 if eff.invert else 1.0)
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", cur_uv, (cx_v, cy_v, 0.0))
            _, dist = _vec_math_node(nodes, links, "LENGTH", rel)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = 0.0
            mr.inputs["From Max"].default_value = rad_max
            mr.inputs["To Min"].default_value = twirl_ang
            mr.inputs["To Max"].default_value = 0.0
            links.new(dist, mr.inputs["Value"])
            _, cs = _math_node(nodes, links, "COSINE", mr.outputs["Result"])
            _, sn = _math_node(nodes, links, "SINE", mr.outputs["Result"])
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(rel, sep.inputs["Vector"])
            _, x_c = _math_node(nodes, links, "MULTIPLY", sep.outputs["X"], cs)
            _, y_s = _math_node(nodes, links, "MULTIPLY", sep.outputs["Y"], sn)
            _, rx = _math_node(nodes, links, "SUBTRACT", x_c, y_s)
            _, x_s = _math_node(nodes, links, "MULTIPLY", sep.outputs["X"], sn)
            _, y_c = _math_node(nodes, links, "MULTIPLY", sep.outputs["Y"], cs)
            _, ry = _math_node(nodes, links, "ADD", x_s, y_c)
            _, fx = _math_node(nodes, links, "ADD", rx, cx_v)
            _, fy = _math_node(nodes, links, "ADD", ry, cy_v)
            comb = nodes.new("ShaderNodeCombineXYZ")
            links.new(fx, comb.inputs["X"])
            links.new(fy, comb.inputs["Y"])
            cur_uv = comb.outputs["Vector"]

    return cur_uv


def _sample_image_with_offset(nodes, links, img, uv_socket, dx: float, dy: float, is_video: bool = False, video_loop: bool = True, start_frame: int = 1):
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.extension = "CLIP"
    if is_video and img is not None:
        tex.image_user.use_cyclic = bool(video_loop)
        tex.image_user.use_auto_refresh = True
        tex.image_user.frame_start = int(start_frame)
        tex.image_user.frame_duration = max(1, getattr(img, "frame_duration", 250))

    if abs(dx) > 1e-6 or abs(dy) > 1e-6:
        _, off_uv = _vec_math_node(nodes, links, "ADD", uv_socket, (dx, dy, 0.0))
        links.new(off_uv, tex.inputs["Vector"])
    else:
        links.new(uv_socket, tex.inputs["Vector"])
    return tex.outputs["Color"], tex.outputs["Alpha"]


def _build_base_color_alpha(nodes, links, layer, uv_socket, is_stroke: bool = False, color_override_rgba=None):
    """Build base RGB and Alpha sockets for any layer type."""
    ltype = layer.layer_type

    if color_override_rgba is not None:
        rgb = nodes.new("ShaderNodeRGB")
        rgb.name = "ML_BaseColor"
        rgb.outputs[0].default_value = (
            float(color_override_rgba[0]),
            float(color_override_rgba[1]),
            float(color_override_rgba[2]),
            1.0,
        )
        alpha_val = nodes.new("ShaderNodeValue")
        alpha_val.outputs[0].default_value = float(color_override_rgba[3]) if len(color_override_rgba) > 3 else 1.0
        return rgb.outputs[0], alpha_val.outputs[0]

    if ltype in ("IMAGE", "VIDEO") and layer.image_ref is not None:
        return _sample_image_with_offset(
            nodes, links, layer.image_ref, uv_socket, 0.0, 0.0,
            is_video=(ltype == "VIDEO"),
            video_loop=layer.video_loop,
            start_frame=layer.video_start_frame,
        )

    rgb = nodes.new("ShaderNodeRGB")
    rgb.name = "ML_BaseColor"
    if ltype == "TEXT":
        col = tuple(layer.text_color)
    elif ltype == "SHAPE":
        col = tuple(layer.stroke_color if is_stroke else layer.fill_color)
    elif ltype in ("SOLID", "SVG"):
        col = tuple(layer.solid_color)
    else:
        col = (0.8, 0.8, 0.8, 1.0)

    rgb.outputs[0].default_value = (col[0], col[1], col[2], 1.0)
    alpha_val = nodes.new("ShaderNodeValue")
    alpha_val.outputs[0].default_value = col[3] if len(col) > 3 else 1.0
    return rgb.outputs[0], alpha_val.outputs[0]


# ---------------------------------------------------------------------------
# Color / Stylize / Blur / Glow / Film Effects Chain (All 30 Effects!)
# ---------------------------------------------------------------------------

_SPATIAL_BLUR_TYPES = ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR")
_TEXTURED_PRE_TYPES = (
    "FILM_GRAIN", "SCANLINES", "VIGNETTE",
    "GRADIENT_RAMP", "FOUR_COLOR_GRADIENT", "CHECKER_GRID", "NOISE_PLASMA",
)


def _apply_shader_effects(
    scene,
    nodes,
    links,
    layer,
    uv_out,
    screen_uv,
    color_out,
    alpha_out,
    time_out,
    effects,
    is_stroke: bool = False,
    _allow_spatial: bool = True,
):
    """Apply color, blur, glow, generator, distort, and film finish effects in strict top-to-bottom stack order.

    Returns (color_out, alpha_out, emission_strength_socket_or_float).
    """
    cur_col = color_out
    cur_alpha = alpha_out
    emission_boost = 1.0

    is_media = layer.layer_type in ("IMAGE", "VIDEO") and layer.image_ref is not None
    res_x = max(1, int(getattr(scene.render, "resolution_x", 1920)))
    res_y = max(1, int(getattr(scene.render, "resolution_y", 1080)))
    aspect = float(res_x) / float(res_y)

    # Track the last blur index so Film Grain / CRT Scanlines BEFORE a blur evaluate in object UV
    # (getting genuinely blurred) while those AFTER all blurs stay locked to crisp screen pixels!
    last_blur_idx = -1
    if _allow_spatial:
        for i_e, e_chk in enumerate(effects):
            if e_chk.enabled and e_chk.effect_type in _SPATIAL_BLUR_TYPES:
                last_blur_idx = i_e

    def _sample_prior_at_uv(tap_uv, prior_effects):
        if is_media and not prior_effects:
            return _sample_image_with_offset(nodes, links, layer.image_ref, tap_uv, 0.0, 0.0, layer.layer_type == "VIDEO")
        bc, ba = _build_base_color_alpha(nodes, links, layer, tap_uv, is_stroke=is_stroke)
        if prior_effects:
            bc, ba, _eb = _apply_shader_effects(
                scene, nodes, links, layer, tap_uv, tap_uv, bc, ba, time_out,
                prior_effects, is_stroke=is_stroke, _allow_spatial=False,
            )
        return bc, ba

    def _offset_uv(dx: float, dy: float):
        if abs(dx) < 1e-8 and abs(dy) < 1e-8:
            return uv_out
        _, shifted = _vec_math_node(nodes, links, "ADD", uv_out, (dx, dy, 0.0))
        return shifted

    for ei, eff in enumerate(effects):
        if not eff.enabled:
            continue
        etype = eff.effect_type
        mix_fac = max(0.0, min(1.0, float(eff.mix)))
        prior_effects = [pe for pe in effects[:ei] if pe.enabled]
        has_textured_prior = any(pe.effect_type in _TEXTURED_PRE_TYPES for pe in prior_effects)
        can_tap = _allow_spatial and (is_media or has_textured_prior)

        # --- Multi-tap Spatial Blur, Sharpen & RGB Split (samples prior effects in true stack order!) ---
        if etype == "GAUSSIAN_BLUR" and can_tap:
            r = max(0.001, float(eff.radius) * (1.5 if is_media else 0.9))
            taps = [(0.0, 0.0), (r, 0.0), (-r, 0.0), (0.0, r), (0.0, -r),
                    (r * 0.7, r * 0.7), (-r * 0.7, r * 0.7), (r * 0.7, -r * 0.7), (-r * 0.7, -r * 0.7)]
            accum_c = cur_col
            accum_a = cur_alpha
            for idx_t, (dx, dy) in enumerate(taps[1:], start=2):
                tc, ta = _sample_prior_at_uv(_offset_uv(dx, dy), prior_effects)
                _, accum_c = compat.mix_rgba_node(nodes, links, "MIX", 1.0 / idx_t, accum_c, tc)
                _, accum_a = _math_node(nodes, links, "ADD", accum_a, ta)
            _, accum_a = _math_node(nodes, links, "DIVIDE", accum_a, float(len(taps)))
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, accum_c)
            _, diff_a = _math_node(nodes, links, "SUBTRACT", accum_a, cur_alpha)
            _, step_a = _math_node(nodes, links, "MULTIPLY", diff_a, mix_fac)
            _, cur_alpha = _math_node(nodes, links, "ADD", cur_alpha, step_a, clamp=True)

        elif etype == "DIRECTIONAL_BLUR" and can_tap:
            r = max(0.001, float(eff.radius) * (1.2 if is_media else 0.8))
            rad = math.radians(eff.angle)
            vx, vy = math.cos(rad) * r, math.sin(rad) * r
            accum_c = cur_col
            for idx_t, step in enumerate((-1.0, -0.5, 0.5, 1.0), start=2):
                tc, _ = _sample_prior_at_uv(_offset_uv(vx * step, vy * step), prior_effects)
                _, accum_c = compat.mix_rgba_node(nodes, links, "MIX", 1.0 / idx_t, accum_c, tc)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, accum_c)

        elif etype == "RADIAL_BLUR" and can_tap:
            r = max(0.001, float(eff.radius) * 0.8)
            accum_c = cur_col
            for idx_t, zoom in enumerate((1.0 - r * 0.5, 1.0 - r, 1.0 - r * 1.5, 1.0 - r * 2.0), start=2):
                _, centered = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
                _, zoomed = _vec_math_node(nodes, links, "SCALE", centered, scale=max(0.2, zoom))
                _, z_uv = _vec_math_node(nodes, links, "ADD", zoomed, (0.5, 0.5, 0.0))
                tc, _ = _sample_prior_at_uv(z_uv, prior_effects)
                _, accum_c = compat.mix_rgba_node(nodes, links, "MIX", 1.0 / idx_t, accum_c, tc)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, accum_c)

        elif etype == "SHARPEN" and can_tap:
            r = max(0.001, float(eff.radius) * 0.4)
            tc1, _ = _sample_prior_at_uv(_offset_uv(r, 0.0), prior_effects)
            tc2, _ = _sample_prior_at_uv(_offset_uv(-r, 0.0), prior_effects)
            tc3, _ = _sample_prior_at_uv(_offset_uv(0.0, r), prior_effects)
            tc4, _ = _sample_prior_at_uv(_offset_uv(0.0, -r), prior_effects)
            _, avg_x = compat.mix_rgba_node(nodes, links, "MIX", 0.5, tc1, tc2)
            _, avg_y = compat.mix_rgba_node(nodes, links, "MIX", 0.5, tc3, tc4)
            _, avg = compat.mix_rgba_node(nodes, links, "MIX", 0.5, avg_x, avg_y)
            _, diff = compat.mix_rgba_node(nodes, links, "SUBTRACT", 1.0, cur_col, avg)
            _, sharp = compat.mix_rgba_node(nodes, links, "ADD", max(0.0, eff.amount), cur_col, diff)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, sharp, clamp_result=True)

        elif etype == "RGB_SPLIT" and can_tap:
            dx = float(eff.offset_x) * 1.5
            dy = float(eff.offset_y) * 1.5
            rc, _ = _sample_prior_at_uv(_offset_uv(dx, dy), prior_effects)
            bc, _ = _sample_prior_at_uv(_offset_uv(-dx, -dy), prior_effects)
            sep_r = nodes.new("ShaderNodeSeparateColor")
            sep_g = nodes.new("ShaderNodeSeparateColor")
            sep_b = nodes.new("ShaderNodeSeparateColor")
            links.new(rc, sep_r.inputs["Color"])
            links.new(cur_col, sep_g.inputs["Color"])
            links.new(bc, sep_b.inputs["Color"])
            comb = nodes.new("ShaderNodeCombineColor")
            links.new(sep_r.outputs["Red"], comb.inputs["Red"])
            links.new(sep_g.outputs["Green"], comb.inputs["Green"])
            links.new(sep_b.outputs["Blue"], comb.inputs["Blue"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, comb.outputs["Color"])

        elif etype == "GLITCH_DISPLACE" and is_media and _allow_spatial:
            # Add chromatic RGB channel tear on media layers alongside UV slice stepping
            dx = float(eff.amount) * 0.025
            rc, _ = _sample_prior_at_uv(_offset_uv(dx, 0.0), prior_effects)
            bc, _ = _sample_prior_at_uv(_offset_uv(-dx, 0.0), prior_effects)
            sep_r = nodes.new("ShaderNodeSeparateColor")
            sep_g = nodes.new("ShaderNodeSeparateColor")
            sep_b = nodes.new("ShaderNodeSeparateColor")
            links.new(rc, sep_r.inputs["Color"])
            links.new(cur_col, sep_g.inputs["Color"])
            links.new(bc, sep_b.inputs["Color"])
            comb = nodes.new("ShaderNodeCombineColor")
            links.new(sep_r.outputs["Red"], comb.inputs["Red"])
            links.new(sep_g.outputs["Green"], comb.inputs["Green"])
            links.new(sep_b.outputs["Blue"], comb.inputs["Blue"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac * 0.85, cur_col, comb.outputs["Color"])

        elif etype == "DROP_SHADOW":
            # Handled universally (unclipped, soft multi-tap) by fx_extras ghost copies
            pass

        # --- Glow & Stylize ---
        elif etype == "GLOW":
            add_val = max(0.0, float(eff.intensity)) * 2.5 * mix_fac
            if isinstance(emission_boost, (int, float)):
                emission_boost = float(emission_boost) + add_val
            else:
                _, emission_boost = _math_node(nodes, links, "ADD", emission_boost, add_val)
            glow_tint = tuple(eff.color_a)
            if eff.amount > 0.01 and mix_fac > 0.001:
                _, cur_col = compat.mix_rgba_node(nodes, links, "ADD", min(1.0, eff.amount * 0.45 * mix_fac), cur_col, glow_tint)

        elif etype == "NEON_GLOW":
            # Vivid neon outer color + hot core tint that works on BOTH flat 2D layers AND 3D geometry!
            neon_col = tuple(eff.color_a)
            core_col = tuple(eff.color_b)
            core_amt = max(0.0, min(0.85, (1.0 - float(eff.softness)) * 0.65))
            if getattr(layer, "is_3d", False):
                lw = nodes.new("ShaderNodeLayerWeight")
                lw.inputs["Blend"].default_value = max(0.05, min(0.95, float(eff.softness)))
                _, neon_mix = compat.mix_rgba_node(nodes, links, "MIX", lw.outputs["Facing"], core_col, neon_col)
            else:
                # 2D flat layers have constant camera-facing normal, so blend vivid neon body with hot core directly
                _, neon_mix = compat.mix_rgba_node(nodes, links, "MIX", core_amt, neon_col, core_col)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, neon_mix)
            base_glow = 1.0 + max(0.0, float(eff.intensity)) * 4.5 * mix_fac
            if eff.speed > 0.01:
                # Subtle organic neon flicker driven by ML_Time
                _, t_freq = _math_node(nodes, links, "MULTIPLY", time_out, eff.speed * 1.7)
                _, flick = _math_node(nodes, links, "SINE", t_freq)
                _, flick_amp = _math_node(nodes, links, "MULTIPLY", flick, eff.amount * 0.35)
                _, flick_fac = _math_node(nodes, links, "ADD", 1.0, flick_amp, clamp=False)
                _, neon_strength = _math_node(nodes, links, "MULTIPLY", base_glow, flick_fac)
            else:
                neon_strength = base_glow
            if isinstance(emission_boost, (int, float)) and isinstance(neon_strength, (int, float)):
                emission_boost = max(float(emission_boost), float(neon_strength))
            else:
                _, emission_boost = _math_node(nodes, links, "MAXIMUM", emission_boost, neon_strength)

        elif etype == "STROKE_OUTLINE":
            # 2D layers get a crisp geometric offset outline via fx_extras; 3D layers also get a Fresnel rim
            if getattr(layer, "is_3d", False):
                lw = nodes.new("ShaderNodeLayerWeight")
                lw.inputs["Blend"].default_value = max(0.05, min(0.95, eff.radius * 8.0))
                _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", lw.outputs["Fresnel"], cur_col, tuple(eff.color_a))

        elif etype == "POSTERIZE":
            steps = max(1.0, round(float(eff.scale)) - 1.0)
            _, mul = _vec_math_node(nodes, links, "SCALE", cur_col, scale=steps)
            _, biased = _vec_math_node(nodes, links, "ADD", mul, (0.5, 0.5, 0.5))
            _, fl = _vec_math_node(nodes, links, "FLOOR", biased)
            _, post = _vec_math_node(nodes, links, "SCALE", fl, scale=1.0 / steps)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, post, clamp_result=True)

        elif etype == "THRESHOLD":
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(cur_col, bw.inputs["Color"])
            _, mask = _math_node(nodes, links, "GREATER_THAN", bw.outputs["Val"], eff.threshold)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, mask)

        # --- Generate Effects ---
        elif etype == "GRADIENT_RAMP":
            sx = float(eff.offset_x)
            sy = float(eff.offset_y)
            ex = float(getattr(eff, "end_x", 0.5))
            ey = float(getattr(eff, "end_y", 0.0))
            dx = ex - sx
            dy = ey - sy
            # Project onto pure 2D XY plane (z = 0) so Generated coords on Curves/Text/SVG never add Z-distance bias
            _, uv2d = _vec_math_node(nodes, links, "MULTIPLY", uv_out, (1.0, 1.0, 0.0))
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv2d, (sx, sy, 0.0))
            if eff.mode == "RADIAL":
                # Radial Ramp: Start point = center (color_a), End point = outer radius (color_b)
                r_end = max(1e-4, math.hypot(dx, dy))
                _, dist = _vec_math_node(nodes, links, "LENGTH", rel)
                _, grad_fac = _math_node(nodes, links, "DIVIDE", dist, r_end, clamp=True)
            else:
                # Linear Ramp: exact projection onto (End - Start)
                len_sq = max(1e-5, dx * dx + dy * dy)
                _, proj = _vec_math_node(nodes, links, "DOT_PRODUCT", rel, (dx / len_sq, dy / len_sq, 0.0))
                _, grad_fac = _math_node(nodes, links, "ADD", proj, 0.0, clamp=True)
            ramp = nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].color = tuple(eff.color_a)
            ramp.color_ramp.elements[1].color = tuple(eff.color_b)
            links.new(grad_fac, ramp.inputs["Fac"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, ramp.outputs["Color"])

        elif etype == "FOUR_COLOR_GRADIENT":
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(uv_out, sep.inputs["Vector"])
            _, bot = compat.mix_rgba_node(nodes, links, "MIX", sep.outputs["X"], tuple(eff.color_a), tuple(eff.color_b))
            _, top = compat.mix_rgba_node(nodes, links, "MIX", sep.outputs["X"], tuple(eff.color_c), tuple(eff.color_d))
            _, quad = compat.mix_rgba_node(nodes, links, "MIX", sep.outputs["Y"], bot, top)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, quad)

        elif etype == "FILL_COLOR":
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, tuple(eff.color_a))

        elif etype == "CHECKER_GRID":
            # True After Effects-style procedural Grid lines with independent X/Y grid scale & line width
            grid_x = max(1.0, float(eff.scale))
            grid_y = max(1.0, float(getattr(eff, "scale_y", grid_x / max(0.1, aspect))))
            half_w = max(0.002, min(0.501, float(eff.radius) * 0.5))
            feather = min(0.006, half_w * 0.35)
            sep_g = nodes.new("ShaderNodeSeparateXYZ")
            links.new(uv_out, sep_g.inputs["Vector"])
            _, sx_g = _math_node(nodes, links, "MULTIPLY", sep_g.outputs["X"], grid_x)
            _, sy_g = _math_node(nodes, links, "MULTIPLY", sep_g.outputs["Y"], grid_y)
            _, fx_g = _math_node(nodes, links, "FRACT", sx_g)
            _, fy_g = _math_node(nodes, links, "FRACT", sy_g)
            _, inv_fx = _math_node(nodes, links, "SUBTRACT", 1.0, fx_g)
            _, inv_fy = _math_node(nodes, links, "SUBTRACT", 1.0, fy_g)
            _, dx_g = _math_node(nodes, links, "MINIMUM", fx_g, inv_fx)
            _, dy_g = _math_node(nodes, links, "MINIMUM", fy_g, inv_fy)
            _, d_edge = _math_node(nodes, links, "MINIMUM", dx_g, dy_g)
            mr_g = nodes.new("ShaderNodeMapRange")
            mr_g.clamp = True
            mr_g.inputs["From Min"].default_value = max(0.0, half_w - feather)
            mr_g.inputs["From Max"].default_value = half_w + feather
            mr_g.inputs["To Min"].default_value = 0.0 if eff.invert else 1.0
            mr_g.inputs["To Max"].default_value = 1.0 if eff.invert else 0.0
            links.new(d_edge, mr_g.inputs["Value"])
            _, grid_fac = _math_node(nodes, links, "MULTIPLY", mr_g.outputs["Result"], mix_fac, clamp=True)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", grid_fac, cur_col, tuple(eff.color_a))

        elif etype == "NOISE_PLASMA":
            noise = nodes.new("ShaderNodeTexNoise")
            noise.noise_dimensions = "4D"
            noise.inputs["Scale"].default_value = max(0.5, eff.scale)
            noise.inputs["Detail"].default_value = 6.0
            noise.inputs["Distortion"].default_value = max(0.0, eff.amount * 2.0)
            links.new(uv_out, noise.inputs["Vector"])
            _, w_anim = _math_node(nodes, links, "MULTIPLY", time_out, max(0.01, eff.speed) * 0.03)
            links.new(w_anim, noise.inputs["W"])
            ramp = nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.2
            ramp.color_ramp.elements[0].color = tuple(eff.color_a)
            mid = ramp.color_ramp.elements.new(0.55)
            mid.color = tuple(eff.color_b)
            ramp.color_ramp.elements[2].position = 0.85
            ramp.color_ramp.elements[2].color = tuple(eff.color_c)
            links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, ramp.outputs["Color"])

        # --- Color Correction ---
        elif etype == "BRIGHT_CONTRAST":
            bc = nodes.new("ShaderNodeBrightContrast")
            bc.inputs["Bright"].default_value = float(eff.offset_x)
            bc.inputs["Contrast"].default_value = float(eff.amount)
            links.new(cur_col, bc.inputs["Color"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, bc.outputs["Color"])

        elif etype == "HUE_SATURATION":
            hs = nodes.new("ShaderNodeHueSaturation")
            hs.inputs["Hue"].default_value = (0.5 + eff.angle / 360.0) % 1.0
            hs.inputs["Saturation"].default_value = max(0.0, float(eff.intensity))
            hs.inputs["Value"].default_value = max(0.0, 1.0 + float(eff.offset_x))
            hs.inputs["Fac"].default_value = mix_fac
            links.new(cur_col, hs.inputs["Color"])
            cur_col = hs.outputs["Color"]

        elif etype == "EXPOSURE":
            gain = 2.0 ** max(-6.0, min(6.0, float(eff.amount)))
            _, exp_col = _vec_math_node(nodes, links, "SCALE", cur_col, scale=gain)
            gamma = nodes.new("ShaderNodeGamma")
            gamma.inputs["Gamma"].default_value = max(0.1, float(eff.intensity))
            links.new(exp_col, gamma.inputs["Color"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, gamma.outputs["Color"])

        elif etype == "LEVELS":
            black_pt = max(0.0, min(0.95, float(eff.offset_x)))
            white_pt = max(black_pt + 0.05, min(2.0, float(eff.intensity)))
            mr = nodes.new("ShaderNodeMapRange")
            mr.data_type = "FLOAT_VECTOR"
            mr.clamp = True
            mr.inputs["From Min"].default_value = (black_pt, black_pt, black_pt)
            mr.inputs["From Max"].default_value = (white_pt, white_pt, white_pt)
            links.new(cur_col, mr.inputs["Vector"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, mr.outputs["Vector"])

        elif etype == "TINT":
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(cur_col, bw.inputs["Color"])
            _, duo = compat.mix_rgba_node(nodes, links, "MIX", bw.outputs["Val"], tuple(eff.color_a), tuple(eff.color_b))
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, duo)

        elif etype == "TRITONE":
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(cur_col, bw.inputs["Color"])
            ramp = nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].color = tuple(eff.color_a)
            mid = ramp.color_ramp.elements.new(0.5)
            mid.color = tuple(eff.color_b)
            ramp.color_ramp.elements[2].color = tuple(eff.color_c)
            links.new(bw.outputs["Val"], ramp.inputs["Fac"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, ramp.outputs["Color"])

        elif etype == "INVERT":
            inv = nodes.new("ShaderNodeInvert")
            inv.inputs["Fac"].default_value = mix_fac
            links.new(cur_col, inv.inputs["Color"])
            cur_col = inv.outputs["Color"]

        # --- Film & Finish ---
        elif etype in ("FILM_GRAIN", "SCANLINES", "VIGNETTE"):
            before_blur = (last_blur_idx >= 0 and ei < last_blur_idx)
            coord = uv_out if (etype == "VIGNETTE" or before_blur) else screen_uv
            eff_aspect = 1.0 if (etype == "VIGNETTE" or before_blur) else aspect
            mul_s, add_s = fx_extras.build_film_factors(
                nodes, links, coord, time_out, [eff], res_x, res_y, aspect=eff_aspect
            )
            if mul_s is not None:
                sc_node = nodes.new("ShaderNodeVectorMath")
                sc_node.operation = "SCALE"
                links.new(cur_col, sc_node.inputs[0])
                links.new(mul_s, sc_node.inputs["Scale"])
                cur_col = sc_node.outputs[0]
            if add_s is not None:
                comb_a = nodes.new("ShaderNodeCombineXYZ")
                links.new(add_s, comb_a.inputs["X"])
                links.new(add_s, comb_a.inputs["Y"])
                links.new(add_s, comb_a.inputs["Z"])
                _, added_col = _vec_math_node(nodes, links, "ADD", cur_col, comb_a.outputs[0])
                _, cur_col = _vec_math_node(nodes, links, "MAXIMUM", added_col, (0.0, 0.0, 0.0))

        elif etype == "SCANIMATE":
            # Scanimate CRT scanlines + analog phosphor colorizer + luminous bloom boost
            scan_depth = max(0.0, min(1.0, float(eff.softness))) * 0.58 * mix_fac
            if scan_depth > 1e-4:
                sep_sc = nodes.new("ShaderNodeSeparateXYZ")
                links.new(screen_uv, sep_sc.inputs["Vector"])
                _, sc_arg = _math_node(nodes, links, "MULTIPLY", sep_sc.outputs["Y"], 180.0 * math.tau)
                _, sc_ph = _math_node(nodes, links, "MULTIPLY", time_out, float(eff.speed) * 0.4)
                _, sc_sum = _math_node(nodes, links, "ADD", sc_arg, sc_ph)
                _, sc_sin = _math_node(nodes, links, "SINE", sc_sum)
                _, sc_01 = _math_node(nodes, links, "MULTIPLY_ADD", sc_sin, 0.5, 0.5)
                _, sc_sub = _math_node(nodes, links, "MULTIPLY", sc_01, scan_depth)
                _, sc_mul = _math_node(nodes, links, "SUBTRACT", 1.0, sc_sub)
                sc_node = nodes.new("ShaderNodeVectorMath")
                sc_node.operation = "SCALE"
                links.new(cur_col, sc_node.inputs[0])
                links.new(sc_mul, sc_node.inputs["Scale"])
                cur_col = sc_node.outputs[0]

            col_mix = max(0.0, min(1.0, float(eff.threshold))) * mix_fac
            if col_mix > 1e-4:
                # Classic Scanimate analog video colorizer: luminance drives phosphor tint -> hot CRT highlights
                lum_n = nodes.new("ShaderNodeRGBToBW")
                links.new(cur_col, lum_n.inputs["Color"])
                tint_rgb = (float(eff.color_a[0]), float(eff.color_a[1]), float(eff.color_a[2]))
                # Colorize midtones with phosphor tint and push bright highlights toward warm CRT white
                sc_tint = nodes.new("ShaderNodeVectorMath")
                sc_tint.operation = "SCALE"
                sc_tint.inputs[0].default_value = tint_rgb
                links.new(lum_n.outputs["Val"], sc_tint.inputs["Scale"])
                _, hi_pow = _math_node(nodes, links, "POWER", lum_n.outputs["Val"], 2.2)
                _, hi_fac = _math_node(nodes, links, "MULTIPLY", hi_pow, 0.65)
                comb_hi = nodes.new("ShaderNodeCombineXYZ")
                links.new(hi_fac, comb_hi.inputs["X"])
                links.new(hi_fac, comb_hi.inputs["Y"])
                links.new(hi_fac, comb_hi.inputs["Z"])
                _, synth_col = _vec_math_node(nodes, links, "ADD", sc_tint.outputs[0], comb_hi.outputs[0])
                mix_sc = nodes.new("ShaderNodeMix")
                mix_sc.data_type = "RGBA"
                mix_sc.blend_type = "MIX"
                mix_sc.inputs["Factor"].default_value = col_mix
                links.new(cur_col, mix_sc.inputs["A"])
                links.new(synth_col, mix_sc.inputs["B"])
                cur_col = mix_sc.outputs["Result"]

            bloom_amt = max(0.0, float(eff.radius)) * mix_fac
            if bloom_amt > 1e-4:
                if isinstance(emission_boost, (int, float)):
                    emission_boost = float(emission_boost) + bloom_amt * 1.4
                else:
                    _, emission_boost = _math_node(nodes, links, "ADD", emission_boost, bloom_amt * 1.4)

        # --- Classic After Effects Transitions (Wipes) ---
        elif etype == "LINEAR_WIPE":
            rad = math.radians(float(eff.angle))
            dx, dy = math.cos(rad), math.sin(rad)
            comp = max(0.0, min(1.0, float(eff.amount)))
            feather = max(0.002, float(eff.softness) * 0.5)
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
            _, proj = _vec_math_node(nodes, links, "DOT_PRODUCT", rel, (dx, dy, 0.0))
            _, norm_p = _math_node(nodes, links, "ADD", proj, 0.5)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = comp - feather * 0.5
            mr.inputs["From Max"].default_value = comp + feather * 0.5
            mr.inputs["To Min"].default_value = 1.0 if eff.invert else 0.0
            mr.inputs["To Max"].default_value = 0.0 if eff.invert else 1.0
            links.new(norm_p, mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        elif etype == "RADIAL_WIPE":
            comp = max(0.0, min(1.0, float(eff.amount)))
            feather = max(0.002, float(eff.softness) * 0.25)
            start_off = (float(eff.angle) % 360.0) / 360.0
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(rel, sep.inputs["Vector"])
            _, ang_rad = _math_node(nodes, links, "ARCTAN2", sep.outputs["X"], sep.outputs["Y"])
            _, ang_norm = _math_node(nodes, links, "DIVIDE", ang_rad, math.tau)
            _, ang_shift = _math_node(nodes, links, "ADD", ang_norm, 1.0 - start_off)
            _, ang_frac = _math_node(nodes, links, "FRACT", ang_shift)
            if eff.invert:
                _, ang_frac = _math_node(nodes, links, "SUBTRACT", 1.0, ang_frac)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = comp - feather * 0.5
            mr.inputs["From Max"].default_value = comp + feather * 0.5
            mr.inputs["To Min"].default_value = 0.0
            mr.inputs["To Max"].default_value = 1.0
            links.new(ang_frac, mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        elif etype == "VENETIAN_BLINDS":
            rad = math.radians(float(eff.angle))
            dx, dy = math.cos(rad), math.sin(rad)
            comp = max(0.0, min(1.0, float(eff.amount)))
            strips = max(1.0, float(eff.scale))
            feather = max(0.002, float(eff.softness) * 0.35)
            _, proj = _vec_math_node(nodes, links, "DOT_PRODUCT", uv_out, (dx, dy, 0.0))
            _, scaled = _math_node(nodes, links, "MULTIPLY", proj, strips)
            _, cell = _math_node(nodes, links, "FRACT", scaled)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = comp - feather * 0.5
            mr.inputs["From Max"].default_value = comp + feather * 0.5
            mr.inputs["To Min"].default_value = 1.0 if eff.invert else 0.0
            mr.inputs["To Max"].default_value = 0.0 if eff.invert else 1.0
            links.new(cell, mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        elif etype == "IRIS_WIPE":
            comp = max(0.0, min(1.0, float(eff.amount)))
            feather = max(0.002, float(eff.softness) * 0.35)
            cutoff = (1.0 - comp) * 0.72
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
            _, dist = _vec_math_node(nodes, links, "LENGTH", rel)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = cutoff - feather * 0.5
            mr.inputs["From Max"].default_value = cutoff + feather * 0.5
            mr.inputs["To Min"].default_value = 0.0 if eff.invert else 1.0
            mr.inputs["To Max"].default_value = 1.0 if eff.invert else 0.0
            links.new(dist, mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        # --- Classic After Effects Generators ---
        elif etype == "CHECKERBOARD":
            chk = nodes.new("ShaderNodeTexChecker")
            chk.inputs["Scale"].default_value = max(1.0, float(eff.scale))
            chk.inputs["Color1"].default_value = tuple(eff.color_a)
            chk.inputs["Color2"].default_value = tuple(eff.color_b)
            links.new(uv_out, chk.inputs["Vector"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, chk.outputs["Color"])

        elif etype == "CIRCLE_GEN":
            cx_v = max(0.0, min(1.0, float(eff.offset_x)))
            cy_v = max(0.0, min(1.0, float(eff.offset_y)))
            rad_v = max(0.005, float(eff.radius))
            feather = max(0.002, float(eff.softness) * 0.5)
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (cx_v, cy_v, 0.0))
            _, dist = _vec_math_node(nodes, links, "LENGTH", rel)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = rad_v - feather * 0.5
            mr.inputs["From Max"].default_value = rad_v + feather * 0.5
            mr.inputs["To Min"].default_value = 0.0 if eff.invert else 1.0
            mr.inputs["To Max"].default_value = 1.0 if eff.invert else 0.0
            links.new(dist, mr.inputs["Value"])
            _, blend_fac = _math_node(nodes, links, "MULTIPLY", mr.outputs["Result"], mix_fac, clamp=True)
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", blend_fac, cur_col, tuple(eff.color_a))

        elif etype == "FRACTAL_NOISE":
            noise = nodes.new("ShaderNodeTexNoise")
            noise.noise_dimensions = "4D"
            noise.inputs["Scale"].default_value = max(0.2, float(eff.scale))
            noise.inputs["Detail"].default_value = 6.0
            noise.inputs["Roughness"].default_value = 0.55
            links.new(uv_out, noise.inputs["Vector"])
            _, t_ev = _math_node(nodes, links, "MULTIPLY", time_out, float(eff.speed) * 0.04)
            links.new(t_ev, noise.inputs["W"])
            # Contrast & brightness shaping around 0.5
            _, centered = _math_node(nodes, links, "SUBTRACT", noise.outputs["Fac"], 0.5)
            _, contrasted = _math_node(nodes, links, "MULTIPLY", centered, max(0.05, float(eff.amount) * 2.0))
            _, shifted = _math_node(nodes, links, "ADD", contrasted, 0.5 + float(eff.offset_x), clamp=True)
            if eff.invert:
                _, shifted = _math_node(nodes, links, "SUBTRACT", 1.0, shifted, clamp=True)
            comb_fn = nodes.new("ShaderNodeCombineXYZ")
            links.new(shifted, comb_fn.inputs["X"])
            links.new(shifted, comb_fn.inputs["Y"])
            links.new(shifted, comb_fn.inputs["Z"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, comb_fn.outputs["Vector"])

        # --- Classic After Effects Stylize ---
        elif etype == "CC_LIGHT_SWEEP":
            rad = math.radians(float(eff.angle))
            dx, dy = math.cos(rad), math.sin(rad)
            center_pos = float(eff.offset_x)
            width = max(0.01, float(eff.radius))
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
            _, proj = _vec_math_node(nodes, links, "DOT_PRODUCT", rel, (dx, dy, 0.0))
            _, norm_p = _math_node(nodes, links, "ADD", proj, 0.5)
            _, diff = _math_node(nodes, links, "SUBTRACT", norm_p, center_pos)
            _, adiff = _math_node(nodes, links, "ABSOLUTE", diff)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = 0.0
            mr.inputs["From Max"].default_value = width
            mr.inputs["To Min"].default_value = 1.0
            mr.inputs["To Max"].default_value = 0.0
            links.new(adiff, mr.inputs["Value"])
            _, sweep_sq = _math_node(nodes, links, "MULTIPLY", mr.outputs["Result"], mr.outputs["Result"])
            _, sweep_str = _math_node(nodes, links, "MULTIPLY", sweep_sq, max(0.0, float(eff.intensity)) * mix_fac)
            ca = tuple(eff.color_a)
            _, sweep_col = _vec_math_node(nodes, links, "SCALE", (ca[0], ca[1], ca[2]), scale=sweep_str)
            _, cur_col = _vec_math_node(nodes, links, "ADD", cur_col, sweep_col)

        elif etype == "ROUGHEN_EDGES":
            noise = nodes.new("ShaderNodeTexNoise")
            noise.noise_dimensions = "4D"
            noise.inputs["Scale"].default_value = max(0.5, float(eff.scale))
            noise.inputs["Detail"].default_value = 5.0
            links.new(uv_out, noise.inputs["Vector"])
            _, t_ev = _math_node(nodes, links, "MULTIPLY", time_out, float(eff.speed) * 0.03)
            links.new(t_ev, noise.inputs["W"])
            border = max(0.0, min(0.95, float(eff.amount)))
            soft = max(0.01, float(eff.softness) * 0.4)
            # Combine noise with radial edge distance so edges erode organically
            _, rel = _vec_math_node(nodes, links, "SUBTRACT", uv_out, (0.5, 0.5, 0.0))
            _, edge_d = _vec_math_node(nodes, links, "LENGTH", rel)
            _, n_scaled = _math_node(nodes, links, "MULTIPLY", noise.outputs["Fac"], border)
            _, eroded = _math_node(nodes, links, "SUBTRACT", cur_alpha, n_scaled)
            _, edge_bias = _math_node(nodes, links, "MULTIPLY", edge_d, border * 0.5)
            _, eroded2 = _math_node(nodes, links, "SUBTRACT", eroded, edge_bias)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = 0.5 - soft * 0.5
            mr.inputs["From Max"].default_value = 0.5 + soft * 0.5
            mr.inputs["To Min"].default_value = 0.0
            mr.inputs["To Max"].default_value = 1.0
            links.new(eroded2, mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        elif etype == "FIND_EDGES":
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(cur_col, bw.inputs["Color"])
            if _allow_spatial:
                step_uv = 0.004
                c_r, _ = _sample_prior_at_uv(_offset_uv(step_uv, 0.0), effects[:ei])
                c_u, _ = _sample_prior_at_uv(_offset_uv(0.0, step_uv), effects[:ei])
                bw_r = nodes.new("ShaderNodeRGBToBW")
                bw_u = nodes.new("ShaderNodeRGBToBW")
                links.new(c_r, bw_r.inputs["Color"])
                links.new(c_u, bw_u.inputs["Color"])
                _, gx = _math_node(nodes, links, "SUBTRACT", bw_r.outputs["Val"], bw.outputs["Val"])
                _, gy = _math_node(nodes, links, "SUBTRACT", bw_u.outputs["Val"], bw.outputs["Val"])
                _, agx = _math_node(nodes, links, "ABSOLUTE", gx)
                _, agy = _math_node(nodes, links, "ABSOLUTE", gy)
                _, mag = _math_node(nodes, links, "ADD", agx, agy)
                _, boosted = _math_node(nodes, links, "MULTIPLY", mag, max(0.5, float(eff.intensity) * 4.0), clamp=True)
            else:
                _, boosted = _math_node(nodes, links, "MULTIPLY", bw.outputs["Val"], max(0.5, float(eff.intensity)), clamp=True)
            if not eff.invert:
                # Classic AE Find Edges shows dark ink lines on white background (Invert flips to white on black)
                _, edge_v = _math_node(nodes, links, "SUBTRACT", 1.0, boosted, clamp=True)
            else:
                edge_v = boosted
            comb_e = nodes.new("ShaderNodeCombineXYZ")
            links.new(edge_v, comb_e.inputs["X"])
            links.new(edge_v, comb_e.inputs["Y"])
            links.new(edge_v, comb_e.inputs["Z"])
            _, cur_col = compat.mix_rgba_node(nodes, links, "MIX", mix_fac, cur_col, comb_e.outputs["Vector"])

        # --- Classic After Effects Color Correction ---
        elif etype == "VIBRANCE":
            hsv = nodes.new("ShaderNodeHueSaturation")
            hsv.inputs["Hue"].default_value = 0.5
            # Vibrance boosts saturation smoothly without blowing out highlights
            sat_val = max(0.0, 1.0 + float(eff.amount) * 0.75 * float(eff.intensity))
            hsv.inputs["Saturation"].default_value = sat_val
            hsv.inputs["Value"].default_value = 1.0
            hsv.inputs["Fac"].default_value = mix_fac
            links.new(cur_col, hsv.inputs["Color"])
            cur_col = hsv.outputs["Color"]

        elif etype == "PHOTO_FILTER":
            density = max(0.0, min(1.0, float(eff.amount))) * mix_fac
            _, filtered = compat.mix_rgba_node(nodes, links, "MULTIPLY", density, cur_col, tuple(eff.color_a))
            cur_col = filtered

        # --- Classic After Effects Keying & Matte ---
        elif etype == "EXTRACT_LUMA":
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(cur_col, bw.inputs["Color"])
            thr = max(0.0, min(1.0, float(eff.threshold)))
            soft = max(0.005, float(eff.softness) * 0.5)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = thr
            mr.inputs["From Max"].default_value = min(1.0, thr + soft)
            mr.inputs["To Min"].default_value = 1.0 if eff.invert else 0.0
            mr.inputs["To Max"].default_value = 0.0 if eff.invert else 1.0
            links.new(bw.outputs["Val"], mr.inputs["Value"])
            _, cur_alpha = _math_node(nodes, links, "MULTIPLY", cur_alpha, mr.outputs["Result"], clamp=True)

        elif etype == "SIMPLE_CHOKER":
            choke = max(-0.85, min(0.85, float(eff.amount)))
            soft = max(0.005, float(eff.softness) * 0.25)
            lo_c = max(0.0, choke)
            hi_c = min(1.0, 1.0 + min(0.0, choke))
            if hi_c <= lo_c + 0.01:
                hi_c = min(1.0, lo_c + max(0.01, soft))
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = lo_c
            mr.inputs["From Max"].default_value = hi_c
            mr.inputs["To Min"].default_value = 0.0
            mr.inputs["To Max"].default_value = 1.0
            links.new(cur_alpha, mr.inputs["Value"])
            cur_alpha = mr.outputs["Result"]

    return cur_col, cur_alpha, emission_boost


# ---------------------------------------------------------------------------
# 14 Blend Modes Final Shader Closure
# ---------------------------------------------------------------------------

def _build_blend_mode_output(nodes, links, mat, layer, color_out, alpha_out, emission_boost, alpha_mul: float = 1.0, ghost_pass: bool = False):
    """Connect final color & alpha through the selected Blend Mode (all 14 modes)."""
    mode = layer.blend_mode

    # Opacity node (live updated per frame without full shader rebuild!)
    op_node = nodes.new("ShaderNodeValue")
    op_node.name = "ML_Opacity"
    op_node.outputs[0].default_value = max(0.0, min(1.0, layer.opacity / 100.0))
    _, final_alpha = _math_node(nodes, links, "MULTIPLY", alpha_out, op_node.outputs[0], clamp=True)
    if alpha_mul < 0.999:
        _, final_alpha = _math_node(nodes, links, "MULTIPLY", final_alpha, max(0.0, float(alpha_mul)), clamp=True)

    out_node = nodes.new("ShaderNodeOutputMaterial")

    if mode == "MULTIPLY":
        # Colored Transparent BSDF literally multiplies background scene rays!
        # Reads like paint on a brick wall in EEVEE & Cycles!
        _, tinted = compat.mix_rgba_node(nodes, links, "MIX", final_alpha, (1.0, 1.0, 1.0, 1.0), color_out)
        transp = nodes.new("ShaderNodeBsdfTransparent")
        links.new(tinted, transp.inputs["Color"])
        links.new(transp.outputs["BSDF"], out_node.inputs["Surface"])
        compat.set_material_alpha_blended(mat)
        return

    if mode in ("ADD", "SCREEN", "COLOR_DODGE", "LIGHTEN"):
        # Additive / Screen luminous compositing over the 3D scene
        emit = nodes.new("ShaderNodeEmission")
        if mode == "SCREEN":
            # Soft screen: brighten darks less aggressively than pure ADD
            _, scr_col = compat.mix_rgba_node(nodes, links, "MIX", 0.75, color_out, color_out)
            links.new(scr_col, emit.inputs["Color"])
            strength_mul = 0.85
        elif mode == "COLOR_DODGE":
            _, dodge = _vec_math_node(nodes, links, "SCALE", color_out, scale=1.6)
            links.new(dodge, emit.inputs["Color"])
            strength_mul = 1.35
        else:
            links.new(color_out, emit.inputs["Color"])
            strength_mul = 1.0

        _, scaled_strength = _math_node(nodes, links, "MULTIPLY", final_alpha, emission_boost)
        _, final_strength = _math_node(nodes, links, "MULTIPLY", scaled_strength, strength_mul)
        links.new(final_strength, emit.inputs["Strength"])

        transp = nodes.new("ShaderNodeBsdfTransparent")
        add_sh = nodes.new("ShaderNodeAddShader")
        links.new(transp.outputs["BSDF"], add_sh.inputs[0])
        links.new(emit.outputs["Emission"], add_sh.inputs[1])
        links.new(add_sh.outputs["Shader"], out_node.inputs["Surface"])
        compat.set_material_alpha_blended(mat)
        return

    if mode in ("DARKEN", "COLOR_BURN"):
        # Deep shadow multiply tinting
        if mode == "COLOR_BURN":
            gamma = nodes.new("ShaderNodeGamma")
            gamma.inputs["Gamma"].default_value = 1.8
            links.new(color_out, gamma.inputs["Color"])
            darkened = gamma.outputs["Color"]
        else:
            darkened = color_out
        _, tinted = compat.mix_rgba_node(nodes, links, "MIX", final_alpha, (1.0, 1.0, 1.0, 1.0), darkened)
        transp = nodes.new("ShaderNodeBsdfTransparent")
        links.new(tinted, transp.inputs["Color"])
        links.new(transp.outputs["BSDF"], out_node.inputs["Surface"])
        compat.set_material_alpha_blended(mat)
        return

    if mode in ("OVERLAY", "SOFT_LIGHT", "HARD_LIGHT", "DIFFERENCE", "EXCLUSION", "COLOR"):
        # Hybrid contrast/color blend: combines colored transparent filter + emissive highlight layer
        transp_tint = nodes.new("ShaderNodeBsdfTransparent")
        if mode in ("DIFFERENCE", "EXCLUSION"):
            inv = nodes.new("ShaderNodeInvert")
            inv.inputs["Fac"].default_value = 0.85 if mode == "DIFFERENCE" else 0.55
            links.new(color_out, inv.inputs["Color"])
            _, filt = compat.mix_rgba_node(nodes, links, "MIX", final_alpha, (1.0, 1.0, 1.0, 1.0), inv.outputs["Color"])
        else:
            contrast = 0.55 if mode == "SOFT_LIGHT" else (0.95 if mode == "HARD_LIGHT" else 0.75)
            _, filt = compat.mix_rgba_node(nodes, links, "MIX", final_alpha, (1.0, 1.0, 1.0, 1.0), color_out)
            _, filt = compat.mix_rgba_node(nodes, links, "MIX", contrast, (1.0, 1.0, 1.0, 1.0), filt)
        links.new(filt, transp_tint.inputs["Color"])

        emit = nodes.new("ShaderNodeEmission")
        links.new(color_out, emit.inputs["Color"])
        emit_scale = 0.35 if mode == "SOFT_LIGHT" else (0.75 if mode == "HARD_LIGHT" else 0.55)
        _, e_str = _math_node(nodes, links, "MULTIPLY", final_alpha, emit_scale)
        links.new(e_str, emit.inputs["Strength"])

        add_sh = nodes.new("ShaderNodeAddShader")
        links.new(transp_tint.outputs["BSDF"], add_sh.inputs[0])
        links.new(emit.outputs["Emission"], add_sh.inputs[1])
        links.new(add_sh.outputs["Shader"], out_node.inputs["Surface"])
        compat.set_material_alpha_blended(mat)
        return

    # NORMAL mode: Clean Emission (crisp motion-graphics colors unaffected by scene shading)
    emit = nodes.new("ShaderNodeEmission")
    links.new(color_out, emit.inputs["Color"])
    if isinstance(emission_boost, (int, float)):
        emit.inputs["Strength"].default_value = float(emission_boost)
    else:
        links.new(emission_boost, emit.inputs["Strength"])

    # Hardware Z-depth sorting: opaque SOLID / TEXT / SHAPE / SVG layers (Normal blend, 100% opacity, no masks/mattes/alpha FX)
    # connect Emission DIRECTLY to Material Output (no Transparent BSDF!) + DITHERED so Blender 5.x EEVEE compiles them as
    # true opaque depth-writing surfaces — guaranteeing Timeline stack order is ALWAYS respected!
    _ALPHA_FX_TYPES = {
        "GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR", "GLOW", "NEON_GLOW",
        "DROP_SHADOW", "STROKE_OUTLINE", "ROUGHEN_EDGES", "LINEAR_WIPE", "RADIAL_WIPE",
        "VENETIAN_BLINDS", "IRIS_WIPE", "EXTRACT_LUMA", "SIMPLE_CHOKER", "VIGNETTE",
        "CIRCLE_GEN", "CHECKER_GRID",
    }
    has_active_mask = any(getattr(m, "enabled", True) for m in getattr(layer, "masks", ()))
    has_alpha_fx = bool(getattr(layer, "effects_enabled", True)) and any(
        getattr(e, "enabled", True) and getattr(e, "effect_type", "") in _ALPHA_FX_TYPES
        for e in getattr(layer, "effects", ())
    )
    has_matte = getattr(layer, "track_matte_type", "NONE") != "NONE"
    base_col_alpha = 1.0
    if layer.layer_type in ("SOLID", "SVG") and len(getattr(layer, "solid_color", ())) >= 4:
        base_col_alpha = float(layer.solid_color[3])
    elif layer.layer_type == "TEXT" and len(getattr(layer, "text_color", ())) >= 4:
        base_col_alpha = float(layer.text_color[3])
    elif layer.layer_type == "SHAPE" and len(getattr(layer, "fill_color", ())) >= 4:
        base_col_alpha = float(layer.fill_color[3])

    is_opaque_2d_or_3d = (
        not ghost_pass
        and alpha_mul >= 0.999
        and layer.opacity >= 99.5
        and base_col_alpha >= 0.995
        and layer.layer_type in ("SOLID", "TEXT", "SHAPE", "SVG")
        and not has_active_mask
        and not has_matte
        and not has_alpha_fx
    )
    if is_opaque_2d_or_3d:
        links.new(emit.outputs["Emission"], out_node.inputs["Surface"])
        compat.set_material_opaque_dithered(mat)
    else:
        transp = nodes.new("ShaderNodeBsdfTransparent")
        mix_sh = nodes.new("ShaderNodeMixShader")
        links.new(final_alpha, mix_sh.inputs["Fac"])
        links.new(transp.outputs["BSDF"], mix_sh.inputs[1])
        links.new(emit.outputs["Emission"], mix_sh.inputs[2])
        links.new(mix_sh.outputs["Shader"], out_node.inputs["Surface"])
        if not ghost_pass and alpha_mul >= 0.999 and layer.opacity >= 99.5 and layer.layer_type in ("IMAGE", "VIDEO") and not has_alpha_fx:
            compat.set_material_opaque_dithered(mat)
        else:
            compat.set_material_alpha_blended(mat)


# ---------------------------------------------------------------------------
# Reflective Floor Procedural Material
# ---------------------------------------------------------------------------

def _rebuild_reflective_floor_material(scene: bpy.types.Scene, layer) -> None:
    mat = _get_or_create_material(f"ML_Mat_{layer.uid}")
    tree = mat.node_tree
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    tex_coord = nodes.new("ShaderNodeTexCoord")

    # Procedural Breakup Map (organic roughness patches)
    breakup = nodes.new("ShaderNodeTexNoise")
    breakup.inputs["Scale"].default_value = max(0.5, float(layer.floor_breakup_scale))
    breakup.inputs["Detail"].default_value = 6.0
    breakup.inputs["Roughness"].default_value = 0.65
    links.new(tex_coord.outputs["Object"], breakup.inputs["Vector"])

    # Reflection Streaks (anisotropic stretched directional noise)
    streak_map = nodes.new("ShaderNodeMapping")
    streak_map.inputs["Scale"].default_value = (1.0, 12.0, 1.0)
    links.new(tex_coord.outputs["Object"], streak_map.inputs["Vector"])
    streaks = nodes.new("ShaderNodeTexNoise")
    streaks.inputs["Scale"].default_value = 6.0
    streaks.inputs["Detail"].default_value = 4.0
    links.new(streak_map.outputs["Vector"], streaks.inputs["Vector"])

    # Combine base roughness + gloss blur + breakup + streaks
    base_rough = max(0.0, min(1.0, layer.floor_roughness + layer.floor_gloss_blur * 0.35))
    _, b_mod = _math_node(nodes, links, "MULTIPLY", breakup.outputs["Fac"], layer.floor_breakup_strength * 0.45)
    _, s_mod = _math_node(nodes, links, "MULTIPLY", streaks.outputs["Fac"], layer.floor_streaks * 0.30)
    _, r1 = _math_node(nodes, links, "ADD", base_rough, b_mod)
    _, final_rough = _math_node(nodes, links, "ADD", r1, s_mod, clamp=True)

    # Radial Falloff (fades floor seamlessly into studio void)
    _, centered = _vec_math_node(nodes, links, "SUBTRACT", tex_coord.outputs["UV"], (0.5, 0.5, 0.0))
    _, dist = _vec_math_node(nodes, links, "LENGTH", centered)
    falloff_mr = nodes.new("ShaderNodeMapRange")
    falloff_mr.clamp = True
    falloff_mr.inputs["From Min"].default_value = max(0.05, 0.48 * (1.0 - layer.floor_falloff))
    falloff_mr.inputs["From Max"].default_value = 0.5
    falloff_mr.inputs["To Min"].default_value = 1.0
    falloff_mr.inputs["To Max"].default_value = 0.0 if layer.floor_falloff > 0.01 else 1.0
    links.new(dist, falloff_mr.inputs["Value"])

    op_node = nodes.new("ShaderNodeValue")
    op_node.name = "ML_Opacity"
    op_node.outputs[0].default_value = max(0.0, min(1.0, layer.opacity / 100.0))
    _, alpha_out = _math_node(nodes, links, "MULTIPLY", falloff_mr.outputs["Result"], op_node.outputs[0], clamp=True)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    fc = tuple(layer.floor_color)
    bsdf.inputs["Base Color"].default_value = (fc[0], fc[1], fc[2], 1.0)
    if "Metallic" in bsdf.inputs:
        bsdf.inputs["Metallic"].default_value = max(0.0, min(1.0, layer.floor_reflectivity * 0.85))
    if "IOR" in bsdf.inputs:
        bsdf.inputs["IOR"].default_value = 1.45 + layer.floor_reflectivity * 0.6
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = layer.floor_reflectivity
        bsdf.inputs["Coat Roughness"].default_value = max(0.01, layer.floor_roughness * 0.5)
    links.new(final_rough, bsdf.inputs["Roughness"])

    transp = nodes.new("ShaderNodeBsdfTransparent")
    mix_sh = nodes.new("ShaderNodeMixShader")
    links.new(alpha_out, mix_sh.inputs["Fac"])
    links.new(transp.outputs["BSDF"], mix_sh.inputs[1])
    links.new(bsdf.outputs["BSDF"], mix_sh.inputs[2])

    out_node = nodes.new("ShaderNodeOutputMaterial")
    links.new(mix_sh.outputs["Shader"], out_node.inputs["Surface"])
    compat.set_material_alpha_blended(mat)

    _assign_material(layer.object_ref, mat)


# ---------------------------------------------------------------------------
# Track Matte Shader Masking
# ---------------------------------------------------------------------------

def _apply_track_matte(scene: bpy.types.Scene, nodes, links, layer, uv_socket, alpha_out, screen_uv=None):
    """Apply Alpha / Alpha Inverted / Luma / Luma Inverted track matte."""
    matte_layer = _resolve_matte_layer(scene, layer)
    if matte_layer is None:
        return alpha_out

    mtype = layer.track_matte_type

    # Case 1: Matte source is an Image/Video -> sample directly in UV space!
    if matte_layer.layer_type in ("IMAGE", "VIDEO") and matte_layer.image_ref is not None:
        mc, ma = _sample_image_with_offset(nodes, links, matte_layer.image_ref, uv_socket, 0.0, 0.0)
        if mtype in ("LUMA", "LUMA_INV"):
            bw = nodes.new("ShaderNodeRGBToBW")
            links.new(mc, bw.inputs["Color"])
            mask_sock = bw.outputs["Val"]
        else:
            mask_sock = ma

        if mtype in ("ALPHA_INV", "LUMA_INV"):
            _, mask_sock = _math_node(nodes, links, "SUBTRACT", 1.0, mask_sock, clamp=True)
        _, masked = _math_node(nodes, links, "MULTIPLY", alpha_out, mask_sock, clamp=True)
        return masked

    # Case 1b: Matte source is a GREASE_PENCIL Paint layer -> sample live Write-On rasterized mask in comp Window UV!
    if matte_layer.layer_type == "GREASE_PENCIL":
        from . import gp_paint
        mask_img = gp_paint.sync_gp_mask_image(scene, matte_layer)
        if mask_img is not None:
            sample_uv = screen_uv if screen_uv is not None else uv_socket
            mc, ma = _sample_image_with_offset(nodes, links, mask_img, sample_uv, 0.0, 0.0)
            if mtype in ("LUMA", "LUMA_INV"):
                bw = nodes.new("ShaderNodeRGBToBW")
                links.new(mc, bw.inputs["Color"])
                mask_sock = bw.outputs["Val"]
            else:
                mask_sock = ma
            if mtype in ("ALPHA_INV", "LUMA_INV"):
                _, mask_sock = _math_node(nodes, links, "SUBTRACT", 1.0, mask_sock, clamp=True)
            _, masked = _math_node(nodes, links, "MULTIPLY", alpha_out, mask_sock, clamp=True)
            return masked

    # Case 2: Matte source is TEXT or SHAPE (e.g., Video/Plasma matted inside Text!)
    # Project the current layer's full material directly onto the Text/Shape matte geometry
    # using camera/window UV mapping, and hide the rectangular source card so the result
    # has razor-sharp vector anti-aliased edges!
    return alpha_out


def _sync_vector_track_mattes(scene: bpy.types.Scene) -> None:
    """For layers matted by a TEXT or SHAPE layer (e.g., video inside text), route the source material cleanly."""
    ml = scene.motion_layers
    for layer in ml.layers:
        if layer.track_matte_type not in ("ALPHA", "LUMA"):
            continue
        matte = _resolve_matte_layer(scene, layer)
        if matte is None or matte.layer_type not in ("TEXT", "SHAPE"):
            continue
        if matte.object_ref is None or layer.object_ref is None:
            continue

        # Assign the matted layer's rich material (with Window/Generated UV projection) onto the crisp vector matte!
        src_mat = bpy.data.materials.get(f"ML_Mat_{layer.uid}")
        if src_mat is not None:
            _assign_material(matte.object_ref, src_mat)
            # Hide the underlying unmasked quad so only the vector-matted silhouette appears
            layer.object_ref.hide_viewport = True
            layer.object_ref.hide_render = True
            matte.object_ref.hide_viewport = not layer.visible
            matte.object_ref.hide_render = not layer.visible


# ---------------------------------------------------------------------------
# Main Material Rebuild & Per-Frame Fast Uniform Update
# ---------------------------------------------------------------------------

def rebuild_layer_material(scene: bpy.types.Scene, layer) -> None:
    """Build or rebuild the GPU shader node tree for a MotionLayer."""
    if layer.layer_type == "NULL":
        return

    if layer.layer_type == "GREASE_PENCIL":
        from . import gp_paint
        gp_paint.sync_gp_layer(scene, layer, update_mask=True)
        return

    if layer.layer_type == "ADJUSTMENT":
        fx_extras.sync_layer_extras(scene, layer)
        fx_extras.remember_signature(layer)
        sync_adjustment_compositor(scene)
        return

    if layer.layer_type == "REFLECTIVE_FLOOR":
        _rebuild_reflective_floor_material(scene, layer)
        return

    if layer.object_ref is None:
        return

    # SVG Vector Layer: rebuild per-shape materials preserving original SVG colors (or Color Override)
    if layer.layer_type == "SVG":
        from . import svg_importer
        use_ov = bool(getattr(layer, "svg_use_color_override", False))
        ov_col = tuple(layer.solid_color) if use_ov else None
        for cobj in svg_importer.get_svg_child_objects(layer):
            order = int(cobj.get("ml_svg_order", 0))
            raw_col = cobj.get("ml_svg_color", [1.0, 1.0, 1.0, 1.0])
            col_rgba = ov_col if use_ov else tuple(float(v) for v in raw_col)
            _build_single_layer_material(
                scene, layer, f"ML_SVGMat_{layer.uid}_{order:03d}", cobj,
                is_stroke=bool(cobj.get("ml_svg_is_stroke", False)),
                color_override_rgba=col_rgba,
            )
        fx_extras.sync_layer_extras(scene, layer)
        fx_extras.remember_signature(layer)
        _sync_vector_track_mattes(scene)
        sync_adjustment_compositor(scene)
        return

    # Primary Fill / Body Material
    _build_single_layer_material(scene, layer, f"ML_Mat_{layer.uid}", layer.object_ref, is_stroke=False)

    # Secondary Stroke Material for SHAPE layers
    if layer.layer_type == "SHAPE" and layer.stroke_object_ref is not None:
        _build_single_layer_material(scene, layer, f"ML_MatStroke_{layer.uid}", layer.stroke_object_ref, is_stroke=True)

    # Sync per-character objects on TEXT layers so they share the exact live shader!
    if layer.layer_type == "TEXT":
        from . import text_animators
        mat = bpy.data.materials.get(f"ML_Mat_{layer.uid}")
        if mat is not None:
            for cobj in text_animators.get_char_objects(layer):
                _assign_material(cobj, mat)

    fx_extras.sync_layer_extras(scene, layer)
    fx_extras.remember_signature(layer)
    _sync_vector_track_mattes(scene)
    sync_adjustment_compositor(scene)


def _build_single_layer_material(
    scene: bpy.types.Scene,
    layer,
    mat_name: str,
    target_obj: bpy.types.Object,
    is_stroke: bool = False,
    alpha_mul: float = 1.0,
    assign: bool = True,
    ghost_pass: bool = False,
    color_override_rgba=None,
) -> None:
    mat = _get_or_create_material(mat_name)
    tree = mat.node_tree
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    tex_coord = nodes.new("ShaderNodeTexCoord")
    # Use UV for meshes, Generated (0..1 bounds) for Fonts & Curves so gradients/effects span cleanly!
    use_uv = target_obj.type == "MESH"
    # If used as a vector track matte (text/shape silhouette), Window coordinates align perfectly to camera
    matte = _resolve_matte_layer(scene, layer)
    if matte is not None and matte.layer_type in ("TEXT", "SHAPE", "SVG") and layer.track_matte_type in ("ALPHA", "LUMA"):
        base_uv = tex_coord.outputs["Window"]
    else:
        base_uv = tex_coord.outputs["UV"] if use_uv else tex_coord.outputs["Generated"]
    screen_uv = tex_coord.outputs["Window"]

    time_node = nodes.new("ShaderNodeValue")
    time_node.name = "ML_Time"
    time_node.outputs[0].default_value = float(scene.frame_current)

    active_effects = [e for e in layer.effects if e.enabled] if layer.effects_enabled else []

    uv_out = _apply_uv_effects(nodes, links, base_uv, time_node.outputs[0], active_effects)
    col_out, alpha_out = _build_base_color_alpha(
        nodes, links, layer, uv_out, is_stroke=is_stroke, color_override_rgba=color_override_rgba,
    )
    col_out, alpha_out, emission_boost = _apply_shader_effects(
        scene, nodes, links, layer, uv_out, screen_uv, col_out, alpha_out, time_node.outputs[0], active_effects,
        is_stroke=is_stroke,
    )
    alpha_out = _apply_track_matte(scene, nodes, links, layer, uv_out, alpha_out, screen_uv=screen_uv)
    from . import masks_engine
    alpha_out = masks_engine.apply_layer_masks_shader(scene, nodes, links, layer, base_uv, alpha_out)
    _build_blend_mode_output(
        nodes, links, mat, layer, col_out, alpha_out, emission_boost,
        alpha_mul=alpha_mul, ghost_pass=ghost_pass,
    )

    if assign:
        _assign_material(target_obj, mat)


def update_layer_material_frame(scene: bpy.types.Scene, layer, frame: float, is_rendering: bool = False) -> None:
    """Fast per-frame update of animated shader uniforms (ML_Time, ML_Opacity), masks, and geometry FX."""
    if not is_rendering:
        if fx_extras.effects_changed(layer):
            rebuild_layer_material(scene, layer)
        elif layer.opacity < 99.5:
            m_chk = bpy.data.materials.get(f"ML_Mat_{layer.uid}")
            if m_chk is not None and getattr(m_chk, "surface_render_method", "") == "DITHERED":
                rebuild_layer_material(scene, layer)
        from . import masks_engine
        if getattr(layer, "masks", None):
            masks_engine.sync_layer_masks_live(scene, layer, frame=frame)
    mat_names = [f"ML_Mat_{layer.uid}", f"ML_MatStroke_{layer.uid}"]
    if layer.layer_type == "SVG":
        svg_prefix = f"ML_SVGMat_{layer.uid}_"
        mat_names.extend(m.name for m in bpy.data.materials if m.name.startswith(svg_prefix))
    for suffix in mat_names:
        mat = bpy.data.materials.get(suffix)
        if mat is None or mat.node_tree is None:
            continue
        nodes = mat.node_tree.nodes
        t_node = nodes.get("ML_Time")
        if t_node is not None:
            t_node.outputs[0].default_value = float(frame)
        op_node = nodes.get("ML_Opacity")
        if op_node is not None:
            op_node.outputs[0].default_value = max(0.0, min(1.0, float(layer.opacity) / 100.0))
    if not is_rendering:
        fx_extras.update_frame(scene, layer, frame)


# ---------------------------------------------------------------------------
# Adjustment Layers & Global Glow Live Compositor Sync (4.2 & 5.x!)
# ---------------------------------------------------------------------------

_LAST_COMP_SIG: dict[str, tuple] = {}


_GRAIN_WIDTH_BUCKETS = (64, 96, 128, 192, 256, 384, 480, 640)


def _quantize_grain_width(scale_val: float) -> int:
    # Map eff.scale=1.0 -> 640px (crisp fine grain), 1.8 -> ~384-480px (35mm cinema), 5.0 -> 128px (chunky 16mm)
    target = 720.0 / max(0.5, min(12.0, float(scale_val)))
    return min(_GRAIN_WIDTH_BUCKETS, key=lambda b: abs(b - target))


def _new_procedural_image(images, img_name: str, w: int, h: int, alpha: bool = False, float_buffer: bool = False):
    """Create a Blender image datablock with optional float_buffer (graceful fallback for mock/test harnesses)."""
    if float_buffer:
        try:
            return images.new(img_name, width=w, height=h, alpha=alpha, float_buffer=True)
        except TypeError:
            pass
    return images.new(img_name, width=w, height=h, alpha=alpha)


def _prepare_procedural_colorspace(img, non_color: bool = True) -> None:
    """Set Non-Color colorspace BEFORE writing img.pixels (setting it after wipes unpacked in-memory buffers!)."""
    if not non_color:
        return
    cs = getattr(img, "colorspace_settings", None)
    if cs is None:
        return
    if getattr(cs, "name", "") in ("Non-Color", "Raw", "Linear Rec.709", "Linear"):
        return
    for cs_name in ("Non-Color", "Raw", "Linear Rec.709", "Linear"):
        try:
            cs.name = cs_name
            break
        except Exception:
            continue


def _commit_procedural_image(img) -> None:
    """Flush & pack a freshly populated procedural image so GPU Viewport Compositor & saves never lose pixels."""
    try:
        img.update()
    except Exception:
        pass
    try:
        if hasattr(img, "pack"):
            img.pack()
    except Exception:
        pass


def _fill_grain_pixels(img, w: int, h: int) -> None:
    """Fill an image datablock with neutral-0.5 monochrome cinema film grain (numpy-accelerated, ~1ms)."""
    _prepare_procedural_colorspace(img, non_color=True)
    n_pix = w * h
    try:
        import numpy as np
        rng = np.random.default_rng(0x517CC1B7 ^ (w << 12) ^ h)
        u1 = rng.random(n_pix, dtype=np.float32)
        u2 = rng.random(n_pix, dtype=np.float32)
        # Triangular bell-shaped silver-halide grain strictly zero-centered around 0.500!
        v = np.clip(0.5 + (u1 + u2 - 1.0) * 0.49, 0.01, 0.99)
        buf = np.empty((n_pix, 4), dtype=np.float32)
        buf[:, 0] = v
        buf[:, 1] = v
        buf[:, 2] = v
        buf[:, 3] = 1.0
        img.pixels.foreach_set(buf.ravel())
    except Exception:
        import array
        pixels = array.array("f", [1.0]) * (n_pix * 4)
        seed = (0x517CC1B7 ^ (w << 12) ^ h) & 0xFFFFFFFF
        for i in range(0, n_pix * 4, 4):
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            n1 = (seed >> 16) * (1.0 / 65535.0)
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            n2 = (seed >> 16) * (1.0 / 65535.0)
            v = min(0.99, max(0.01, 0.5 + (n1 + n2 - 1.0) * 0.49))
            pixels[i] = v
            pixels[i + 1] = v
            pixels[i + 2] = v
        img.pixels.foreach_set(pixels)
    _commit_procedural_image(img)


def _get_or_create_comp_grain_image(scale_val: float = 1.8):
    """Create or reuse a cached Non-Color neutral-0.5 cinema film grain image sized to eff.scale."""
    w = _quantize_grain_width(scale_val)
    h = max(36, int(round(w * 9.0 / 16.0)))
    img_name = f"ML_CompFX_Grain_{w}"
    images = getattr(bpy.data, "images", None)
    if images is None or not hasattr(images, "new"):
        return None
    img = images.get(img_name)
    if img is not None:
        cs_name = getattr(getattr(img, "colorspace_settings", None), "name", "Non-Color")
        if not getattr(img, "has_data", True) or cs_name not in ("Non-Color", "Raw", "Linear Rec.709", "Linear"):
            try:
                _fill_grain_pixels(img, w, h)
            except Exception:
                pass
        return img
    try:
        img = _new_procedural_image(images, img_name, w, h, alpha=False, float_buffer=True)
        _fill_grain_pixels(img, w, h)
        return img
    except Exception:
        return None


def _fill_scanline_pixels(img, w: int, h: int, period: int) -> None:
    _prepare_procedural_colorspace(img, non_color=True)
    half_p = max(1, period // 2)
    try:
        import numpy as np
        ys = np.arange(h, dtype=np.int32)
        row_val = np.where((ys % period) < half_p, 0.05, 1.0).astype(np.float32)
        buf = np.ones((h, w, 4), dtype=np.float32)
        buf[:, :, 0] = row_val[:, None]
        buf[:, :, 1] = row_val[:, None]
        buf[:, :, 2] = row_val[:, None]
        img.pixels.foreach_set(buf.ravel())
    except Exception:
        import array
        pixels = array.array("f", [1.0]) * (w * h * 4)
        for y in range(h):
            v = 0.05 if (y % period) < half_p else 1.0
            row_off = y * w * 4
            for x in range(w):
                idx = row_off + x * 4
                pixels[idx] = v
                pixels[idx + 1] = v
                pixels[idx + 2] = v
        img.pixels.foreach_set(pixels)
    _commit_procedural_image(img)


def _get_or_create_comp_scanline_image(scale_val: float = 4.0):
    """Create or reuse a cached crisp 1080px-tall Non-Color CRT scanlines image matching eff.scale."""
    period = max(2, min(48, int(round(max(1.0, float(scale_val)) * 2.0))))
    img_name = f"ML_CompFX_Scan_{period}"
    images = getattr(bpy.data, "images", None)
    if images is None or not hasattr(images, "new"):
        return None
    w, h = 4, 1080
    img = images.get(img_name)
    if img is not None:
        cs_name = getattr(getattr(img, "colorspace_settings", None), "name", "Non-Color")
        if not getattr(img, "has_data", True) or cs_name not in ("Non-Color", "Raw", "Linear Rec.709", "Linear"):
            try:
                _fill_scanline_pixels(img, w, h, period)
            except Exception:
                pass
        return img
    try:
        img = _new_procedural_image(images, img_name, w, h, alpha=False, float_buffer=True)
        _fill_scanline_pixels(img, w, h, period)
        return img
    except Exception:
        return None


def _get_or_create_comp_procedural_image(img_name: str, w: int, h: int, fill_fn, non_color: bool = False):
    """Create or update a cached procedural compositor image safely across Blender 4.2-5.3+."""
    images = getattr(bpy.data, "images", None)
    if images is None or not hasattr(images, "new"):
        return None
    img = images.get(img_name)
    if img is None or (getattr(img, "size", (0, 0))[0] != w or getattr(img, "size", (0, 0))[1] != h):
        if img is not None:
            try:
                images.remove(img)
            except Exception:
                pass
        try:
            img = _new_procedural_image(images, img_name, w, h, alpha=True, float_buffer=non_color)
        except Exception:
            return None
    try:
        _prepare_procedural_colorspace(img, non_color=non_color)
        fill_fn(img, w, h)
        _commit_procedural_image(img)
        return img
    except Exception:
        return None


def _build_comp_generator_image(etype: str, eff, fx_i: int):
    """Generate procedural RGB textures for Adjustment Layer Generate effects (Gradient, 4-Color, Checker, Plasma)."""
    import array
    if etype == "GRADIENT_RAMP":
        w, h = 128, 72
        ca, cb = tuple(eff.color_a[:3]), tuple(eff.color_b[:3])
        sx, sy = float(eff.offset_x), float(eff.offset_y)
        ex, ey = float(getattr(eff, "end_x", 0.5)), float(getattr(eff, "end_y", 0.0))
        dx, dy = ex - sx, ey - sy
        len_sq = max(1e-5, dx * dx + dy * dy)
        r_end = max(1e-4, math.hypot(dx, dy))
        is_radial = (eff.mode == "RADIAL")

        def _fill(img, ww, hh):
            px = array.array("f", [1.0]) * (ww * hh * 4)
            inv_w = 1.0 / max(1, ww - 1)
            inv_h = 1.0 / max(1, hh - 1)
            for y in range(hh):
                v = y * inv_h
                row = y * ww * 4
                for x in range(ww):
                    u = x * inv_w
                    if is_radial:
                        t = min(1.0, max(0.0, math.hypot(u - sx, v - sy) / r_end))
                    else:
                        t = min(1.0, max(0.0, ((u - sx) * dx + (v - sy) * dy) / len_sq))
                    i = row + x * 4
                    px[i] = ca[0] + (cb[0] - ca[0]) * t
                    px[i + 1] = ca[1] + (cb[1] - ca[1]) * t
                    px[i + 2] = ca[2] + (cb[2] - ca[2]) * t
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Grad_{fx_i}", w, h, _fill, non_color=False)

    if etype == "FOUR_COLOR_GRADIENT":
        w, h = 96, 54
        ca, cb, cc, cd = tuple(eff.color_a[:3]), tuple(eff.color_b[:3]), tuple(eff.color_c[:3]), tuple(eff.color_d[:3])

        def _fill(img, ww, hh):
            px = array.array("f", [1.0]) * (ww * hh * 4)
            inv_w = 1.0 / max(1, ww - 1)
            inv_h = 1.0 / max(1, hh - 1)
            for y in range(hh):
                v = y * inv_h
                row = y * ww * 4
                for x in range(ww):
                    u = x * inv_w
                    i = row + x * 4
                    for c in range(3):
                        bot = ca[c] + (cb[c] - ca[c]) * u
                        top = cc[c] + (cd[c] - cc[c]) * u
                        px[i + c] = bot + (top - bot) * v
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_4Grad_{fx_i}", w, h, _fill, non_color=False)

    if etype == "CHECKER_GRID":
        w, h = 256, 144
        ca = tuple(eff.color_a[:3])
        cells_x = max(1.0, float(eff.scale))
        cells_y = max(1.0, float(getattr(eff, "scale_y", cells_x * (h / float(w)))))
        half_w = max(0.005, min(0.501, float(eff.radius) * 0.5))

        def _fill(img, ww, hh):
            px = array.array("f", [0.0]) * (ww * hh * 4)
            inv_w = 1.0 / float(ww)
            inv_h = 1.0 / float(hh)
            for y in range(hh):
                fy = (y * inv_h * cells_y) % 1.0
                dy = min(fy, 1.0 - fy)
                row = y * ww * 4
                for x in range(ww):
                    fx = (x * inv_w * cells_x) % 1.0
                    dx = min(fx, 1.0 - fx)
                    on_line = (min(dx, dy) <= half_w)
                    if eff.invert:
                        on_line = not on_line
                    if on_line:
                        i = row + x * 4
                        px[i] = ca[0]
                        px[i + 1] = ca[1]
                        px[i + 2] = ca[2]
                        px[i + 3] = 1.0
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Check_{fx_i}", w, h, _fill, non_color=False)

    if etype == "NOISE_PLASMA":
        w, h = 160, 90
        ca, cb, cc = tuple(eff.color_a[:3]), tuple(eff.color_b[:3]), tuple(eff.color_c[:3])
        freq = max(1.0, round(float(eff.scale)))
        swirl = max(0.0, float(eff.amount)) * 1.4

        def _fill(img, ww, hh):
            px = array.array("f", [1.0]) * (ww * hh * 4)
            tau_f = math.tau * freq
            for y in range(hh):
                v = y / float(hh)
                row = y * ww * 4
                for x in range(ww):
                    u = x / float(ww)
                    w1 = math.sin(u * tau_f + swirl * math.cos(v * tau_f))
                    w2 = math.cos(v * tau_f + swirl * math.sin((u + v) * tau_f))
                    w3 = math.sin((u - v) * tau_f * 1.5)
                    t = min(1.0, max(0.0, 0.5 + (w1 + w2 + 0.5 * w3) * 0.22))
                    i = row + x * 4
                    if t < 0.5:
                        k = t * 2.0
                        for c in range(3):
                            px[i + c] = ca[c] + (cb[c] - ca[c]) * k
                    else:
                        k = (t - 0.5) * 2.0
                        for c in range(3):
                            px[i + c] = cb[c] + (cc[c] - cb[c]) * k
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Plasma_{fx_i}", w, h, _fill, non_color=False)

    return None


def _build_comp_displace_image(etype: str, eff, fx_i: int):
    """Generate seamless Non-Color 0.5-neutral XY displacement maps for Wave Warp, Turbulent Displace, & Glitch."""
    import array
    if etype == "WAVE_WARP":
        w, h = 8, 256
        cycles = max(1.0, round(float(eff.scale)))

        def _fill(img, ww, hh):
            px = array.array("f", [0.5]) * (ww * hh * 4)
            for y in range(hh):
                v = y / float(hh)
                dx = 0.5 + 0.48 * math.sin(v * math.tau * cycles)
                row = y * ww * 4
                for x in range(ww):
                    i = row + x * 4
                    px[i] = dx
                    px[i + 1] = 0.5
                    px[i + 2] = 0.5
                    px[i + 3] = 1.0
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Wave_{fx_i}", w, h, _fill, non_color=True)

    if etype == "TURBULENT_DISPLACE":
        w, h = 128, 72
        freq = max(1.0, round(float(eff.scale)))

        def _fill(img, ww, hh):
            px = array.array("f", [0.5]) * (ww * hh * 4)
            tf = math.tau * freq
            for y in range(hh):
                v = y / float(hh)
                row = y * ww * 4
                for x in range(ww):
                    u = x / float(ww)
                    dx = 0.5 + 0.24 * math.sin(u * tf + math.cos(v * tf)) + 0.16 * math.cos((u - v) * tf * 2.0)
                    dy = 0.5 + 0.24 * math.cos(v * tf + math.sin(u * tf)) + 0.16 * math.sin((u + v) * tf * 2.0)
                    i = row + x * 4
                    px[i] = min(0.99, max(0.01, dx))
                    px[i + 1] = min(0.99, max(0.01, dy))
                    px[i + 2] = 0.5
                    px[i + 3] = 1.0
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Turb_{fx_i}", w, h, _fill, non_color=True)

    if etype == "GLITCH_DISPLACE":
        w, h = 8, 256
        bands = max(4, min(64, int(round(float(eff.scale)))))

        def _fill(img, ww, hh):
            px = array.array("f", [0.5]) * (ww * hh * 4)
            band_h = max(1.0, hh / float(bands))
            for y in range(hh):
                b = int(y / band_h)
                hv = ((b * 1103515245 + 12345 + fx_i * 7919) & 0xFFFF) / 65535.0
                shift = (hv - 0.5) if abs(hv - 0.5) > 0.20 else 0.0
                dx = min(0.99, max(0.01, 0.5 + shift * 0.96))
                row = y * ww * 4
                for x in range(ww):
                    i = row + x * 4
                    px[i] = dx
                    px[i + 1] = 0.5
                    px[i + 2] = 0.5
                    px[i + 3] = 1.0
            img.pixels.foreach_set(px)

        return _get_or_create_comp_procedural_image(f"ML_CompFX_Glitch_{fx_i}", w, h, _fill, non_color=True)

    return None


REALTIME_COMP_EFFECTS = frozenset({
    "COMP_GLARE",
    "COMP_FOG_GLOW",
    "COMP_GHOSTS",
    "COMP_LENS_DISTORT",
    "COMP_SUN_BEAMS",
    "COMP_KUWAHARA",
    "COMP_BOKEH_BLUR",
    "COMP_BILATERAL_BLUR",
    "COMP_DEFOCUS",
    "COMP_DILATE_ERODE",
    "COMP_DESPECKLE",
    "COMP_ANTI_ALIAS",
    "COMP_EDGE_DETECT",
    "COMP_EMBOSS",
    "COMP_DENOISE",
    "COMP_COLOR_BALANCE",
    "COMP_TONEMAP",
    "COMP_COLOR_CORRECTION",
    "COMP_BW_MONOCHROME",
    "COMP_CHROMA_KEY",
    "COMP_LUMA_KEY",
    "COMP_COLOR_SPILL",
    "COMP_FLIP",
    "COMP_TRANSFORM",
})


def _compute_compositor_sig(scene: bpy.types.Scene, frame: int | None = None):
    from . import layer_manager, masks_engine
    ml = scene.motion_layers
    cur_f = scene.frame_current if frame is None else int(frame)
    any_solo = any(l.solo for l in ml.layers)
    n_layers = len(ml.layers)
    comp_dist = max(0.5, float(getattr(ml, "comp_plane_distance", 5.0)))
    z_step = float(layer_manager.LAYER_Z_STEP)

    # Pre-check which renderable layers are visible at cur_f so we know if any sit ABOVE an Adjustment Layer
    visible_renderable_indices = set()
    for i, lyr in enumerate(ml.layers):
        if not lyr.visible or lyr.layer_type in ("ADJUSTMENT", "NULL"):
            continue
        if (lyr.in_frame <= cur_f <= lyr.out_frame) and (not any_solo or lyr.solo):
            visible_renderable_indices.add(i)

    adj_groups = []
    needs_glow_bloom = False
    sig_items = []

    # True After Effects stacking: lower layers apply FIRST, higher layers apply ON TOP!
    for rev_i, layer in enumerate(reversed(ml.layers)):
        stack_idx = n_layers - 1 - rev_i
        if not layer.visible or not layer.effects_enabled:
            continue
        in_range = (layer.in_frame <= cur_f <= layer.out_frame)
        is_shown = in_range and (not any_solo or layer.solo)
        if not is_shown:
            continue
        layer_op = max(0.0, min(1.0, float(layer.opacity) / 100.0))
        if layer.layer_type == "ADJUSTMENT":
            if layer_op <= 0.001:
                continue
            has_mask = masks_engine.has_active_masks(layer)
            has_above = any(vi < stack_idx for vi in visible_renderable_indices)
            d_cut = round(comp_dist - (n_layers - stack_idx) * z_step, 5)
            layer_effs = []
            for eff in layer.effects:
                if eff.enabled:
                    layer_effs.append(eff)
                    ca = tuple(round(float(c), 3) for c in eff.color_a[:3])
                    cb = tuple(round(float(c), 3) for c in eff.color_b[:3])
                    cc = tuple(round(float(c), 3) for c in eff.color_c[:3])
                    cd = tuple(round(float(c), 3) for c in eff.color_d[:3])
                    sig_items.append((
                        layer.uid, stack_idx, has_above, d_cut, round(layer_op, 3), has_mask, eff.effect_type,
                        round(float(eff.intensity), 4), round(float(eff.threshold), 4),
                        round(float(eff.radius), 4), round(float(eff.amount), 4),
                        round(float(eff.scale), 3), round(float(eff.speed), 3),
                        round(float(eff.offset_x), 4), round(float(eff.offset_y), 4),
                        round(float(eff.angle), 3), round(float(eff.softness), 4),
                        round(float(eff.mix), 4), str(eff.mode), ca, cb, cc, cd,
                    ))
            if layer_effs:
                adj_groups.append((layer, layer_op, has_mask, has_above, d_cut, layer_effs))
        else:
            comp_effs = []
            for eff in layer.effects:
                if not eff.enabled or float(eff.mix) <= 0.001:
                    continue
                if eff.effect_type in ("GLOW", "NEON_GLOW") and float(eff.intensity) > 0.001:
                    needs_glow_bloom = True
                elif eff.effect_type in REALTIME_COMP_EFFECTS:
                    comp_effs.append(eff)
                    ca = tuple(round(float(c), 3) for c in eff.color_a)
                    cb = tuple(round(float(c), 3) for c in eff.color_b)
                    cc = tuple(round(float(c), 3) for c in eff.color_c)
                    cd = tuple(round(float(c), 3) for c in eff.color_d)
                    sig_items.append((
                        layer.uid, stack_idx, False, 0.0, round(layer_op, 3), False, eff.effect_type,
                        round(float(eff.intensity), 4), round(float(eff.radius), 4),
                        round(float(eff.amount), 4), round(float(eff.threshold), 4),
                        round(float(eff.scale), 3), round(float(eff.speed), 3),
                        round(float(eff.offset_x), 4), round(float(eff.offset_y), 4),
                        round(float(eff.angle), 3), round(float(eff.softness), 4),
                        round(float(eff.mix), 4), str(eff.mode), ca, cb, cc, cd,
                    ))
            if comp_effs:
                adj_groups.append((layer, layer_op, False, False, 0.0, comp_effs))
    return adj_groups, needs_glow_bloom, (needs_glow_bloom, tuple(sig_items))


def _configure_comp_translate_wrap(tr, axes: str = "BOTH") -> bool:
    """Configure wrap/repeat mode on CompositorNodeTranslate across Blender 4.2-5.3+."""
    wrapped = False
    if axes == "BOTH":
        wx = compat.comp_set_input(tr, ("Extension X", "Wrap X"), ("Repeat", "REPEAT"))
        wy = compat.comp_set_input(tr, ("Extension Y", "Wrap Y"), ("Repeat", "REPEAT"))
        if wx or wy:
            wrapped = True
        if not wrapped:
            wrapped = compat.comp_set_input(
                tr, ("Extension Mode", "Wrap Axis", "Wrap"),
                ("Repeat", "Both", "BOTH", "REPEAT"),
                attr_fallback="wrap_axis",
            )
    else:  # YAXIS
        wy = compat.comp_set_input(tr, ("Extension Y", "Wrap Y"), ("Repeat", "REPEAT"))
        if wy:
            wrapped = True
        if not wrapped:
            wrapped = compat.comp_set_input(
                tr, ("Wrap Axis", "Wrap", "Extension Mode"),
                ("Y Axis", "YAXIS", "Repeat", "REPEAT"),
                attr_fallback="wrap_axis",
            )
    return wrapped


def _update_compositor_frame_shifts(scene: bpy.types.Scene, frame: int) -> None:
    """Fast per-frame shift of procedural Compositor Grain, Scanlines, Plasma, & Displace maps without rebuilding nodes."""
    tree = getattr(scene, "compositing_node_group", None) if hasattr(scene, "compositing_node_group") else (
        getattr(scene, "node_tree", None) if getattr(scene, "use_nodes", False) else None
    )
    if tree is None:
        return
    f = float(frame)
    for node in tree.nodes:
        nm = getattr(node, "name", "")
        if not nm.startswith("ML_CompShift_"):
            continue
        if hasattr(node, "get") and not int(node.get("ml_can_wrap", 1)):
            continue
        spd = float(node.get("ml_speed", 1.0)) if hasattr(node, "get") else 1.0
        if nm.startswith("ML_CompShift_Grain_"):
            compat.comp_set_input(node, ("X",), ((f * 73.0 * max(0.0, spd)) % 256.0) - 128.0)
            compat.comp_set_input(node, ("Y",), ((f * 139.0 * max(0.0, spd)) % 256.0) - 128.0)
        elif nm.startswith("ML_CompShift_Scan_"):
            compat.comp_set_input(node, ("Y",), (f * 2.5 * spd) % 512.0)
        elif nm.startswith("ML_CompShift_Wave_"):
            compat.comp_set_input(node, ("Y",), (f * 8.0 * spd) % 512.0)
        elif nm.startswith("ML_CompShift_Turb_"):
            compat.comp_set_input(node, ("X",), (f * 5.0 * spd) % 512.0)
            compat.comp_set_input(node, ("Y",), (f * 3.5 * spd) % 512.0)
        elif nm.startswith("ML_CompShift_Glitch_"):
            step = max(1.0, round(6.0 / max(0.1, spd)))
            k = math.floor(f / step)
            compat.comp_set_input(node, ("Y",), ((k * 97.0) % 512.0) - 256.0)
        elif nm.startswith("ML_CompShift_Plasma_"):
            compat.comp_set_input(node, ("X",), (f * 4.0 * spd) % 512.0)
            compat.comp_set_input(node, ("Y",), (f * 2.5 * spd) % 512.0)


def sync_adjustment_compositor_for_frame(scene: bpy.types.Scene, frame: int, is_rendering: bool = False) -> None:
    """Fast per-frame check that rebuilds compositor only on structural/param change and animates grain/scanlines/masks."""
    if scene is None or not hasattr(scene, "motion_layers"):
        return
    if is_rendering:
        # On Blender's background render thread, NEVER clear/rebuild compositor nodes or pack images;
        # only update pure scalar translate uniforms on the already-built compositor graph.
        _update_compositor_frame_shifts(scene, frame)
        return
    adj_groups, _glow, sig = _compute_compositor_sig(scene, frame=frame)
    if _LAST_COMP_SIG.get(scene.name) != sig:
        sync_adjustment_compositor(scene, frame=frame)
    else:
        _update_compositor_frame_shifts(scene, frame)
        from . import masks_engine
        for adj_layer, _op, has_mask, _has_above, _d_cut, _effs in adj_groups:
            if has_mask:
                masks_engine.evaluate_layer_mask_paths(adj_layer, frame)
                masks_engine.render_layer_mask_image(scene, adj_layer, frame=frame, for_compositor=True)


def _link_compositor_output(nodes, links, cur_sock, x_pos: int) -> None:
    """Create and link the final Compositor output node (NodeGroupOutput on 5.0+, CompositorNodeComposite on 4.x)."""
    candidates = ("NodeGroupOutput", "CompositorNodeComposite") if compat.is_blender_5_or_newer() else ("CompositorNodeComposite", "NodeGroupOutput")
    comp = None
    for node_id in candidates:
        try:
            comp = nodes.new(node_id)
            break
        except Exception:
            continue
    if comp is not None:
        comp.location = (x_pos, 0)
        out_in = compat.comp_get_socket(comp.inputs, "Image", fallback_index=0)
        if out_in is not None and cur_sock is not None:
            try:
                links.new(cur_sock, out_in)
            except Exception:
                pass


def _set_comp_blur_size(blur, size_px: int) -> None:
    """Configure CompositorNodeBlur across Blender 4.2-5.3+ (Size socket on 4.5/5.0+, size_x/y on 4.2-4.4)."""
    compat.comp_set_input(blur, ("Type",), ("Gaussian", "Fast Gaussian", "GAUSS"), attr_fallback="filter_type")
    if not compat.comp_set_input(blur, ("Size",), (float(size_px), float(size_px))):
        if hasattr(blur, "size_x"):
            blur.size_x = int(size_px)
        if hasattr(blur, "size_y"):
            blur.size_y = int(size_px)


def sync_adjustment_compositor(scene: bpy.types.Scene, frame: int | None = None) -> None:
    """Sync active Adjustment Layer effects & global Glow/Bloom into Blender's live Compositor in exact stack order.

    100% cross-version safe across Blender 4.2 LTS - 5.3+ (never uses removed 4.x-only nodes on 5.0+,
    isolates every effect in its own error boundary, supports animated Adjustment masks, and guarantees output linkage).
    """
    from . import masks_engine
    cur_f = scene.frame_current if frame is None else int(frame)
    adj_groups, needs_glow_bloom, sig = _compute_compositor_sig(scene, frame=cur_f)
    _LAST_COMP_SIG[scene.name] = sig

    if not adj_groups and not needs_glow_bloom:
        # Clear any stale MotionLayers compositor pass so toggling Adjustment/Glow OFF takes effect immediately!
        tree = getattr(scene, "compositing_node_group", None) if hasattr(scene, "compositing_node_group") else (
            getattr(scene, "node_tree", None) if getattr(scene, "use_nodes", False) else None
        )
        if tree is not None and any(getattr(n, "bl_idname", "") == "CompositorNodeRLayers" for n in tree.nodes):
            nodes = tree.nodes
            links = tree.links
            nodes.clear()
            rl = nodes.new("CompositorNodeRLayers")
            rl_out = compat.comp_get_socket(rl.outputs, "Image", fallback_index=0)
            _link_compositor_output(nodes, links, rl_out, 240)
            if hasattr(tree, "update_tag"):
                try:
                    tree.update_tag()
                except Exception:
                    pass
        return

    tree = compat.get_or_create_compositor_tree(scene)
    if tree is None:
        return

    # Ensure live Viewport Compositor is enabled on all 3D Viewports so Adjustment FX show immediately!
    try:
        wm = getattr(bpy.context, "window_manager", None)
        if wm is not None:
            for win in getattr(wm, "windows", ()):
                scr = getattr(win, "screen", None)
                if scr is None:
                    continue
                for area in getattr(scr, "areas", ()):
                    if area.type == "VIEW_3D":
                        for sp in getattr(area, "spaces", ()):
                            if sp.type == "VIEW_3D" and hasattr(sp.shading, "use_compositor"):
                                if sp.shading.use_compositor != "ALWAYS":
                                    sp.shading.use_compositor = "ALWAYS"
    except Exception:
        pass

    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    rl = nodes.new("CompositorNodeRLayers")
    rl.location = (-400, 0)
    cur_sock = compat.comp_get_socket(rl.outputs, "Image", fallback_index=0)
    x_pos = -120

    # Global real-time Bloom / Fog Glow pass for GLOW & NEON_GLOW layers
    if needs_glow_bloom:
        try:
            glare = nodes.new("CompositorNodeGlare")
            glare.location = (x_pos, 0)
            compat.comp_set_input(glare, ("Type",), ("Bloom", "Fog Glow", "BLOOM", "FOG_GLOW"), attr_fallback="glare_type")
            compat.comp_set_input(glare, ("Quality",), ("Medium", "MEDIUM"), attr_fallback="quality")
            compat.comp_set_input(glare, ("Threshold",), 1.0, attr_fallback="threshold")
            if "Size" in glare.inputs:
                compat.comp_set_input(glare, ("Size",), 0.70)
            elif hasattr(glare, "size"):
                glare.size = 8
            links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)
            x_pos += 240
        except Exception as exc:
            print(f"[MotionLayers] Global bloom skipped: {exc}")

    # Enable Z-depth pass on view layers whenever any Adjustment Layer has layers above it
    needs_depth_gate = any(has_above for _l, _op, _hm, has_above, _dc, _effs in adj_groups)
    if needs_depth_gate:
        try:
            for vl in getattr(scene, "view_layers", ()):
                if hasattr(vl, "use_pass_z") and not vl.use_pass_z:
                    vl.use_pass_z = True
        except Exception:
            pass
    rl_depth_sock = rl.outputs.get("Depth") if hasattr(rl.outputs, "get") else None
    if rl_depth_sock is None:
        for _o in getattr(rl, "outputs", ()):
            if getattr(_o, "name", "") in ("Depth", "Z"):
                rl_depth_sock = _o
                break

    # Adjustment Layer Effects Stack — strictly top-to-bottom per Adjustment Layer, bottom-to-top across layers!
    res_x = max(1, int(getattr(scene.render, "resolution_x", 1920)))
    res_y = max(1, int(getattr(scene.render, "resolution_y", 1080)))
    fx_i = 0
    for adj_layer, layer_op, has_mask, has_above, d_cut, layer_effs in adj_groups:
        pre_adj_sock = cur_sock
        for eff in layer_effs:
            cur_sock, x_pos = _apply_compositor_effect_node(
                nodes, links, cur_sock, x_pos, fx_i, layer_op, eff, cur_f, res_x=res_x, res_y=res_y,
            )
            fx_i += 1

        # If this Adjustment Layer has active animated Masks, restrict its effects cleanly via live SDF mask matte!
        if has_mask and cur_sock is not pre_adj_sock:
            try:
                masks_engine.evaluate_layer_mask_paths(adj_layer, cur_f)
                m_img = masks_engine.render_layer_mask_image(scene, adj_layer, frame=cur_f, for_compositor=True)
                if m_img is not None:
                    m_node = nodes.new("CompositorNodeImage")
                    m_node.name = f"ML_AdjMaskNode_{adj_layer.uid}"
                    m_node.location = (x_pos, -260)
                    m_node.image = m_img
                    m_sock = compat.comp_get_socket(m_node.outputs, "Image", fallback_index=0)
                    try:
                        sc_m = nodes.new("CompositorNodeScale")
                        sc_m.location = (x_pos + 160, -260)
                        compat.comp_set_input(sc_m, ("Type",), ("Render Size", "RENDER_SIZE"), attr_fallback="space")
                        compat.comp_set_input(sc_m, ("Frame Type",), ("Stretch", "STRETCH"), attr_fallback="frame_method")
                        links.new(m_sock, compat.comp_get_socket(sc_m.inputs, "Image", fallback_index=0))
                        m_sock = compat.comp_get_socket(sc_m.outputs, "Image", fallback_index=0)
                    except Exception:
                        pass
                    mx_m, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", m_sock, pre_adj_sock, cur_sock)
                    mx_m.name = f"ML_AdjMaskMix_{adj_layer.uid}"
                    mx_m.location = (x_pos + 320, 0)
                    x_pos += 460
            except Exception as exc:
                print(f"[MotionLayers] Adjustment mask skipped: {exc}")

        # True After Effects stack isolation: if layers exist ABOVE this Adjustment Layer, gate its output
        # by camera-space Depth > d_cut so layers above (Depth < d_cut) remain 100% unaffected!
        if has_above and rl_depth_sock is not None and cur_sock is not pre_adj_sock:
            try:
                _math_id = "ShaderNodeMath" if compat.is_blender_5_or_newer() else "CompositorNodeMath"
                try:
                    dg = nodes.new(_math_id)
                except Exception:
                    dg = nodes.new("CompositorNodeMath" if _math_id == "ShaderNodeMath" else "ShaderNodeMath")
                dg.name = f"ML_AdjDepthGate_{adj_layer.uid}"
                dg.location = (x_pos, -420)
                dg.operation = "GREATER_THAN"
                links.new(rl_depth_sock, dg.inputs[0])
                dg.inputs[1].default_value = float(d_cut)
                d_mask = compat.comp_get_socket(dg.outputs, "Value", fallback_index=0)
                mx_d, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", d_mask, pre_adj_sock, cur_sock)
                mx_d.name = f"ML_AdjDepthMix_{adj_layer.uid}"
                mx_d.location = (x_pos + 200, 0)
                x_pos += 360
            except Exception as exc:
                print(f"[MotionLayers] Adjustment depth gate skipped: {exc}")

    _link_compositor_output(nodes, links, cur_sock, x_pos)
    if hasattr(tree, "update_tag"):
        try:
            tree.update_tag()
        except Exception:
            pass


def _scale_comp_image_to_render(nodes, links, img_sock, x_pos: int, y_pos: int):
    try:
        sc_n = nodes.new("CompositorNodeScale")
        sc_n.location = (x_pos, y_pos)
        compat.comp_set_input(sc_n, ("Type",), ("Render Size", "RENDER_SIZE"), attr_fallback="space")
        compat.comp_set_input(sc_n, ("Frame Type",), ("Stretch", "Crop", "STRETCH", "CROP"), attr_fallback="frame_method")
        links.new(img_sock, compat.comp_get_socket(sc_n.inputs, "Image", fallback_index=0))
        return compat.comp_get_socket(sc_n.outputs, "Image", fallback_index=0)
    except Exception:
        return img_sock


def _apply_comp_rgb_split_channels(nodes, links, src_sock, x_pos: int, fx_i: int, dx_px: float, dy_px: float, mix_fac: float, tag: str = "RGB_SPLIT"):
    """True directional RGB channel split in Compositor (works across entire frame with X & Y offset!)."""
    sep = compat.comp_new_node(nodes, "CompositorNodeSeparateColor", "ShaderNodeSeparateColor")
    sep.name = f"ML_FX_{fx_i}_{tag}"
    sep.location = (x_pos, 0)
    links.new(src_sock, compat.comp_get_socket(sep.inputs, "Image", "Color", fallback_index=0))

    r_sock = compat.comp_get_socket(sep.outputs, "Red", fallback_index=0)
    g_sock = compat.comp_get_socket(sep.outputs, "Green", fallback_index=1)
    b_sock = compat.comp_get_socket(sep.outputs, "Blue", fallback_index=2)
    a_sock = compat.comp_get_socket(sep.outputs, "Alpha", fallback_index=3)

    tr_r = nodes.new("CompositorNodeTranslate")
    tr_r.location = (x_pos + 170, 120)
    compat.comp_set_input(tr_r, ("X",), dx_px)
    compat.comp_set_input(tr_r, ("Y",), dy_px)
    links.new(r_sock, compat.comp_get_socket(tr_r.inputs, "Image", fallback_index=0))

    tr_b = nodes.new("CompositorNodeTranslate")
    tr_b.location = (x_pos + 170, -120)
    compat.comp_set_input(tr_b, ("X",), -dx_px)
    compat.comp_set_input(tr_b, ("Y",), -dy_px)
    links.new(b_sock, compat.comp_get_socket(tr_b.inputs, "Image", fallback_index=0))

    comb = compat.comp_new_node(nodes, "CompositorNodeCombineColor", "ShaderNodeCombineColor")
    comb.location = (x_pos + 340, 0)
    links.new(compat.comp_get_socket(tr_r.outputs, "Image", fallback_index=0), compat.comp_get_socket(comb.inputs, "Red", fallback_index=0))
    links.new(g_sock, compat.comp_get_socket(comb.inputs, "Green", fallback_index=1))
    links.new(compat.comp_get_socket(tr_b.outputs, "Image", fallback_index=0), compat.comp_get_socket(comb.inputs, "Blue", fallback_index=2))
    if a_sock is not None:
        a_in = compat.comp_get_socket(comb.inputs, "Alpha", fallback_index=None)
        if a_in is not None:
            links.new(a_sock, a_in)

    out_s = compat.comp_get_socket(comb.outputs, "Image", "Color", fallback_index=0)
    if mix_fac < 0.999:
        mx, out_s = compat.comp_mix_rgba(nodes, links, "MIX", mix_fac, src_sock, out_s)
        mx.location = (x_pos + 500, 0)
        return out_s, x_pos + 640
    return out_s, x_pos + 500


def _apply_compositor_effect_node(
    nodes, links, cur_sock, x_pos: int, fx_i: int, layer_op: float, eff, cur_f: int,
    res_x: int = 1920, res_y: int = 1080,
):
    """Apply a single Adjustment Layer effect in the Compositor tree, returning (new_cur_sock, new_x_pos)."""
    etype = eff.effect_type
    eff_mix = max(0.0, min(1.0, float(eff.mix) * layer_op))
    if eff_mix <= 0.001:
        return cur_sock, x_pos

    prev_sock = cur_sock
    try:
        if etype == "GAUSSIAN_BLUR":
            blur = nodes.new("CompositorNodeBlur")
            blur.name = f"ML_FX_{fx_i}_GAUSSIAN_BLUR"
            blur.location = (x_pos, 0)
            size_px = int(max(1, round(float(eff.radius) * float(res_y) * 1.15)))
            _set_comp_blur_size(blur, size_px)
            links.new(cur_sock, compat.comp_get_socket(blur.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(blur.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 170, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype in ("DIRECTIONAL_BLUR", "RADIAL_BLUR"):
            try:
                dblur = nodes.new("CompositorNodeDBlur")
                dblur.name = f"ML_FX_{fx_i}_{etype}"
                dblur.location = (x_pos, 0)
                compat.comp_set_input(dblur, ("Iterations",), 4, attr_fallback="iterations")
                if etype == "DIRECTIONAL_BLUR":
                    compat.comp_set_input(dblur, ("Distance",), max(0.0, float(eff.radius) * 0.45), attr_fallback="distance")
                    compat.comp_set_input(dblur, ("Angle",), math.radians(float(eff.angle)), attr_fallback="angle")
                else:
                    compat.comp_set_input(dblur, ("Zoom",), max(0.0, float(eff.radius) * 0.75), attr_fallback="zoom")
                links.new(cur_sock, compat.comp_get_socket(dblur.inputs, "Image", fallback_index=0))
                out_s = compat.comp_get_socket(dblur.outputs, "Image", fallback_index=0)
            except Exception:
                blur = nodes.new("CompositorNodeBlur")
                blur.name = f"ML_FX_{fx_i}_{etype}"
                blur.location = (x_pos, 0)
                _set_comp_blur_size(blur, int(max(1, round(float(eff.radius) * float(res_y) * 0.85))))
                links.new(cur_sock, compat.comp_get_socket(blur.inputs, "Image", fallback_index=0))
                out_s = compat.comp_get_socket(blur.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 170, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "SHARPEN":
            flt = nodes.new("CompositorNodeFilter")
            flt.name = f"ML_FX_{fx_i}_SHARPEN"
            flt.location = (x_pos, 0)
            compat.comp_set_input(
                flt, ("Type",),
                ("Box Sharpen", "Diamond Sharpen", "Sharpen", "SHARPEN"),
                attr_fallback="filter_type",
            )
            compat.comp_set_input(flt, ("Factor", "Fac"), min(1.0, max(0.0, float(eff.amount) * 0.45 * eff_mix)))
            links.new(cur_sock, compat.comp_get_socket(flt.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(flt.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "FILM_GRAIN":
            img = _get_or_create_comp_grain_image(eff.scale)
            img_node = nodes.new("CompositorNodeImage")
            img_node.name = f"ML_FX_{fx_i}_FILM_GRAIN"
            img_node.location = (x_pos, -220)
            if img is not None:
                img_node.image = img
            g_sock = _scale_comp_image_to_render(
                nodes, links, compat.comp_get_socket(img_node.outputs, "Image", fallback_index=0), x_pos + 150, -220
            )

            # Animated per-frame wrap shift (updated cheaply in _update_compositor_frame_shifts!)
            try:
                tr = nodes.new("CompositorNodeTranslate")
                tr.name = f"ML_CompShift_Grain_{fx_i}"
                tr.location = (x_pos + 300, -220)
                can_wrap = _configure_comp_translate_wrap(tr, axes="BOTH")
                try:
                    tr["ml_speed"] = float(eff.speed)
                    tr["ml_can_wrap"] = 1 if can_wrap else 0
                except Exception:
                    pass
                if can_wrap:
                    compat.comp_set_input(tr, ("X",), ((float(cur_f) * 73.0 * max(0.0, float(eff.speed))) % 256.0) - 128.0)
                    compat.comp_set_input(tr, ("Y",), ((float(cur_f) * 139.0 * max(0.0, float(eff.speed))) % 256.0) - 128.0)
                links.new(g_sock, compat.comp_get_socket(tr.inputs, "Image", fallback_index=0))
                g_sock = compat.comp_get_socket(tr.outputs, "Image", fallback_index=0)
            except Exception:
                pass

            # True zero-mean signed linear cinema grain: delta = (grain - 0.5), out = clamp(base + strength * delta)
            # Zero brightness shift and crisp, visible grain across dark backgrounds, midtones, AND highlights!
            sub_g, delta_sock = compat.comp_mix_rgba(
                nodes, links, "SUBTRACT", 1.0, g_sock, (0.5, 0.5, 0.5, 1.0), clamp_result=False,
            )
            sub_g.name = f"ML_FX_{fx_i}_FILM_GRAIN_CENTER"
            sub_g.location = (x_pos + 450, -220)

            mix_g, cur_sock = compat.comp_mix_rgba(
                nodes, links, "ADD",
                min(1.0, max(0.0, float(eff.amount) * 0.85 * eff_mix)),
                cur_sock, delta_sock, clamp_result=True,
            )
            mix_g.name = f"ML_FX_{fx_i}_FILM_GRAIN_MIX"
            mix_g.location = (x_pos + 600, 0)
            x_pos += 760

        elif etype == "SCANLINES":
            img = _get_or_create_comp_scanline_image(eff.scale)
            img_node = nodes.new("CompositorNodeImage")
            img_node.name = f"ML_FX_{fx_i}_SCANLINES"
            img_node.location = (x_pos, -220)
            if img is not None:
                img_node.image = img
            s_sock = _scale_comp_image_to_render(
                nodes, links, compat.comp_get_socket(img_node.outputs, "Image", fallback_index=0), x_pos + 150, -220
            )

            try:
                tr = nodes.new("CompositorNodeTranslate")
                tr.name = f"ML_CompShift_Scan_{fx_i}"
                tr.location = (x_pos + 300, -220)
                can_wrap = _configure_comp_translate_wrap(tr, axes="YAXIS")
                try:
                    tr["ml_speed"] = float(eff.speed)
                    tr["ml_can_wrap"] = 1 if can_wrap else 0
                except Exception:
                    pass
                if can_wrap:
                    compat.comp_set_input(tr, ("Y",), (float(cur_f) * 2.5 * float(eff.speed)) % 512.0)
                links.new(s_sock, compat.comp_get_socket(tr.inputs, "Image", fallback_index=0))
                s_sock = compat.comp_get_socket(tr.outputs, "Image", fallback_index=0)
            except Exception:
                pass

            mix_s, cur_sock = compat.comp_mix_rgba(
                nodes, links, "MULTIPLY",
                min(1.0, max(0.0, float(eff.amount) * 0.85 * eff_mix)),
                cur_sock, s_sock,
            )
            mix_s.name = f"ML_FX_{fx_i}_SCANLINES_MIX"
            mix_s.location = (x_pos + 450, 0)
            x_pos += 600

        elif etype == "SCANIMATE":
            # 1970s/80s Scanimate CRT pass: analog barrel & RGB phosphor dispersion + bloom + scanlines + colorizer
            try:
                ld = nodes.new("CompositorNodeLensdist")
                ld.name = f"ML_FX_{fx_i}_SCANIMATE_CRT"
                ld.location = (x_pos, 0)
                compat.comp_set_input(ld, ("Distortion",), max(-0.5, min(0.5, float(eff.amount) * 0.08 * eff_mix)))
                compat.comp_set_input(ld, ("Dispersion",), max(0.0, min(0.5, float(eff.radius) * 0.08 * eff_mix)))
                links.new(cur_sock, compat.comp_get_socket(ld.inputs, "Image", fallback_index=0))
                cur_sock = compat.comp_get_socket(ld.outputs, "Image", fallback_index=0)
                x_pos += 180
            except Exception:
                pass

            if float(eff.radius) > 0.01:
                try:
                    gl = nodes.new("CompositorNodeGlare")
                    gl.name = f"ML_FX_{fx_i}_SCANIMATE_BLOOM"
                    gl.location = (x_pos, 0)
                    if not compat.comp_set_input(gl, ("Glare Type", "Type"), "FOG_GLOW"):
                        if hasattr(gl, "glare_type"):
                            gl.glare_type = "FOG_GLOW"
                    compat.comp_set_input(gl, ("Threshold",), 0.45)
                    compat.comp_set_input(gl, ("Strength",), max(0.0, min(3.0, float(eff.radius) * 1.4 * eff_mix)))
                    links.new(cur_sock, compat.comp_get_socket(gl.inputs, "Image", fallback_index=0))
                    cur_sock = compat.comp_get_socket(gl.outputs, "Image", fallback_index=0)
                    x_pos += 180
                except Exception:
                    pass

            if float(eff.softness) > 0.01:
                img = _get_or_create_comp_scanline_image(max(2.0, float(eff.scale) * 2.0))
                img_node = nodes.new("CompositorNodeImage")
                img_node.name = f"ML_FX_{fx_i}_SCANIMATE_SCAN"
                img_node.location = (x_pos, -220)
                if img is not None:
                    img_node.image = img
                s_sock = _scale_comp_image_to_render(
                    nodes, links, compat.comp_get_socket(img_node.outputs, "Image", fallback_index=0), x_pos + 140, -220
                )
                mix_sc, cur_sock = compat.comp_mix_rgba(
                    nodes, links, "MULTIPLY",
                    min(1.0, max(0.0, float(eff.softness) * 0.65 * eff_mix)),
                    cur_sock, s_sock,
                )
                mix_sc.name = f"ML_FX_{fx_i}_SCANIMATE_SCAN_MIX"
                mix_sc.location = (x_pos + 300, 0)
                x_pos += 440

            col_fac = min(1.0, max(0.0, float(eff.threshold) * 0.65 * eff_mix))
            if col_fac > 1e-4:
                tint_c = (float(eff.color_a[0]), float(eff.color_a[1]), float(eff.color_a[2]), 1.0)
                mix_t, cur_sock = compat.comp_mix_rgba(nodes, links, "COLOR", col_fac, cur_sock, tint_c)
                mix_t.name = f"ML_FX_{fx_i}_SCANIMATE_TINT"
                mix_t.location = (x_pos, 0)
                x_pos += 180

        elif etype == "VIGNETTE":
            em = nodes.new("CompositorNodeEllipseMask")
            em.name = f"ML_FX_{fx_i}_VIGNETTE"
            em.location = (x_pos, -220)
            sz = max(0.15, min(1.2, 1.05 - float(eff.amount) * 0.50))
            # Blender 5.0+ uses inputs["Size"]; NEVER overwrite Node.width/height UI box dimensions on 5.0+!
            if not compat.comp_set_input(em, ("Size",), (sz, sz)):
                if not compat.is_blender_5_or_newer():
                    if hasattr(em, "width"):
                        em.width = sz
                    if hasattr(em, "height"):
                        em.height = sz
            vb = nodes.new("CompositorNodeBlur")
            vb.location = (x_pos + 170, -220)
            _set_comp_blur_size(vb, int(max(4, round(float(eff.softness) * float(res_y) * 0.22))))
            links.new(
                compat.comp_get_socket(em.outputs, "Mask", fallback_index=0),
                compat.comp_get_socket(vb.inputs, "Image", fallback_index=0),
            )
            mix_v, cur_sock = compat.comp_mix_rgba(
                nodes, links, "MULTIPLY",
                min(1.0, max(0.0, float(eff.intensity) * eff_mix)),
                cur_sock, compat.comp_get_socket(vb.outputs, "Image", fallback_index=0),
            )
            mix_v.name = f"ML_FX_{fx_i}_VIGNETTE_MIX"
            mix_v.location = (x_pos + 340, 0)
            x_pos += 500

        elif etype in ("GLOW", "NEON_GLOW"):
            glare = nodes.new("CompositorNodeGlare")
            glare.name = f"ML_FX_{fx_i}_{etype}"
            glare.location = (x_pos, 0)
            compat.comp_set_input(glare, ("Type",), ("Fog Glow", "Bloom", "FOG_GLOW", "BLOOM"), attr_fallback="glare_type")
            compat.comp_set_input(glare, ("Quality",), ("Medium", "MEDIUM"), attr_fallback="quality")

            thr = max(0.02, float(eff.threshold) * 0.55)
            strength = max(0.0, float(eff.intensity)) * eff_mix
            tint = tuple(eff.color_a)
            tint_amt = max(0.0, min(1.0, float(eff.amount)))

            if "Strength" in glare.inputs or "Threshold" in glare.inputs:
                compat.comp_set_input(glare, ("Threshold",), thr)
                compat.comp_set_input(glare, ("Strength",), strength * (1.4 if etype == "NEON_GLOW" else 1.0))
                compat.comp_set_input(glare, ("Size",), 0.75)
                if "Tint" in glare.inputs and tint_amt > 0.01:
                    tc = tuple(1.0 + (tint[i] - 1.0) * tint_amt for i in range(3)) + (1.0,)
                    compat.comp_set_input(glare, ("Tint",), tc)
                links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
                cur_sock = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)
                x_pos += 220
            else:
                if hasattr(glare, "threshold"):
                    glare.threshold = thr
                if hasattr(glare, "size"):
                    glare.size = 8
                if hasattr(glare, "mix"):
                    glare.mix = 1.0
                links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
                glow_sock = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)

                if strength <= 0.001:
                    return cur_sock, x_pos + 220
                exp_g = nodes.new("CompositorNodeExposure")
                exp_g.location = (x_pos + 180, -140)
                compat.comp_set_input(exp_g, ("Exposure",), math.log2(max(0.05, strength * (1.8 if etype == "NEON_GLOW" else 1.35))))
                links.new(glow_sock, compat.comp_get_socket(exp_g.inputs, "Image", fallback_index=0))
                glow_sock = compat.comp_get_socket(exp_g.outputs, "Image", fallback_index=0)

                if tint_amt > 0.01:
                    try:
                        mul_t, glow_sock = compat.comp_mix_rgba(
                            nodes, links, "MULTIPLY", tint_amt, glow_sock,
                            (tint[0], tint[1], tint[2], 1.0),
                        )
                        mul_t.location = (x_pos + 340, -140)
                    except Exception:
                        pass

                add_g, cur_sock = compat.comp_mix_rgba(nodes, links, "ADD", eff_mix, cur_sock, glow_sock)
                add_g.location = (x_pos + 500, 0)
                x_pos += 640

        elif etype == "BRIGHT_CONTRAST":
            bc = nodes.new("CompositorNodeBrightContrast")
            bc.name = f"ML_FX_{fx_i}_BRIGHT_CONTRAST"
            bc.location = (x_pos, 0)
            # Blender 5.0+ renamed 'Bright' -> 'Brightness'
            compat.comp_set_input(bc, ("Brightness", "Bright"), float(eff.offset_x) * 40.0 * eff_mix)
            compat.comp_set_input(bc, ("Contrast",), float(eff.amount) * 40.0 * eff_mix)
            links.new(cur_sock, compat.comp_get_socket(bc.inputs, "Image", "Color", fallback_index=0))
            cur_sock = compat.comp_get_socket(bc.outputs, "Image", "Color", fallback_index=0)
            x_pos += 220

        elif etype == "HUE_SATURATION":
            hs = nodes.new("CompositorNodeHueSat")
            hs.name = f"ML_FX_{fx_i}_HUE_SATURATION"
            hs.location = (x_pos, 0)
            compat.comp_set_input(hs, ("Hue",), (0.5 + float(eff.angle) / 360.0) % 1.0)
            compat.comp_set_input(hs, ("Saturation",), max(0.0, float(eff.intensity)))
            compat.comp_set_input(hs, ("Value",), max(0.0, 1.0 + float(eff.offset_x)))
            compat.comp_set_input(hs, ("Factor", "Fac"), eff_mix)
            links.new(cur_sock, compat.comp_get_socket(hs.inputs, "Image", "Color", fallback_index=0))
            cur_sock = compat.comp_get_socket(hs.outputs, "Image", "Color", fallback_index=0)
            x_pos += 220

        elif etype == "RGB_SPLIT":
            # True directional RGB channel split across the entire frame (honors both offset_x & offset_y!)
            dx_px = float(eff.offset_x) * float(res_y)
            dy_px = float(eff.offset_y) * float(res_y)
            try:
                cur_sock, x_pos = _apply_comp_rgb_split_channels(
                    nodes, links, cur_sock, x_pos, fx_i, dx_px, dy_px, eff_mix, tag="RGB_SPLIT",
                )
            except Exception:
                lens = nodes.new("CompositorNodeLensdist")
                lens.name = f"ML_FX_{fx_i}_RGB_SPLIT"
                lens.location = (x_pos, 0)
                compat.comp_set_input(lens, ("Dispersion",), min(1.0, abs(float(eff.offset_x)) * 2.5 * eff_mix))
                links.new(cur_sock, compat.comp_get_socket(lens.inputs, "Image", fallback_index=0))
                cur_sock = compat.comp_get_socket(lens.outputs, "Image", fallback_index=0)
                x_pos += 220

        elif etype == "EXPOSURE":
            exp = nodes.new("CompositorNodeExposure")
            exp.name = f"ML_FX_{fx_i}_EXPOSURE"
            exp.location = (x_pos, 0)
            compat.comp_set_input(exp, ("Exposure",), float(eff.amount) * eff_mix)
            links.new(cur_sock, compat.comp_get_socket(exp.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(exp.outputs, "Image", fallback_index=0)
            x_pos += 200
            gam_val = max(0.1, float(eff.intensity))
            if abs(gam_val - 1.0) > 1e-4:
                try:
                    gam_order = ("ShaderNodeGamma", "CompositorNodeGamma") if compat.is_blender_5_or_newer() else ("CompositorNodeGamma", "ShaderNodeGamma")
                    gn = compat.comp_new_node(nodes, *gam_order)
                    gn.location = (x_pos, 0)
                    compat.comp_set_input(gn, ("Gamma",), 1.0 + (gam_val - 1.0) * eff_mix)
                    links.new(cur_sock, compat.comp_get_socket(gn.inputs, "Image", "Color", fallback_index=0))
                    cur_sock = compat.comp_get_socket(gn.outputs, "Image", "Color", fallback_index=0)
                    x_pos += 180
                except Exception:
                    pass

        elif etype == "INVERT":
            inv = compat.comp_new_node(nodes, "CompositorNodeInvert", "ShaderNodeInvert")
            inv.name = f"ML_FX_{fx_i}_INVERT"
            inv.location = (x_pos, 0)
            compat.comp_set_input(inv, ("Factor", "Fac"), eff_mix)
            links.new(cur_sock, compat.comp_get_socket(inv.inputs, "Color", "Image", fallback_index=1))
            cur_sock = compat.comp_get_socket(inv.outputs, "Color", "Image", fallback_index=0)
            x_pos += 220

        elif etype == "POSTERIZE":
            post = nodes.new("CompositorNodePosterize")
            post.name = f"ML_FX_{fx_i}_POSTERIZE"
            post.location = (x_pos, 0)
            compat.comp_set_input(post, ("Steps",), max(2.0, round(float(eff.scale))))
            links.new(cur_sock, compat.comp_get_socket(post.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(post.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 170, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "MOSAIC":
            # Official Blender Compositor pixelate chain: Scale(down) -> Pixelate -> Scale(up)!
            # (Without Pixelate between the two Scales, Blender's transform compositor collapses them to identity!)
            cells = max(4.0, float(eff.scale) * 16.0)
            down = max(0.01, min(0.5, cells / float(max(64, res_x))))
            sc_down = nodes.new("CompositorNodeScale")
            sc_down.name = f"ML_FX_{fx_i}_MOSAIC"
            sc_down.location = (x_pos, 0)
            compat.comp_set_input(sc_down, ("Type",), ("Relative", "RELATIVE"), attr_fallback="space")
            compat.comp_set_input(sc_down, ("X",), down)
            compat.comp_set_input(sc_down, ("Y",), down)
            links.new(cur_sock, compat.comp_get_socket(sc_down.inputs, "Image", fallback_index=0))
            mid_s = compat.comp_get_socket(sc_down.outputs, "Image", fallback_index=0)

            try:
                pix_n = nodes.new("CompositorNodePixelate")
                pix_n.location = (x_pos + 150, 0)
                links.new(mid_s, compat.comp_get_socket(pix_n.inputs, "Color", "Image", fallback_index=0))
                mid_s = compat.comp_get_socket(pix_n.outputs, "Color", "Image", fallback_index=0)
            except Exception:
                pass

            sc_up = nodes.new("CompositorNodeScale")
            sc_up.location = (x_pos + 300, 0)
            compat.comp_set_input(sc_up, ("Type",), ("Relative", "RELATIVE"), attr_fallback="space")
            compat.comp_set_input(sc_up, ("X",), 1.0 / down)
            compat.comp_set_input(sc_up, ("Y",), 1.0 / down)
            links.new(mid_s, compat.comp_get_socket(sc_up.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(sc_up.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 460, 0)
                x_pos += 620
            else:
                cur_sock = out_s
                x_pos += 480

        elif etype in ("TINT", "TRITONE", "THRESHOLD"):
            ramp, ramp_in, ramp_out = compat.comp_color_ramp(nodes)
            ramp.name = f"ML_FX_{fx_i}_{etype}"
            ramp.location = (x_pos, -160)
            if etype == "THRESHOLD":
                thr = max(0.01, min(0.99, float(eff.threshold)))
                ramp.color_ramp.interpolation = "CONSTANT"
                ramp.color_ramp.elements[0].position = 0.0
                ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
                ramp.color_ramp.elements[1].position = thr
                ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
            else:
                ramp.color_ramp.elements[0].color = tuple(eff.color_a)
                ramp.color_ramp.elements[1].color = tuple(eff.color_c if etype == "TRITONE" else eff.color_b)
                if etype == "TRITONE":
                    mid = ramp.color_ramp.elements.new(0.5)
                    mid.color = tuple(eff.color_b)
            links.new(cur_sock, ramp_in)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, ramp_out)
            mx.location = (x_pos + 240, 0)
            x_pos += 400

        elif etype == "FILL_COLOR":
            rgb_n, rgb_out = compat.comp_rgb(nodes, eff.color_a)
            rgb_n.name = f"ML_FX_{fx_i}_FILL_COLOR"
            rgb_n.location = (x_pos, -160)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, rgb_out)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype in ("GRADIENT_RAMP", "FOUR_COLOR_GRADIENT", "CHECKER_GRID", "NOISE_PLASMA"):
            gen_img = _build_comp_generator_image(etype, eff, fx_i)
            img_node = nodes.new("CompositorNodeImage")
            img_node.name = f"ML_FX_{fx_i}_{etype}"
            img_node.location = (x_pos, -220)
            if gen_img is not None:
                img_node.image = gen_img
            gen_sock = _scale_comp_image_to_render(
                nodes, links, compat.comp_get_socket(img_node.outputs, "Image", fallback_index=0), x_pos + 150, -220
            )
            if etype == "NOISE_PLASMA":
                try:
                    tr = nodes.new("CompositorNodeTranslate")
                    tr.name = f"ML_CompShift_Plasma_{fx_i}"
                    tr.location = (x_pos + 300, -220)
                    can_wrap = _configure_comp_translate_wrap(tr, axes="BOTH")
                    try:
                        tr["ml_speed"] = float(eff.speed)
                        tr["ml_can_wrap"] = 1 if can_wrap else 0
                    except Exception:
                        pass
                    if can_wrap:
                        compat.comp_set_input(tr, ("X",), (float(cur_f) * 4.0 * float(eff.speed)) % 512.0)
                        compat.comp_set_input(tr, ("Y",), (float(cur_f) * 2.5 * float(eff.speed)) % 512.0)
                    links.new(gen_sock, compat.comp_get_socket(tr.inputs, "Image", fallback_index=0))
                    gen_sock = compat.comp_get_socket(tr.outputs, "Image", fallback_index=0)
                except Exception:
                    pass
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, gen_sock)
            mx.name = f"ML_FX_{fx_i}_{etype}_MIX"
            mx.location = (x_pos + 450, 0)
            x_pos += 600

        elif etype in ("WAVE_WARP", "TURBULENT_DISPLACE", "GLITCH_DISPLACE"):
            disp_img = _build_comp_displace_image(etype, eff, fx_i)
            img_node = nodes.new("CompositorNodeImage")
            img_node.name = f"ML_FX_{fx_i}_{etype}"
            img_node.location = (x_pos, -220)
            if disp_img is not None:
                img_node.image = disp_img
            d_sock = _scale_comp_image_to_render(
                nodes, links, compat.comp_get_socket(img_node.outputs, "Image", fallback_index=0), x_pos + 150, -220
            )
            shift_prefix = {"WAVE_WARP": "Wave", "TURBULENT_DISPLACE": "Turb", "GLITCH_DISPLACE": "Glitch"}[etype]
            wrap_axes = "BOTH" if etype == "TURBULENT_DISPLACE" else "YAXIS"
            try:
                tr = nodes.new("CompositorNodeTranslate")
                tr.name = f"ML_CompShift_{shift_prefix}_{fx_i}"
                tr.location = (x_pos + 300, -220)
                can_wrap = _configure_comp_translate_wrap(tr, axes=wrap_axes)
                try:
                    tr["ml_speed"] = float(eff.speed)
                    tr["ml_can_wrap"] = 1 if can_wrap else 0
                except Exception:
                    pass
                if can_wrap:
                    if etype == "WAVE_WARP":
                        compat.comp_set_input(tr, ("Y",), (float(cur_f) * 8.0 * float(eff.speed)) % 512.0)
                    elif etype == "TURBULENT_DISPLACE":
                        compat.comp_set_input(tr, ("X",), (float(cur_f) * 5.0 * float(eff.speed)) % 512.0)
                        compat.comp_set_input(tr, ("Y",), (float(cur_f) * 3.5 * float(eff.speed)) % 512.0)
                    else:
                        step = max(1.0, round(6.0 / max(0.1, float(eff.speed))))
                        k = math.floor(float(cur_f) / step)
                        compat.comp_set_input(tr, ("Y",), ((k * 97.0) % 512.0) - 256.0)
                links.new(d_sock, compat.comp_get_socket(tr.inputs, "Image", fallback_index=0))
                d_sock = compat.comp_get_socket(tr.outputs, "Image", fallback_index=0)
            except Exception:
                pass

            # Center displacement vector around 0.0 (subtract 0.5 unclamped) so the frame never shifts!
            sub_d, vec_sock = compat.comp_mix_rgba(
                nodes, links, "SUBTRACT", 1.0, d_sock, (0.5, 0.5, 0.5, 1.0), clamp_result=False,
            )
            sub_d.location = (x_pos + 450, -220)

            disp_n = nodes.new("CompositorNodeDisplace")
            disp_n.name = f"ML_FX_{fx_i}_{etype}_DISP"
            disp_n.location = (x_pos + 600, 0)
            amp_px = max(0.0, float(eff.amount)) * float(res_y) * (0.08 if etype == "GLITCH_DISPLACE" else 0.06) * eff_mix
            compat.comp_set_input(disp_n, ("X Scale",), amp_px)
            compat.comp_set_input(disp_n, ("Y Scale",), amp_px if etype == "TURBULENT_DISPLACE" else 0.0)
            links.new(cur_sock, compat.comp_get_socket(disp_n.inputs, "Image", fallback_index=0))
            links.new(vec_sock, compat.comp_get_socket(disp_n.inputs, "Vector", fallback_index=1))
            cur_sock = compat.comp_get_socket(disp_n.outputs, "Image", fallback_index=0)
            x_pos += 760

            # Digital Glitch also adds chromatic RGB channel tear!
            if etype == "GLITCH_DISPLACE":
                try:
                    tear_px = max(1.0, float(eff.amount) * float(res_y) * 0.012)
                    cur_sock, x_pos = _apply_comp_rgb_split_channels(
                        nodes, links, cur_sock, x_pos, fx_i, tear_px, 0.0, min(1.0, eff_mix * 0.85), tag="GLITCH_RGB",
                    )
                except Exception:
                    pass

        elif etype == "DROP_SHADOW":
            # Alpha-aware compositor Drop Shadow behind transparent layers
            dx_px = float(eff.offset_x) * float(res_y)
            dy_px = float(eff.offset_y) * float(res_y)
            tr_s = nodes.new("CompositorNodeTranslate")
            tr_s.name = f"ML_FX_{fx_i}_DROP_SHADOW"
            tr_s.location = (x_pos, -200)
            compat.comp_set_input(tr_s, ("X",), dx_px)
            compat.comp_set_input(tr_s, ("Y",), dy_px)
            links.new(cur_sock, compat.comp_get_socket(tr_s.inputs, "Image", fallback_index=0))
            sh_sock = compat.comp_get_socket(tr_s.outputs, "Image", fallback_index=0)

            soft_px = int(max(1, float(eff.softness) * 28.0))
            sh_blur = nodes.new("CompositorNodeBlur")
            sh_blur.location = (x_pos + 160, -200)
            _set_comp_blur_size(sh_blur, soft_px)
            links.new(sh_sock, compat.comp_get_socket(sh_blur.inputs, "Image", fallback_index=0))
            sh_sock = compat.comp_get_socket(sh_blur.outputs, "Image", fallback_index=0)

            sc = tuple(eff.color_a)
            mx_sc, sh_tint = compat.comp_mix_rgba(nodes, links, "MULTIPLY", 1.0, sh_sock, (sc[0], sc[1], sc[2], 1.0))
            mx_sc.location = (x_pos + 320, -200)

            ao = nodes.new("CompositorNodeAlphaOver")
            ao.location = (x_pos + 480, 0)
            compat.comp_set_input(ao, ("Factor", "Fac"), min(1.0, max(0.0, float(eff.intensity) * eff_mix)))
            links.new(sh_tint, compat.comp_get_socket(ao.inputs, "Background", fallback_index=1))
            links.new(cur_sock, compat.comp_get_socket(ao.inputs, "Foreground", fallback_index=2))
            cur_sock = compat.comp_get_socket(ao.outputs, "Image", fallback_index=0)
            x_pos += 640

        elif etype == "STROKE_OUTLINE":
            # Alpha-aware compositor Outline using Dilate/Erode + AlphaOver behind
            sep = compat.comp_new_node(nodes, "CompositorNodeSeparateColor", "ShaderNodeSeparateColor")
            sep.name = f"ML_FX_{fx_i}_STROKE_OUTLINE"
            sep.location = (x_pos, -200)
            links.new(cur_sock, compat.comp_get_socket(sep.inputs, "Image", "Color", fallback_index=0))
            a_sock = compat.comp_get_socket(sep.outputs, "Alpha", fallback_index=3)

            dil = nodes.new("CompositorNodeDilateErode")
            dil.location = (x_pos + 160, -200)
            px_w = int(max(1, round(float(eff.radius) * float(res_y))))
            compat.comp_set_input(dil, ("Size", "Distance"), px_w, attr_fallback="distance")
            links.new(a_sock, compat.comp_get_socket(dil.inputs, "Mask", fallback_index=0))

            oc = tuple(eff.color_a)
            mx_o, out_tint = compat.comp_mix_rgba(
                nodes, links, "MULTIPLY", 1.0,
                compat.comp_get_socket(dil.outputs, "Mask", fallback_index=0),
                (oc[0], oc[1], oc[2], 1.0),
            )
            mx_o.location = (x_pos + 320, -200)

            ao = nodes.new("CompositorNodeAlphaOver")
            ao.location = (x_pos + 480, 0)
            compat.comp_set_input(ao, ("Factor", "Fac"), eff_mix)
            links.new(out_tint, compat.comp_get_socket(ao.inputs, "Background", fallback_index=1))
            links.new(cur_sock, compat.comp_get_socket(ao.inputs, "Foreground", fallback_index=2))
            cur_sock = compat.comp_get_socket(ao.outputs, "Image", fallback_index=0)
            x_pos += 640

        elif etype == "LEVELS":
            bp = max(0.0, min(0.95, float(eff.offset_x)))
            wp = max(bp + 0.05, min(2.0, float(eff.intensity)))
            if compat.is_blender_5_or_newer():
                mr = compat.comp_new_node(nodes, "ShaderNodeMapRange", "CompositorNodeCurveRGB")
            else:
                mr = compat.comp_new_node(nodes, "CompositorNodeCurveRGB", "CompositorNodeMapRange")
            mr.name = f"ML_FX_{fx_i}_LEVELS"
            mr.location = (x_pos, 0)
            if getattr(mr, "bl_idname", "") == "ShaderNodeMapRange" or hasattr(mr, "data_type"):
                mr.data_type = "FLOAT_VECTOR"
                if hasattr(mr, "clamp"):
                    mr.clamp = True
                compat.comp_set_input(mr, ("From Min",), (bp, bp, bp))
                compat.comp_set_input(mr, ("From Max",), (wp, wp, wp))
                links.new(cur_sock, compat.comp_get_socket(mr.inputs, "Vector", "Value", fallback_index=0))
                out_s = compat.comp_get_socket(mr.outputs, "Vector", "Result", "Value", fallback_index=0)
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 200, 0)
                x_pos += 360
            elif getattr(mr, "bl_idname", "") == "CompositorNodeCurveRGB":
                compat.comp_set_input(mr, ("Factor", "Fac"), eff_mix)
                compat.comp_set_input(mr, ("Black Level",), (bp, bp, bp, 1.0))
                compat.comp_set_input(mr, ("White Level",), (wp, wp, wp, 1.0))
                links.new(cur_sock, compat.comp_get_socket(mr.inputs, "Image", "Color", fallback_index=1))
                cur_sock = compat.comp_get_socket(mr.outputs, "Image", "Color", fallback_index=0)
                x_pos += 240
            else:
                if hasattr(mr, "use_clamp"):
                    mr.use_clamp = True
                compat.comp_set_input(mr, ("From Min",), bp)
                compat.comp_set_input(mr, ("From Max",), wp)
                links.new(cur_sock, compat.comp_get_socket(mr.inputs, "Value", fallback_index=0))
                out_s = compat.comp_get_socket(mr.outputs, "Value", "Result", fallback_index=0)
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340

        elif etype == "COMP_GLARE":
            glare = nodes.new("CompositorNodeGlare")
            glare.name = f"ML_FX_{fx_i}_COMP_GLARE"
            glare.location = (x_pos, 0)
            compat.comp_set_input(glare, ("Type",), ("Streaks", "STREAKS", "Fog Glow", "FOG_GLOW"), attr_fallback="glare_type")
            compat.comp_set_input(glare, ("Quality",), ("Medium", "MEDIUM"), attr_fallback="quality")
            compat.comp_set_input(glare, ("Threshold",), max(0.01, float(eff.threshold)), attr_fallback="threshold")
            compat.comp_set_input(glare, ("Strength",), max(0.0, float(eff.intensity)) * eff_mix)
            compat.comp_set_input(glare, ("Streaks",), max(1, min(16, int(round(float(eff.scale))))), attr_fallback="streaks")
            compat.comp_set_input(glare, ("Angle Offset", "Streak Angle"), math.radians(float(eff.angle)), attr_fallback="angle_offset")
            compat.comp_set_input(glare, ("Fade",), max(0.5, min(0.99, float(eff.softness))), attr_fallback="fade")
            links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_LENS_DISTORT":
            ld = nodes.new("CompositorNodeLensdist")
            ld.name = f"ML_FX_{fx_i}_COMP_LENS_DISTORT"
            ld.location = (x_pos, 0)
            if hasattr(ld, "use_fit"):
                ld.use_fit = True
            compat.comp_set_input(ld, ("Distortion", "Distort"), max(-1.0, min(1.0, float(eff.amount))))
            compat.comp_set_input(ld, ("Dispersion",), max(0.0, min(1.0, float(eff.intensity))))
            links.new(cur_sock, compat.comp_get_socket(ld.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(ld.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_SUN_BEAMS":
            sb = nodes.new("CompositorNodeSunBeams")
            sb.name = f"ML_FX_{fx_i}_COMP_SUN_BEAMS"
            sb.location = (x_pos, 0)
            sx = max(0.0, min(1.0, float(eff.offset_x)))
            sy = max(0.0, min(1.0, float(eff.offset_y)))
            if not compat.comp_set_input(sb, ("Source",), (sx, sy)):
                if hasattr(sb, "source"):
                    try:
                        sb.source = (sx, sy)
                    except Exception:
                        pass
            compat.comp_set_input(sb, ("Length", "Ray Length"), max(0.0, min(1.0, float(eff.amount))), attr_fallback="ray_length")
            links.new(cur_sock, compat.comp_get_socket(sb.inputs, "Image", fallback_index=0))
            beam_s = compat.comp_get_socket(sb.outputs, "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "ADD", eff_mix, cur_sock, beam_s)
            mx.name = f"ML_FX_{fx_i}_COMP_SUN_BEAMS_ADD"
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "COMP_KUWAHARA":
            kw = nodes.new("CompositorNodeKuwahara")
            kw.name = f"ML_FX_{fx_i}_COMP_KUWAHARA"
            kw.location = (x_pos, 0)
            compat.comp_set_input(kw, ("Type",), ("Anisotropic", "ANISOTROPIC", "Classic", "CLASSIC"), attr_fallback="variation")
            compat.comp_set_input(kw, ("Size",), max(1, int(round(float(eff.scale)))), attr_fallback="size")
            compat.comp_set_input(kw, ("Uniformity",), max(0.0, min(10.0, float(eff.amount) * 4.0)), attr_fallback="uniformity")
            links.new(cur_sock, compat.comp_get_socket(kw.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(kw.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_BOKEH_BLUR":
            b_img = nodes.new("CompositorNodeBokehImage")
            b_img.name = f"ML_FX_{fx_i}_COMP_BOKEH_IMG"
            b_img.location = (x_pos, -180)
            compat.comp_set_input(b_img, ("Flaps",), max(3, min(24, int(round(float(eff.scale))))), attr_fallback="flaps")
            compat.comp_set_input(b_img, ("Angle",), math.radians(float(eff.angle)), attr_fallback="angle")

            bb = nodes.new("CompositorNodeBokehBlur")
            bb.name = f"ML_FX_{fx_i}_COMP_BOKEH_BLUR"
            bb.location = (x_pos + 170, 0)
            sz_px = max(0.0, float(eff.radius) * float(res_y) * 1.1)
            compat.comp_set_input(bb, ("Size",), sz_px)
            links.new(cur_sock, compat.comp_get_socket(bb.inputs, "Image", fallback_index=0))
            links.new(
                compat.comp_get_socket(b_img.outputs, "Image", fallback_index=0),
                compat.comp_get_socket(bb.inputs, "Bokeh", fallback_index=1),
            )
            out_s = compat.comp_get_socket(bb.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 340, 0)
                x_pos += 500
            else:
                cur_sock = out_s
                x_pos += 360

        elif etype == "COMP_COLOR_BALANCE":
            cb = nodes.new("CompositorNodeColorBalance")
            cb.name = f"ML_FX_{fx_i}_COMP_COLOR_BALANCE"
            cb.location = (x_pos, 0)
            compat.comp_set_input(cb, ("Type",), ("Lift/Gamma/Gain", "LIFT_GAMMA_GAIN"), attr_fallback="correction_method")
            compat.comp_set_input(cb, ("Factor", "Fac"), eff_mix)
            c_lift = (float(eff.color_a[0]), float(eff.color_a[1]), float(eff.color_a[2]))
            c_gamma = (float(eff.color_b[0]), float(eff.color_b[1]), float(eff.color_b[2]))
            c_gain = (float(eff.color_c[0]), float(eff.color_c[1]), float(eff.color_c[2]))
            if not compat.comp_set_input(cb, ("Lift",), c_lift + (1.0,)) and hasattr(cb, "lift"):
                cb.lift = c_lift
            if not compat.comp_set_input(cb, ("Gamma",), c_gamma + (1.0,)) and hasattr(cb, "gamma"):
                cb.gamma = c_gamma
            if not compat.comp_set_input(cb, ("Gain",), c_gain + (1.0,)) and hasattr(cb, "gain"):
                cb.gain = c_gain
            links.new(cur_sock, compat.comp_get_socket(cb.inputs, "Image", fallback_index=1))
            cur_sock = compat.comp_get_socket(cb.outputs, "Image", fallback_index=0)
            x_pos += 240

        elif etype == "COMP_FOG_GLOW":
            glare = nodes.new("CompositorNodeGlare")
            glare.name = f"ML_FX_{fx_i}_COMP_FOG_GLOW"
            glare.location = (x_pos, 0)
            compat.comp_set_input(glare, ("Type",), ("Fog Glow", "Bloom", "FOG_GLOW", "BLOOM"), attr_fallback="glare_type")
            compat.comp_set_input(glare, ("Quality",), ("Medium", "MEDIUM"), attr_fallback="quality")
            compat.comp_set_input(glare, ("Threshold",), max(0.01, float(eff.threshold)), attr_fallback="threshold")
            compat.comp_set_input(glare, ("Strength",), max(0.0, float(eff.intensity)) * eff_mix)
            if "Size" in glare.inputs:
                compat.comp_set_input(glare, ("Size",), max(0.1, min(1.0, float(eff.softness))))
            elif hasattr(glare, "size"):
                glare.size = max(1, min(9, int(round(float(eff.softness) * 9.0))))
            links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_GHOSTS":
            glare = nodes.new("CompositorNodeGlare")
            glare.name = f"ML_FX_{fx_i}_COMP_GHOSTS"
            glare.location = (x_pos, 0)
            compat.comp_set_input(glare, ("Type",), ("Ghosts", "GHOSTS", "Fog Glow", "FOG_GLOW"), attr_fallback="glare_type")
            compat.comp_set_input(glare, ("Quality",), ("Medium", "MEDIUM"), attr_fallback="quality")
            compat.comp_set_input(glare, ("Threshold",), max(0.01, float(eff.threshold)), attr_fallback="threshold")
            compat.comp_set_input(glare, ("Strength",), max(0.0, float(eff.intensity)) * eff_mix)
            compat.comp_set_input(glare, ("Iterations",), max(2, min(5, int(round(float(eff.scale))))), attr_fallback="iterations")
            compat.comp_set_input(glare, ("Color Modulation",), max(0.0, min(1.0, float(eff.amount))), attr_fallback="color_modulation")
            links.new(cur_sock, compat.comp_get_socket(glare.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(glare.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_BILATERAL_BLUR":
            bb = nodes.new("CompositorNodeBilateralblur")
            bb.name = f"ML_FX_{fx_i}_COMP_BILATERAL_BLUR"
            bb.location = (x_pos, 0)
            compat.comp_set_input(bb, ("Iterations",), max(1, min(32, int(round(float(eff.scale))))), attr_fallback="iterations")
            compat.comp_set_input(bb, ("Color Sigma",), max(0.01, float(eff.softness)), attr_fallback="sigma_color")
            compat.comp_set_input(bb, ("Space Sigma",), max(0.1, float(eff.amount) * 4.0), attr_fallback="sigma_space")
            links.new(cur_sock, compat.comp_get_socket(bb.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(bb.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_DEFOCUS":
            df = nodes.new("CompositorNodeDefocus")
            df.name = f"ML_FX_{fx_i}_COMP_DEFOCUS"
            df.location = (x_pos, 0)
            if hasattr(df, "use_zbuffer"):
                df.use_zbuffer = False
            sz_px = max(0.0, float(eff.radius) * float(res_y) * 1.1)
            if hasattr(df, "blur_max"):
                df.blur_max = max(1.0, sz_px)
            compat.comp_set_input(df, ("Z", "Depth"), max(0.0, sz_px * 0.25))
            compat.comp_set_input(df, ("Threshold",), max(0.0, float(eff.threshold)), attr_fallback="threshold")
            links.new(cur_sock, compat.comp_get_socket(df.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(df.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_DILATE_ERODE":
            de = nodes.new("CompositorNodeDilateErode")
            de.name = f"ML_FX_{fx_i}_COMP_DILATE_ERODE"
            de.location = (x_pos, 0)
            dist = int(round(float(eff.amount)))
            compat.comp_set_input(de, ("Size", "Distance"), dist, attr_fallback="distance")
            links.new(cur_sock, compat.comp_get_socket(de.inputs, "Mask", "Image", fallback_index=0))
            out_s = compat.comp_get_socket(de.outputs, "Mask", "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "COMP_DESPECKLE":
            ds = nodes.new("CompositorNodeDespeckle")
            ds.name = f"ML_FX_{fx_i}_COMP_DESPECKLE"
            ds.location = (x_pos, 0)
            compat.comp_set_input(ds, ("Factor", "Fac"), eff_mix)
            compat.comp_set_input(ds, ("Threshold",), max(0.0, min(1.0, float(eff.threshold))), attr_fallback="threshold")
            compat.comp_set_input(ds, ("Neighbor", "Color Threshold"), max(0.0, min(1.0, float(eff.amount))), attr_fallback="threshold_neighbor")
            links.new(cur_sock, compat.comp_get_socket(ds.inputs, "Image", fallback_index=1))
            cur_sock = compat.comp_get_socket(ds.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "COMP_ANTI_ALIAS":
            aa = nodes.new("CompositorNodeAntiAliasing")
            aa.name = f"ML_FX_{fx_i}_COMP_ANTI_ALIAS"
            aa.location = (x_pos, 0)
            compat.comp_set_input(aa, ("Threshold",), max(0.0, min(1.0, float(eff.threshold))), attr_fallback="threshold")
            compat.comp_set_input(aa, ("Contrast Limit",), max(0.0, min(1.0, float(eff.amount))), attr_fallback="contrast_limit")
            links.new(cur_sock, compat.comp_get_socket(aa.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(aa.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype in ("COMP_EDGE_DETECT", "COMP_EMBOSS"):
            flt = nodes.new("CompositorNodeFilter")
            flt.name = f"ML_FX_{fx_i}_{etype}"
            flt.location = (x_pos, 0)
            if etype == "COMP_EDGE_DETECT":
                compat.comp_set_input(flt, ("Type",), ("Sobel", "SOBEL", "Kirsch", "KIRSCH"), attr_fallback="filter_type")
            else:
                compat.comp_set_input(flt, ("Type",), ("Shadow", "SHADOW", "Laplace", "LAPLACE"), attr_fallback="filter_type")
            compat.comp_set_input(flt, ("Factor", "Fac"), max(0.0, min(1.0, float(eff.amount) * eff_mix)))
            links.new(cur_sock, compat.comp_get_socket(flt.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(flt.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "COMP_DENOISE":
            dn = nodes.new("CompositorNodeDenoise")
            dn.name = f"ML_FX_{fx_i}_COMP_DENOISE"
            dn.location = (x_pos, 0)
            links.new(cur_sock, compat.comp_get_socket(dn.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(dn.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_TONEMAP":
            tm = nodes.new("CompositorNodeTonemap")
            tm.name = f"ML_FX_{fx_i}_COMP_TONEMAP"
            tm.location = (x_pos, 0)
            compat.comp_set_input(tm, ("Type",), ("Rh Simple", "RH_SIMPLE", "R/D Photoreceptor", "RD_PHOTORECEPTOR"), attr_fallback="tonemap_type")
            compat.comp_set_input(tm, ("Key",), max(0.01, min(1.0, float(eff.intensity))), attr_fallback="key")
            compat.comp_set_input(tm, ("Gamma",), max(0.1, min(3.0, float(eff.amount))), attr_fallback="gamma")
            links.new(cur_sock, compat.comp_get_socket(tm.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(tm.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_COLOR_CORRECTION":
            cc = nodes.new("CompositorNodeColorCorrection")
            cc.name = f"ML_FX_{fx_i}_COMP_COLOR_CORRECTION"
            cc.location = (x_pos, 0)
            compat.comp_set_input(cc, ("Master Saturation",), max(0.0, float(eff.intensity)), attr_fallback="master_saturation")
            compat.comp_set_input(cc, ("Master Contrast",), max(0.0, float(eff.amount)), attr_fallback="master_contrast")
            compat.comp_set_input(cc, ("Master Gamma",), max(0.05, float(eff.softness)), attr_fallback="master_gamma")
            compat.comp_set_input(cc, ("Master Gain",), max(0.0, float(eff.offset_x)), attr_fallback="master_gain")
            links.new(cur_sock, compat.comp_get_socket(cc.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(cc.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_BW_MONOCHROME":
            bw = compat.comp_new_node(nodes, "CompositorNodeRGBToBW", "ShaderNodeRGBToBW")
            bw.name = f"ML_FX_{fx_i}_COMP_BW_MONOCHROME"
            bw.location = (x_pos, 0)
            links.new(cur_sock, compat.comp_get_socket(bw.inputs, "Image", "Color", fallback_index=0))
            out_s = compat.comp_get_socket(bw.outputs, "Val", "Value", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "COMP_CHROMA_KEY":
            ck = compat.comp_new_node(nodes, "CompositorNodeColorMatte", "CompositorNodeChromaMatte")
            ck.name = f"ML_FX_{fx_i}_COMP_CHROMA_KEY"
            ck.location = (x_pos, 0)
            kcol = (float(eff.color_a[0]), float(eff.color_a[1]), float(eff.color_a[2]), 1.0)
            compat.comp_set_input(ck, ("Key Color",), kcol)
            compat.comp_set_input(ck, ("Hue", "Acceptance"), max(0.01, min(1.0, float(eff.threshold))), attr_fallback="color_hue")
            compat.comp_set_input(ck, ("Saturation", "Cutoff"), max(0.01, min(1.0, float(eff.softness))), attr_fallback="color_saturation")
            links.new(cur_sock, compat.comp_get_socket(ck.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(ck.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_LUMA_KEY":
            lk = nodes.new("CompositorNodeLumaMatte")
            lk.name = f"ML_FX_{fx_i}_COMP_LUMA_KEY"
            lk.location = (x_pos, 0)
            compat.comp_set_input(lk, ("Low",), max(0.0, min(1.0, float(eff.threshold))), attr_fallback="limit_min")
            compat.comp_set_input(lk, ("High",), max(0.0, min(1.0, float(eff.amount))), attr_fallback="limit_max")
            links.new(cur_sock, compat.comp_get_socket(lk.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(lk.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_COLOR_SPILL":
            sp = nodes.new("CompositorNodeColorSpill")
            sp.name = f"ML_FX_{fx_i}_COMP_COLOR_SPILL"
            sp.location = (x_pos, 0)
            compat.comp_set_input(sp, ("Factor", "Fac"), max(0.0, min(1.0, float(eff.amount) * eff_mix)))
            compat.comp_set_input(sp, ("Channel",), ("G", "Green"), attr_fallback="channel")
            compat.comp_set_input(sp, ("Ratio",), max(0.0, min(2.0, float(eff.threshold) * 2.0)), attr_fallback="ratio")
            links.new(cur_sock, compat.comp_get_socket(sp.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(sp.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "COMP_FLIP":
            fl = nodes.new("CompositorNodeFlip")
            fl.name = f"ML_FX_{fx_i}_COMP_FLIP"
            fl.location = (x_pos, 0)
            if eff.mode == "VERTICAL":
                compat.comp_set_input(fl, ("Axis",), ("Y", "Flip Y"), attr_fallback="axis")
            elif eff.mode == "RADIAL":
                compat.comp_set_input(fl, ("Axis",), ("XY", "Flip X & Y"), attr_fallback="axis")
            else:
                compat.comp_set_input(fl, ("Axis",), ("X", "Flip X"), attr_fallback="axis")
            links.new(cur_sock, compat.comp_get_socket(fl.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(fl.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "COMP_TRANSFORM":
            tr = nodes.new("CompositorNodeTransform")
            tr.name = f"ML_FX_{fx_i}_COMP_TRANSFORM"
            tr.location = (x_pos, 0)
            compat.comp_set_input(tr, ("X",), float(eff.offset_x) * float(res_x))
            compat.comp_set_input(tr, ("Y",), float(eff.offset_y) * float(res_y))
            compat.comp_set_input(tr, ("Angle",), math.radians(float(eff.angle)))
            compat.comp_set_input(tr, ("Scale",), max(0.01, float(eff.scale)))
            links.new(cur_sock, compat.comp_get_socket(tr.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(tr.outputs, "Image", fallback_index=0)
            if eff_mix < 0.999:
                mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                mx.location = (x_pos + 180, 0)
                x_pos += 340
            else:
                cur_sock = out_s
                x_pos += 220

        elif etype == "VIBRANCE":
            hsv = nodes.new("CompositorNodeHueSat")
            hsv.name = f"ML_FX_{fx_i}_VIBRANCE"
            hsv.location = (x_pos, 0)
            compat.comp_set_input(hsv, ("Hue",), 0.5)
            compat.comp_set_input(hsv, ("Saturation",), max(0.0, 1.0 + float(eff.amount) * 0.75 * float(eff.intensity)))
            compat.comp_set_input(hsv, ("Value",), 1.0)
            compat.comp_set_input(hsv, ("Fac", "Factor"), eff_mix)
            links.new(cur_sock, compat.comp_get_socket(hsv.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(hsv.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "PHOTO_FILTER":
            ca = tuple(eff.color_a)
            density = max(0.0, min(1.0, float(eff.amount))) * eff_mix
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MULTIPLY", density, cur_sock, (ca[0], ca[1], ca[2], 1.0))
            mx.name = f"ML_FX_{fx_i}_PHOTO_FILTER"
            mx.location = (x_pos, 0)
            x_pos += 220

        elif etype == "FIND_EDGES":
            flt = nodes.new("CompositorNodeFilter")
            flt.name = f"ML_FX_{fx_i}_FIND_EDGES"
            flt.location = (x_pos, 0)
            try:
                flt.filter_type = "SOBEL"
            except Exception:
                pass
            compat.comp_set_input(flt, ("Fac", "Factor"), min(1.0, max(0.0, float(eff.intensity) * 0.5)) * eff_mix)
            links.new(cur_sock, compat.comp_get_socket(flt.inputs, "Image", fallback_index=0))
            cur_sock = compat.comp_get_socket(flt.outputs, "Image", fallback_index=0)
            x_pos += 220

        elif etype == "CC_LIGHT_SWEEP":
            gl = nodes.new("CompositorNodeGlare")
            gl.name = f"ML_FX_{fx_i}_LIGHT_SWEEP"
            gl.location = (x_pos, 0)
            try:
                gl.glare_type = "STREAKS"
            except Exception:
                pass
            compat.comp_set_input(gl, ("Threshold",), 0.35)
            compat.comp_set_input(gl, ("Mix",), max(-1.0, min(1.0, float(eff.intensity) * 0.35 - 0.5)))
            links.new(cur_sock, compat.comp_get_socket(gl.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(gl.outputs, "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "ADD", max(0.0, min(1.0, float(eff.intensity) * 0.35)) * eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "MIRROR":
            fl = nodes.new("CompositorNodeFlip")
            fl.name = f"ML_FX_{fx_i}_MIRROR"
            fl.location = (x_pos, 0)
            try:
                fl.axis = "Y" if (45.0 <= abs(float(eff.angle)) % 180.0 <= 135.0) else "X"
            except Exception:
                pass
            links.new(cur_sock, compat.comp_get_socket(fl.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(fl.outputs, "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "TWIRL":
            ld = nodes.new("CompositorNodeLensdist")
            ld.name = f"ML_FX_{fx_i}_TWIRL"
            ld.location = (x_pos, 0)
            compat.comp_set_input(ld, ("Distort", "Distortion"), max(-0.95, min(0.95, float(eff.amount) * 0.35)))
            links.new(cur_sock, compat.comp_get_socket(ld.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(ld.outputs, "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype == "EXTRACT_LUMA":
            lm = nodes.new("CompositorNodeLumaMatte")
            lm.name = f"ML_FX_{fx_i}_EXTRACT_LUMA"
            lm.location = (x_pos, 0)
            thr = max(0.0, min(1.0, float(eff.threshold)))
            soft = max(0.01, float(eff.softness) * 0.5)
            compat.comp_set_input(lm, ("Low", "Limit Low"), thr)
            compat.comp_set_input(lm, ("High", "Limit High"), min(1.0, thr + soft))
            links.new(cur_sock, compat.comp_get_socket(lm.inputs, "Image", fallback_index=0))
            out_s = compat.comp_get_socket(lm.outputs, "Image", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype in ("SIMPLE_CHOKER", "ROUGHEN_EDGES"):
            de = nodes.new("CompositorNodeDilateErode")
            de.name = f"ML_FX_{fx_i}_{etype}"
            de.location = (x_pos, 0)
            dist_px = int(round(-float(eff.amount) * 20.0)) if etype == "SIMPLE_CHOKER" else int(round(-float(eff.amount) * 8.0))
            try:
                de.distance = dist_px
            except Exception:
                compat.comp_set_input(de, ("Distance", "Size"), dist_px)
            links.new(cur_sock, compat.comp_get_socket(de.inputs, "Mask", fallback_index=0))
            out_s = compat.comp_get_socket(de.outputs, "Mask", fallback_index=0)
            mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
            mx.location = (x_pos + 180, 0)
            x_pos += 340

        elif etype in ("LINEAR_WIPE", "RADIAL_WIPE", "VENETIAN_BLINDS", "IRIS_WIPE", "CIRCLE_GEN"):
            comp = max(0.0, min(1.0, float(eff.amount)))
            if etype == "CIRCLE_GEN":
                ca = tuple(eff.color_a)
                mx, cur_sock = compat.comp_mix_rgba(
                    nodes, links, "MIX", max(0.0, min(1.0, float(eff.radius) * 1.5)) * eff_mix,
                    cur_sock, (ca[0], ca[1], ca[2], 1.0),
                )
                mx.name = f"ML_FX_{fx_i}_{etype}"
                mx.location = (x_pos, 0)
                x_pos += 220
            else:
                sa = nodes.new("CompositorNodeSetAlpha")
                sa.name = f"ML_FX_{fx_i}_{etype}"
                sa.location = (x_pos, 0)
                rem = max(0.0, min(1.0, (comp if eff.invert else 1.0 - comp)))
                links.new(cur_sock, compat.comp_get_socket(sa.inputs, "Image", fallback_index=0))
                compat.comp_set_input(sa, ("Alpha",), rem)
                out_s = compat.comp_get_socket(sa.outputs, "Image", fallback_index=0)
                if eff_mix < 0.999:
                    mx, cur_sock = compat.comp_mix_rgba(nodes, links, "MIX", eff_mix, cur_sock, out_s)
                    mx.location = (x_pos + 180, 0)
                    x_pos += 340
                else:
                    cur_sock = out_s
                    x_pos += 220

        elif etype in ("CHECKERBOARD", "FRACTAL_NOISE"):
            # Lightweight procedural tint/contrast pass in compositor
            ca = tuple(eff.color_a)
            mx, cur_sock = compat.comp_mix_rgba(
                nodes, links, "OVERLAY" if etype == "FRACTAL_NOISE" else "MIX",
                eff_mix * (0.35 if etype == "FRACTAL_NOISE" else 0.5),
                cur_sock,
                (ca[0], ca[1], ca[2], 1.0),
            )
            mx.name = f"ML_FX_{fx_i}_{etype}"
            mx.location = (x_pos, 0)
            x_pos += 220

    except Exception as exc:
        # Never allow one compositor effect failure to abort the chain or leave output unlinked!
        print(f"[MotionLayers] Compositor FX {etype} skipped: {exc}")
        cur_sock = prev_sock

    return cur_sock, x_pos


