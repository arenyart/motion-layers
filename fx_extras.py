# SPDX-License-Identifier: GPL-3.0-or-later
"""Geometry-level effects that a single flat shader cannot produce on its own.

Text, Shape and Solid layers are rendered with a constant colour, so effects that need to
"look at neighbouring pixels" (drop shadow, blur, outline, RGB split, glitch, warps) are built
here from real geometry instead:

* **Ghost copies** - lightweight child objects that share the layer's geometry (object-linked
  material slots) and are offset / scaled / tinted to create Drop Shadow, Outline/Stroke,
  Gaussian / Directional / Radial blur, RGB Split and Glitch RGB-tearing.
* **Geometry Nodes warps** - Wave Warp, Turbulent Displace and Digital Glitch slicing are a
  Geometry Nodes modifier driven by Scene Time, so they animate during playback & render.
* **Adjustment overlays** - Film Grain, CRT Scanlines and Vignette on an Adjustment Layer are a
  full-frame overlay card that affects every layer below it (AE adjustment-layer behaviour).
"""

import math
import zlib

import bpy
from mathutils import Matrix

from . import compat


GHOST_PREFIX = "MLG_"
GHOST_MAT_PREFIX = "ML_GhostMat_"
WARP_MOD_NAME = "ML_FX_Warp"
WARP_GROUP_PREFIX = "ML_Warp_"

WARP_EFFECTS = {"WAVE_WARP", "TURBULENT_DISPLACE", "GLITCH_DISPLACE"}
OVERLAY_EFFECTS = {"FILM_GRAIN", "SCANLINES", "VIGNETTE"}
GHOST_Z = 0.0008  # world units behind the source layer (smaller than LAYER_Z_STEP)

# uid -> list of ghost object names (cache for fast per-frame updates)
_GHOST_CACHE = {}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _is_media(layer) -> bool:
    return layer.layer_type in ("IMAGE", "VIDEO") and layer.image_ref is not None


def _active_effects(layer):
    if not getattr(layer, "effects_enabled", True):
        return []
    return [e for e in layer.effects if e.enabled]


def frame_height(scene) -> float:
    """Height of the composition frame (world units) at the 2D comp plane."""
    try:
        from . import layer_manager
        cam = layer_manager.get_comp_camera(scene)
        _w, h = layer_manager.compute_frustum_dimensions(
            cam, scene.motion_layers.comp_plane_distance,
            scene.render.resolution_x, scene.render.resolution_y,
        )
        return max(1e-4, float(h))
    except Exception:
        return 4.0


def frame_size(scene):
    try:
        from . import layer_manager
        cam = layer_manager.get_comp_camera(scene)
        return layer_manager.compute_frustum_dimensions(
            cam, scene.motion_layers.comp_plane_distance,
            scene.render.resolution_x, scene.render.resolution_y,
        )
    except Exception:
        return 7.1, 4.0


def _world_scale(layer) -> float:
    obj = layer.object_ref
    if obj is None:
        return 1.0
    try:
        s = obj.matrix_world.to_scale()
        return max(1e-4, (abs(s[0]) + abs(s[1])) * 0.5)
    except Exception:
        try:
            return max(1e-4, (abs(obj.scale[0]) + abs(obj.scale[1])) * 0.5)
        except Exception:
            return 1.0


def get_targets(layer):
    """Visible render objects of a layer (per-character objects for animated text)."""
    lt = layer.layer_type
    if lt in ("NULL", "ADJUSTMENT", "PRECOMP", "REFLECTIVE_FLOOR"):
        return []
    if lt == "TEXT":
        anim = getattr(layer, "text_animator", None)
        if anim is not None and anim.enabled and anim.preset != "NONE":
            from . import text_animators
            chars = text_animators.get_char_objects(layer)
            if chars:
                return [(c, False) for c in chars]
    out = []
    obj = layer.object_ref
    if obj is not None and obj.type in ("MESH", "FONT", "CURVE"):
        out.append((obj, False))
    stroke = getattr(layer, "stroke_object_ref", None)
    if lt == "SHAPE" and stroke is not None and stroke.type in ("MESH", "FONT", "CURVE"):
        out.append((stroke, True))
    return out


def _local_bounds(obj):
    """(width, height) of an object's local geometry."""
    try:
        if obj.type == "MESH" and len(obj.data.vertices):
            xs = [v.co.x for v in obj.data.vertices]
            ys = [v.co.y for v in obj.data.vertices]
            return max(1e-4, max(xs) - min(xs)), max(1e-4, max(ys) - min(ys))
        bb = [tuple(c) for c in obj.bound_box]
        xs = [c[0] for c in bb]
        ys = [c[1] for c in bb]
        return max(1e-4, max(xs) - min(xs)), max(1e-4, max(ys) - min(ys))
    except Exception:
        return 1.0, 1.0


def _seed(layer) -> int:
    return zlib.crc32(str(layer.uid).encode()) % 997


def glitch_state(seed: int, frame: float, amount: float, speed: float):
    """Deterministic per-frame glitch burst: (active, x_jitter -1..1, y_jitter -1..1)."""
    amt = max(0.0, float(amount))
    if amt <= 0.005:
        return False, 0.0, 0.0
    step = max(1, int(round(6.0 / max(0.1, float(speed)))))
    k = int(math.floor(float(frame) / step))
    h = zlib.crc32(f"{seed}:{k}".encode())
    r1 = (h & 0xFFFF) / 65535.0
    r2 = ((h >> 16) & 0xFFFF) / 65535.0
    h2 = zlib.crc32(f"{k}:{seed}:y".encode())
    r3 = (h2 & 0xFFFF) / 65535.0
    burst = 1.0 if r1 < min(0.95, amt * 0.75) else 0.5
    jx = (r2 * 2.0 - 1.0)
    if abs(jx) < 0.25:
        jx = 0.35 if jx >= 0.0 else -0.35
    return True, jx * burst, (r3 * 2.0 - 1.0) * burst


# ---------------------------------------------------------------------------
# Ghost materials
# ---------------------------------------------------------------------------

def _get_mat(name):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
    compat.ensure_material_nodes(mat)
    return mat


def _flat_ghost_material(scene, layer, key, color, alpha, additive=False, target=None):
    """Solid-colour ghost (shadow / outline / RGB fringe) that keeps the layer's alpha shape."""
    mat = _get_mat(f"{GHOST_MAT_PREFIX}{layer.uid}_{key}")
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()

    if _is_media(layer):
        tc = nodes.new("ShaderNodeTexCoord")
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = layer.image_ref
        tex.extension = "CLIP"
        if layer.layer_type == "VIDEO":
            try:
                tex.image_user.use_auto_refresh = True
                tex.image_user.use_cyclic = bool(layer.video_loop)
                tex.image_user.frame_start = int(layer.video_start_frame)
                tex.image_user.frame_duration = max(1, getattr(layer.image_ref, "frame_duration", 250))
            except Exception:
                pass
        links.new(tc.outputs["UV"], tex.inputs["Vector"])
        base_alpha = tex.outputs["Alpha"]
        src_rgb = tex.outputs["Color"]
    else:
        v = nodes.new("ShaderNodeValue")
        src_col = (1.0, 1.0, 1.0, 1.0)
        if layer.layer_type == "TEXT":
            src_col = tuple(layer.text_color)
        elif layer.layer_type == "SOLID":
            src_col = tuple(layer.solid_color)
        elif layer.layer_type == "SHAPE":
            src_col = tuple(layer.fill_color)
        v.outputs[0].default_value = src_col[3] if len(src_col) > 3 else 1.0
        base_alpha = v.outputs[0]
        src_rgb = None

    op = nodes.new("ShaderNodeValue")
    op.name = "ML_Opacity"
    op.outputs[0].default_value = max(0.0, min(1.0, layer.opacity / 100.0))
    op["ml_alpha_mul"] = float(alpha)

    m1 = nodes.new("ShaderNodeMath")
    m1.operation = "MULTIPLY"
    m1.use_clamp = True
    links.new(base_alpha, m1.inputs[0])
    links.new(op.outputs[0], m1.inputs[1])
    m2 = nodes.new("ShaderNodeMath")
    m2.operation = "MULTIPLY"
    m2.use_clamp = True
    links.new(m1.outputs[0], m2.inputs[0])
    m2.inputs[1].default_value = max(0.0, float(alpha))
    final_a = m2.outputs[0]

    out = nodes.new("ShaderNodeOutputMaterial")
    emit = nodes.new("ShaderNodeEmission")
    col = tuple(color)
    if additive and src_rgb is not None:
        # Tint the media colours (true channel split on images / video)
        mix = nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.inputs[0].default_value = 1.0
        links.new(src_rgb, mix.inputs[6])
        mix.inputs[7].default_value = (col[0], col[1], col[2], 1.0)
        links.new(mix.outputs[2], emit.inputs["Color"])
    else:
        emit.inputs["Color"].default_value = (col[0], col[1], col[2], 1.0)
    transp = nodes.new("ShaderNodeBsdfTransparent")

    if additive:
        links.new(final_a, emit.inputs["Strength"])
        add = nodes.new("ShaderNodeAddShader")
        links.new(transp.outputs["BSDF"], add.inputs[0])
        links.new(emit.outputs["Emission"], add.inputs[1])
        links.new(add.outputs["Shader"], out.inputs["Surface"])
    else:
        emit.inputs["Strength"].default_value = 1.0
        mix_sh = nodes.new("ShaderNodeMixShader")
        links.new(final_a, mix_sh.inputs["Fac"])
        links.new(transp.outputs["BSDF"], mix_sh.inputs[1])
        links.new(emit.outputs["Emission"], mix_sh.inputs[2])
        links.new(mix_sh.outputs["Shader"], out.inputs["Surface"])
    compat.set_material_alpha_blended(mat)
    return mat


def _copy_ghost_material(scene, layer, key, alpha, target, is_stroke):
    """Full copy of the layer's look (all colour effects) at reduced alpha (used for blurs)."""
    from . import effects_engine
    name = f"{GHOST_MAT_PREFIX}{layer.uid}_{key}{'S' if is_stroke else ''}"
    effects_engine._build_single_layer_material(
        scene, layer, name, target, is_stroke=is_stroke, alpha_mul=alpha, assign=False, ghost_pass=True,
    )
    return bpy.data.materials.get(name)


# ---------------------------------------------------------------------------
# Ghost objects
# ---------------------------------------------------------------------------

def _ghost_names(layer):
    names = _GHOST_CACHE.get(layer.uid)
    if names is None:
        prefix = f"{GHOST_PREFIX}{layer.uid}_"
        names = [o.name for o in bpy.data.objects if o.name.startswith(prefix)]
        _GHOST_CACHE[layer.uid] = names
    return names


def iter_ghosts(layer):
    for name in list(_ghost_names(layer)):
        ob = bpy.data.objects.get(name)
        if ob is not None:
            yield ob


def clear_layer_extras(layer, remove_warp: bool = True) -> None:
    """Remove every ghost object / material / warp modifier generated for this layer."""
    prefix = f"{GHOST_PREFIX}{layer.uid}_"
    for ob in [o for o in bpy.data.objects if o.name.startswith(prefix)]:
        data = ob.data
        try:
            bpy.data.objects.remove(ob, do_unlink=True)
        except Exception:
            continue
        if data is not None and getattr(data, "name", "").startswith(GHOST_PREFIX) and data.users == 0:
            try:
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
                else:
                    bpy.data.curves.remove(data)
            except Exception:
                pass
    _GHOST_CACHE[layer.uid] = []

    if remove_warp:
        for tgt, _s in get_targets(layer):
            mod = tgt.modifiers.get(WARP_MOD_NAME) if hasattr(tgt, "modifiers") else None
            if mod is not None:
                tgt.modifiers.remove(mod)
        if layer.object_ref is not None and hasattr(layer.object_ref, "modifiers"):
            mod = layer.object_ref.modifiers.get(WARP_MOD_NAME)
            if mod is not None:
                layer.object_ref.modifiers.remove(mod)
        ng = bpy.data.node_groups.get(f"{WARP_GROUP_PREFIX}{layer.uid}")
        if ng is not None and ng.users == 0:
            bpy.data.node_groups.remove(ng)

    mprefix = f"{GHOST_MAT_PREFIX}{layer.uid}_"
    for mat in [m for m in bpy.data.materials if m.name.startswith(mprefix)]:
        if mat.users == 0:
            bpy.data.materials.remove(mat)

    if layer.object_ref is not None:
        try:
            layer.object_ref.delta_location = (0.0, 0.0, 0.0)
        except Exception:
            pass


def _make_ghost(layer, target, tag, idx, mat, loc=(0.0, 0.0, 0.0), scale=(1.0, 1.0), data=None, props=None):
    name = f"{GHOST_PREFIX}{layer.uid}_{tag}{idx}"
    ob = bpy.data.objects.new(name, data if data is not None else target.data)
    colls = list(getattr(target, "users_collection", ())) or [bpy.context.scene.collection]
    for coll in colls:
        try:
            coll.objects.link(ob)
        except Exception:
            pass
    ob.parent = target
    ob.matrix_parent_inverse = Matrix.Identity(4)
    ob.location = loc
    ob.scale = (scale[0], scale[1], 1.0)
    ob.hide_select = True
    ob.hide_viewport = target.hide_viewport
    ob.hide_render = target.hide_render
    try:
        ob.visible_shadow = False
    except Exception:
        pass
    for slot in ob.material_slots:
        try:
            slot.link = "OBJECT"
            slot.material = mat
        except Exception:
            pass
    if len(ob.material_slots) == 0 and data is not None and hasattr(data, "materials"):
        data.materials.append(mat)
    ob["ml_ghost"] = tag
    for k, v in (props or {}).items():
        ob[k] = v
    _GHOST_CACHE.setdefault(layer.uid, []).append(ob.name)
    return ob


def _outline_ghost(layer, target, idx, mat, width_local):
    """Fatter copy behind the layer: curve offset for text/shapes, scale-up for cards."""
    z = -GHOST_Z * 1.5
    if target.type in ("FONT", "CURVE"):
        data = target.data.copy()
        data.name = f"{GHOST_PREFIX}{layer.uid}_OUTD{idx}"
        try:
            data.offset = float(getattr(target.data, "offset", 0.0)) + width_local
        except Exception:
            pass
        if target.type == "CURVE":
            try:
                data.extrude = max(float(data.extrude), 0.0)
            except Exception:
                pass
        return _make_ghost(layer, target, "OUT", idx, mat, loc=(0.0, 0.0, z), data=data)
    w, h = _local_bounds(target)
    return _make_ghost(layer, target, "OUT", idx, mat, loc=(0.0, 0.0, z),
                       scale=(1.0 + 2.0 * width_local / w, 1.0 + 2.0 * width_local / h))


def sync_layer_extras(scene, layer) -> None:
    """Rebuild ghost copies, GN warps and adjustment overlays for one layer."""
    clear_layer_extras(layer, remove_warp=False)

    effects = _active_effects(layer)
    if layer.layer_type == "ADJUSTMENT":
        _sync_adjustment_overlay(scene, layer, effects)
        return

    targets = get_targets(layer)
    _sync_warp(scene, layer, targets, effects)
    if not targets or not effects:
        return

    fh = frame_height(scene)
    ws = _world_scale(layer)
    to_local = 1.0 / ws
    zb = -GHOST_Z * to_local
    media = _is_media(layer)
    seed = _seed(layer)

    for ei, eff in enumerate(effects):
        et = eff.effect_type
        mix = max(0.0, min(1.0, float(eff.mix)))
        if mix <= 0.001:
            continue

        if et == "DROP_SHADOW":
            dx = float(eff.offset_x) * fh * to_local
            dy = float(eff.offset_y) * fh * to_local
            soft = max(0.0, float(eff.softness)) * 0.012 * fh * to_local
            a0 = max(0.0, float(eff.intensity)) * float(eff.color_a[3]) * mix
            ring = soft > 1e-5
            m_core = _flat_ghost_material(scene, layer, f"SHD{ei}c", eff.color_a, a0 * (0.42 if ring else 1.0))
            m_ring = _flat_ghost_material(scene, layer, f"SHD{ei}r", eff.color_a, a0 * 0.16) if ring else None
            for ti, (tgt, _is_stroke) in enumerate(targets):
                base = f"SH{ei}t{ti}_"
                _make_ghost(layer, tgt, base, 0, m_core, loc=(dx, dy, zb * 2.0))
                if ring:
                    n = 0
                    for k in range(8):
                        a = k * math.pi / 4.0
                        _make_ghost(layer, tgt, base, 1 + n, m_ring,
                                    loc=(dx + math.cos(a) * soft, dy + math.sin(a) * soft, zb * 2.0))
                        n += 1
                    for k in range(4):
                        a = k * math.pi / 2.0 + math.pi / 4.0
                        _make_ghost(layer, tgt, base, 1 + n, m_ring,
                                    loc=(dx + math.cos(a) * soft * 0.5, dy + math.sin(a) * soft * 0.5, zb * 2.0))
                        n += 1

        elif et == "STROKE_OUTLINE":
            w_local = max(0.0, float(eff.radius)) * fh * to_local
            if w_local <= 1e-6:
                continue
            col = tuple(eff.color_a)
            m = _flat_ghost_material(scene, layer, f"OUT{ei}", col, float(col[3]) * mix)
            for ti, (tgt, is_stroke) in enumerate(targets):
                if is_stroke:
                    continue
                _outline_ghost(layer, tgt, f"{ei}t{ti}", m, w_local)

        elif et in ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR") and not media:
            r = max(0.0, float(eff.radius)) * fh * to_local
            if r <= 1e-6:
                continue
            for ti, (tgt, is_stroke) in enumerate(targets):
                base = f"BL{ei}t{ti}_"
                if et == "GAUSSIAN_BLUR":
                    m = _copy_ghost_material(scene, layer, f"BLG{ei}", 0.2 * mix, tgt, is_stroke)
                    offs = [(math.cos(k * math.pi / 4.0) * r, math.sin(k * math.pi / 4.0) * r) for k in range(8)]
                    offs += [(math.cos(k * math.pi / 2.0 + math.pi / 4.0) * r * 0.5,
                              math.sin(k * math.pi / 2.0 + math.pi / 4.0) * r * 0.5) for k in range(4)]
                    for n, (ox, oy) in enumerate(offs):
                        _make_ghost(layer, tgt, base, n, m, loc=(ox, oy, zb))
                elif et == "DIRECTIONAL_BLUR":
                    m = _copy_ghost_material(scene, layer, f"BLD{ei}", 0.28 * mix, tgt, is_stroke)
                    ang = math.radians(float(eff.angle))
                    vx, vy = math.cos(ang) * r, math.sin(ang) * r
                    for n, t in enumerate((-1.0, -0.66, -0.33, 0.33, 0.66, 1.0)):
                        _make_ghost(layer, tgt, base, n, m, loc=(vx * t, vy * t, zb))
                else:
                    m = _copy_ghost_material(scene, layer, f"BLR{ei}", 0.25 * mix, tgt, is_stroke)
                    rel = max(0.0, float(eff.radius)) * 2.0
                    for n, k in enumerate((0.2, 0.4, 0.6, 0.8, 1.0)):
                        s = 1.0 + rel * k
                        _make_ghost(layer, tgt, base, n, m, loc=(0.0, 0.0, zb), scale=(s, s))

        elif et == "RGB_SPLIT" and not media:
            dx = float(eff.offset_x) * fh * to_local
            dy = float(eff.offset_y) * fh * to_local
            if abs(dx) + abs(dy) <= 1e-7:
                continue
            m_r = _flat_ghost_material(scene, layer, f"RGB{ei}r", (1.0, 0.05, 0.1, 1.0), 0.9 * mix, additive=True)
            m_b = _flat_ghost_material(scene, layer, f"RGB{ei}b", (0.0, 0.45, 1.0, 1.0), 0.9 * mix, additive=True)
            for ti, (tgt, _s) in enumerate(targets):
                _make_ghost(layer, tgt, f"RG{ei}t{ti}_", 0, m_r, loc=(dx, dy, zb))
                _make_ghost(layer, tgt, f"RG{ei}t{ti}_", 1, m_b, loc=(-dx, -dy, zb))

        elif et == "GLITCH_DISPLACE":
            amp = max(0.0, float(eff.amount)) * 0.035 * fh * to_local
            if amp <= 1e-7:
                continue
            m_r = _flat_ghost_material(scene, layer, f"GLT{ei}r", (1.0, 0.0, 0.25, 1.0), 0.85 * mix, additive=True)
            m_b = _flat_ghost_material(scene, layer, f"GLT{ei}b", (0.0, 0.9, 1.0, 1.0), 0.85 * mix, additive=True)
            props = {"ml_glitch_amp": amp, "ml_glitch_amount": float(eff.amount),
                     "ml_glitch_speed": float(eff.speed), "ml_glitch_seed": seed + ei, "ml_glitch_z": zb}
            for ti, (tgt, _s) in enumerate(targets):
                g1 = _make_ghost(layer, tgt, f"GL{ei}t{ti}_", 0, m_r, loc=(0.0, 0.0, zb), props=dict(props, ml_glitch_dir=1.0))
                g2 = _make_ghost(layer, tgt, f"GL{ei}t{ti}_", 1, m_b, loc=(0.0, 0.0, zb), props=dict(props, ml_glitch_dir=-1.0))
                for g in (g1, g2):
                    g.hide_viewport = True
                    g.hide_render = True

    # Ghosts follow the same GN warp as their source geometry
    ng = bpy.data.node_groups.get(f"{WARP_GROUP_PREFIX}{layer.uid}")
    if ng is not None and any(e.effect_type in WARP_EFFECTS for e in effects) and not media:
        for g in iter_ghosts(layer):
            if g.modifiers.get(WARP_MOD_NAME) is None and g.type in ("MESH", "FONT", "CURVE"):
                mod = g.modifiers.new(WARP_MOD_NAME, "NODES")
                mod.node_group = ng

    update_frame(scene, layer, scene.frame_current)


# ---------------------------------------------------------------------------
# Geometry Nodes warp (Wave Warp / Turbulent Displace / Glitch slicing)
# ---------------------------------------------------------------------------

def _gn_math(ng, op, a=None, b=None):
    n = ng.nodes.new("ShaderNodeMath")
    n.operation = op
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = float(v)
        else:
            ng.links.new(v, n.inputs[i])
    return n.outputs[0]


def _build_warp_group(layer, effects, subdivide: bool):
    name = f"{WARP_GROUP_PREFIX}{layer.uid}"
    ng = bpy.data.node_groups.get(name)
    if ng is None:
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    nodes, links = ng.nodes, ng.links
    nodes.clear()
    gi = nodes.new("NodeGroupInput")
    go = nodes.new("NodeGroupOutput")
    geo = gi.outputs[0]

    if subdivide:
        sub = nodes.new("GeometryNodeSubdivideMesh")
        sub.inputs["Level"].default_value = 5
        links.new(geo, sub.inputs["Mesh"])
        geo = sub.outputs["Mesh"]

    bbox = nodes.new("GeometryNodeBoundBox")
    links.new(geo, bbox.inputs["Geometry"])
    bmin = nodes.new("ShaderNodeSeparateXYZ")
    bmax = nodes.new("ShaderNodeSeparateXYZ")
    links.new(bbox.outputs["Min"], bmin.inputs[0])
    links.new(bbox.outputs["Max"], bmax.inputs[0])
    height = _gn_math(ng, "MAXIMUM", _gn_math(ng, "SUBTRACT", bmax.outputs["Y"], bmin.outputs["Y"]), 1e-4)
    width = _gn_math(ng, "MAXIMUM", _gn_math(ng, "SUBTRACT", bmax.outputs["X"], bmin.outputs["X"]), 1e-4)
    size = _gn_math(ng, "MAXIMUM", height, _gn_math(ng, "MULTIPLY", width, 0.25))

    time = nodes.new("GeometryNodeInputSceneTime")
    frame = time.outputs["Frame"]
    seed = float(_seed(layer))

    for eff in effects:
        et = eff.effect_type
        if et not in WARP_EFFECTS:
            continue
        amount = float(eff.amount) * max(0.0, min(1.0, float(eff.mix)))
        pos = nodes.new("GeometryNodeInputPosition")
        sep = nodes.new("ShaderNodeSeparateXYZ")
        links.new(pos.outputs[0], sep.inputs[0])
        ny = _gn_math(ng, "DIVIDE", _gn_math(ng, "SUBTRACT", sep.outputs["Y"], bmin.outputs["Y"]), height)
        comb = nodes.new("ShaderNodeCombineXYZ")

        if et == "WAVE_WARP":
            arg = _gn_math(ng, "ADD",
                           _gn_math(ng, "MULTIPLY", ny, max(0.1, float(eff.scale)) * math.tau),
                           _gn_math(ng, "MULTIPLY", frame, float(eff.speed) * 0.15))
            dx = _gn_math(ng, "MULTIPLY", _gn_math(ng, "SINE", arg), _gn_math(ng, "MULTIPLY", size, amount * 0.08))
            links.new(dx, comb.inputs["X"])

        elif et == "TURBULENT_DISPLACE":
            noise = nodes.new("ShaderNodeTexNoise")
            noise.noise_dimensions = "4D"
            noise.inputs["Scale"].default_value = max(0.1, float(eff.scale))
            noise.inputs["Detail"].default_value = 3.0
            scaled = nodes.new("ShaderNodeVectorMath")
            scaled.operation = "DIVIDE"
            links.new(pos.outputs[0], scaled.inputs[0])
            cvec = nodes.new("ShaderNodeCombineXYZ")
            for ax in ("X", "Y", "Z"):
                links.new(size, cvec.inputs[ax])
            links.new(cvec.outputs[0], scaled.inputs[1])
            links.new(scaled.outputs[0], noise.inputs["Vector"])
            links.new(_gn_math(ng, "MULTIPLY", frame, max(0.0, float(eff.speed)) * 0.02), noise.inputs["W"])
            nsep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(noise.outputs["Color"], nsep.inputs[0])
            amp = _gn_math(ng, "MULTIPLY", size, amount * 0.18)
            links.new(_gn_math(ng, "MULTIPLY", _gn_math(ng, "SUBTRACT", nsep.outputs["X"], 0.5), amp), comb.inputs["X"])
            links.new(_gn_math(ng, "MULTIPLY", _gn_math(ng, "SUBTRACT", nsep.outputs["Y"], 0.5), amp), comb.inputs["Y"])

        else:  # GLITCH_DISPLACE: horizontal band tearing in bursts
            bands = max(2.0, float(eff.scale))
            step = max(1.0, round(6.0 / max(0.1, float(eff.speed))))
            band = _gn_math(ng, "FLOOR", _gn_math(ng, "MULTIPLY", ny, bands))
            tstep = _gn_math(ng, "FLOOR", _gn_math(ng, "DIVIDE", frame, step))
            wn = nodes.new("ShaderNodeTexWhiteNoise")
            wn.noise_dimensions = "3D"
            v = nodes.new("ShaderNodeCombineXYZ")
            links.new(band, v.inputs["X"])
            links.new(tstep, v.inputs["Y"])
            v.inputs["Z"].default_value = seed
            links.new(v.outputs[0], wn.inputs["Vector"])
            gate_n = nodes.new("ShaderNodeTexWhiteNoise")
            gate_n.noise_dimensions = "3D"
            gv = nodes.new("ShaderNodeCombineXYZ")
            links.new(tstep, gv.inputs["X"])
            gv.inputs["Y"].default_value = seed
            gv.inputs["Z"].default_value = 7.0
            links.new(gv.outputs[0], gate_n.inputs["Vector"])
            gate_raw = _gn_math(ng, "LESS_THAN", gate_n.outputs["Value"], min(0.95, max(0.0, amount) * 0.75))
            gate = _gn_math(ng, "ADD", 0.5, _gn_math(ng, "MULTIPLY", gate_raw, 0.5))
            shift = _gn_math(ng, "SUBTRACT", wn.outputs["Value"], 0.5)
            sel = _gn_math(ng, "GREATER_THAN", _gn_math(ng, "ABSOLUTE", shift), 0.18)
            dx = _gn_math(ng, "MULTIPLY", _gn_math(ng, "MULTIPLY", shift, _gn_math(ng, "MULTIPLY", size, amount * 0.35)),
                          _gn_math(ng, "MULTIPLY", gate, sel))
            links.new(dx, comb.inputs["X"])

        sp = nodes.new("GeometryNodeSetPosition")
        links.new(geo, sp.inputs["Geometry"])
        links.new(comb.outputs[0], sp.inputs["Offset"])
        geo = sp.outputs["Geometry"]

    links.new(geo, go.inputs[0])
    return ng


def _sync_warp(scene, layer, targets, effects) -> None:
    warp = [e for e in effects if e.effect_type in WARP_EFFECTS] if not _is_media(layer) else []
    all_objs = [t for t, _s in targets]
    if layer.object_ref is not None and layer.object_ref not in all_objs and hasattr(layer.object_ref, "modifiers"):
        all_objs.append(layer.object_ref)
    if not warp:
        for ob in all_objs:
            mod = ob.modifiers.get(WARP_MOD_NAME)
            if mod is not None:
                ob.modifiers.remove(mod)
        ng = bpy.data.node_groups.get(f"{WARP_GROUP_PREFIX}{layer.uid}")
        if ng is not None and ng.users == 0:
            bpy.data.node_groups.remove(ng)
        return
    subdivide = any(t.type == "MESH" for t, _s in targets)
    try:
        ng = _build_warp_group(layer, effects, subdivide)
    except Exception as exc:  # pragma: no cover - defensive (node API drift)
        print(f"[MotionLayers] Warp build failed: {exc}")
        return
    for tgt, _s in targets:
        mod = tgt.modifiers.get(WARP_MOD_NAME)
        if mod is None:
            mod = tgt.modifiers.new(WARP_MOD_NAME, "NODES")
        mod.node_group = ng


# ---------------------------------------------------------------------------
# Film overlay maths (shared by per-layer shaders and Adjustment overlays)
# ---------------------------------------------------------------------------

def build_film_factors(nodes, links, coord, time_sock, effects, res_x, res_y, aspect=1.0):
    """Return (multiply_socket_or_None, add_socket_or_None) scalar sockets for grain/scanlines/vignette.

    ``coord`` is a 0..1 frame-space vector socket (Window coords or overlay UV).
    """
    def math_node(op, a=None, b=None, clamp=False):
        n = nodes.new("ShaderNodeMath")
        n.operation = op
        n.use_clamp = clamp
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = float(v)
            else:
                links.new(v, n.inputs[i])
        return n.outputs[0]

    mul = None
    add = None
    sep = nodes.new("ShaderNodeSeparateXYZ")
    links.new(coord, sep.inputs[0])

    def mul_in(v):
        nonlocal mul
        mul = v if mul is None else math_node("MULTIPLY", mul, v)

    def add_in(v):
        nonlocal add
        add = v if add is None else math_node("ADD", add, v)

    for eff in effects:
        et = eff.effect_type
        mix = max(0.0, min(1.0, float(eff.mix)))
        amt = max(0.0, float(eff.amount)) * mix
        if et == "SCANLINES":
            spacing = max(1.0, float(eff.scale))
            lines = max(2.0, float(res_y) / (spacing * 2.0))
            roll = math_node("MULTIPLY", time_sock, float(eff.speed) * 0.002)
            y = math_node("ADD", sep.outputs["Y"], roll)
            s = math_node("SINE", math_node("MULTIPLY", y, lines * math.tau))
            # Crisp CRT bar profile (slightly sharpened sine wave)
            bar = math_node("ADD", math_node("MULTIPLY", s, 0.75), 0.5, clamp=True)
            dark = math_node("MULTIPLY", bar, min(0.95, amt))
            m = math_node("SUBTRACT", 1.0, dark, clamp=True)
            if float(eff.speed) > 0.0:
                fl = math_node("SINE", math_node("MULTIPLY", time_sock, float(eff.speed) * 2.7))
                flick = math_node("SUBTRACT", 1.0, math_node("MULTIPLY", math_node("ADD", fl, 1.0), 0.04 * amt))
                m = math_node("MULTIPLY", m, flick)
            mul_in(m)
        elif et == "FILM_GRAIN":
            # Scale grain cell size cleanly so EEVEE TAA never smears out sub-pixel noise
            size = max(0.5, float(eff.scale))
            cell_px = max(1.6, size * 2.2)
            px = nodes.new("ShaderNodeCombineXYZ")
            links.new(math_node("FLOOR", math_node("MULTIPLY", sep.outputs["X"], float(res_x) / cell_px)), px.inputs["X"])
            links.new(math_node("FLOOR", math_node("MULTIPLY", sep.outputs["Y"], float(res_y) / cell_px)), px.inputs["Y"])
            t_step = math_node("FLOOR", math_node("MULTIPLY", time_sock, max(0.05, float(eff.speed))))
            wn1 = nodes.new("ShaderNodeTexWhiteNoise")
            wn1.noise_dimensions = "4D"
            links.new(px.outputs[0], wn1.inputs["Vector"])
            links.new(t_step, wn1.inputs["W"])
            # Second uncorrelated sample gives natural bell-shaped silver-halide grain (zero brightness shift!)
            wn2 = nodes.new("ShaderNodeTexWhiteNoise")
            wn2.noise_dimensions = "4D"
            px2 = nodes.new("ShaderNodeCombineXYZ")
            links.new(math_node("ADD", math_node("FLOOR", math_node("MULTIPLY", sep.outputs["X"], float(res_x) / cell_px)), 137.0), px2.inputs["X"])
            links.new(math_node("ADD", math_node("FLOOR", math_node("MULTIPLY", sep.outputs["Y"], float(res_y) / cell_px)), 293.0), px2.inputs["Y"])
            links.new(px2.outputs[0], wn2.inputs["Vector"])
            links.new(math_node("ADD", t_step, 19.0), wn2.inputs["W"])
            tri = math_node("SUBTRACT", math_node("ADD", wn1.outputs["Value"], wn2.outputs["Value"]), 1.0)
            g = math_node("MULTIPLY", tri, amt * 0.42)
            add_in(g)
        elif et == "VIGNETTE":
            cx = math_node("MULTIPLY", math_node("SUBTRACT", sep.outputs["X"], 0.5), aspect)
            cy = math_node("SUBTRACT", sep.outputs["Y"], 0.5)
            d = math_node("SQRT", math_node("ADD", math_node("MULTIPLY", cx, cx), math_node("MULTIPLY", cy, cy)))
            # Larger eff.amount tightens the vignette inward (matching Adjustment Layer Vignette!)
            amt_v = max(0.0, min(1.5, float(eff.amount)))
            soft_v = max(0.0, min(1.0, float(eff.softness)))
            inner = max(0.04, 0.52 - amt_v * 0.36 - soft_v * 0.14)
            outer = inner + max(0.06, 0.10 + soft_v * 0.36)
            mr = nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = inner
            mr.inputs["From Max"].default_value = outer
            mr.inputs["To Min"].default_value = 1.0
            mr.inputs["To Max"].default_value = max(0.0, 1.0 - min(1.0, float(eff.intensity) * mix))
            links.new(d, mr.inputs["Value"])
            mul_in(mr.outputs["Result"])
    return mul, add


def _sync_adjustment_overlay(scene, layer, effects) -> None:
    """Adjustment Layer Film Grain, Scanlines, and Vignette now run strictly in stack order inside Blender Compositor."""
    return


# ---------------------------------------------------------------------------
# Per-frame updates (visibility mirroring, glitch bursts, overlay time)
# ---------------------------------------------------------------------------

def _layer_is_shown(scene, layer, frame) -> bool:
    ml = scene.motion_layers
    any_solo = any(l.solo for l in ml.layers)
    return bool(layer.visible and layer.in_frame <= frame <= layer.out_frame and (not any_solo or layer.solo))


def update_frame(scene, layer, frame) -> None:
    names = _ghost_names(layer)
    glitch_main = None
    if names:
        shown = None
        for ob in iter_ghosts(layer):
            if ob.get("ml_adjustment_overlay"):
                if shown is None:
                    shown = _layer_is_shown(scene, layer, frame)
                ob.hide_viewport = not shown
                ob.hide_render = not shown
                mat = ob.active_material
                if mat is not None and mat.node_tree is not None:
                    tn = mat.node_tree.nodes.get("ML_Time")
                    if tn is not None:
                        tn.outputs[0].default_value = float(frame)
                    on = mat.node_tree.nodes.get("ML_Opacity")
                    if on is not None:
                        on.outputs[0].default_value = max(0.0, min(1.0, layer.opacity / 100.0))
                continue
            parent = ob.parent
            hidden = parent.hide_viewport if parent is not None else False
            hidden_r = parent.hide_render if parent is not None else False
            if "ml_glitch_dir" in ob:
                active, jx, jy = glitch_state(int(ob["ml_glitch_seed"]), frame,
                                              float(ob["ml_glitch_amount"]), float(ob["ml_glitch_speed"]))
                amp = float(ob["ml_glitch_amp"])
                d = float(ob["ml_glitch_dir"])
                ob.location = (d * amp * (0.35 + 0.65 * abs(jx)), d * amp * 0.12 * jy, float(ob.get("ml_glitch_z", 0.0)))
                hidden = hidden or not active
                hidden_r = hidden_r or not active
                glitch_main = (active, jx, jy, amp)
            ob.hide_viewport = hidden
            ob.hide_render = hidden_r

    # Whole-layer jitter during glitch bursts (uses delta transform, never touches keyframes)
    obj = layer.object_ref
    if obj is not None and layer.layer_type not in ("ADJUSTMENT", "NULL", "PRECOMP"):
        try:
            if glitch_main is not None and glitch_main[0]:
                _a, jx, jy, amp = glitch_main
                obj.delta_location = (jx * amp * 0.45, jy * amp * 0.1, 0.0)
            elif tuple(obj.delta_location) != (0.0, 0.0, 0.0):
                obj.delta_location = (0.0, 0.0, 0.0)
        except Exception:
            pass

    # Opacity uniform on ghost materials
    prefix = f"{GHOST_MAT_PREFIX}{layer.uid}_"
    op_val = max(0.0, min(1.0, float(layer.opacity) / 100.0))
    for ob in iter_ghosts(layer):
        mat = ob.active_material
        if mat is None or not mat.name.startswith(prefix) or mat.node_tree is None:
            continue
        on = mat.node_tree.nodes.get("ML_Opacity")
        if on is not None and abs(on.outputs[0].default_value - op_val) > 1e-6:
            on.outputs[0].default_value = op_val
        tn = mat.node_tree.nodes.get("ML_Time")
        if tn is not None:
            tn.outputs[0].default_value = float(frame)


# ---------------------------------------------------------------------------
# Animated effect parameters (keyframed Amount, Offset, Colour...)
# ---------------------------------------------------------------------------

_SIG_FIELDS = ("effect_type", "enabled", "intensity", "radius", "amount", "threshold", "angle", "scale",
               "speed", "softness", "offset_x", "offset_y", "mix", "mode", "invert")
_LAST_SIG = {}


def effects_signature(layer):
    sig = [bool(getattr(layer, "effects_enabled", True))]
    for e in layer.effects:
        for f in _SIG_FIELDS:
            v = getattr(e, f, None)
            sig.append(round(v, 5) if isinstance(v, float) else v)
        for c in ("color_a", "color_b", "color_c", "color_d"):
            sig.append(tuple(round(x, 4) for x in getattr(e, c, ())))
    return tuple(sig)


def remember_signature(layer) -> None:
    try:
        _LAST_SIG[layer.uid] = effects_signature(layer)
    except Exception:
        pass


def effects_changed(layer) -> bool:
    """True when keyframed effect parameters moved since the last shader build."""
    if len(layer.effects) == 0 and layer.uid not in _LAST_SIG:
        return False
    try:
        sig = effects_signature(layer)
    except Exception:
        return False
    prev = _LAST_SIG.get(layer.uid)
    if prev is None:
        _LAST_SIG[layer.uid] = sig
        return False
    return prev != sig
