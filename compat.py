# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-version Blender API compatibility layer (Blender 4.2 LTS – 5.3+).

Abstracts every breaking change introduced between Blender 4.2, 4.4/4.5, and 5.0–5.3:
  - Slotted Actions / Channelbag F-Curve access (legacy action.fcurves removed in 5.0)
  - EEVEE render engine identifier ('BLENDER_EEVEE_NEXT' in 4.2–4.5 vs 'BLENDER_EEVEE' in 5.0+)
  - Scene compositor tree ('scene.node_tree' in 4.x vs 'scene.compositing_node_group' in 5.0+)
  - Material use_nodes deprecation and EEVEE surface_render_method ('BLENDED'/'DITHERED')
  - Safe GPU shader lookups across OpenGL and Vulkan backends (no bgl usage)
  - Safe ShaderNodeMix RGBA socket resolution
"""

import bpy


BLENDER_VERSION = getattr(bpy.app, "version", (4, 2, 0))


def is_blender_5_or_newer() -> bool:
    return BLENDER_VERSION >= (5, 0, 0)


# ---------------------------------------------------------------------------
# Render Engine (EEVEE Next vs EEVEE)
# ---------------------------------------------------------------------------

def get_eevee_engine_id() -> str:
    """Return the valid EEVEE engine identifier for the running Blender build."""
    try:
        enum_items = bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items
        valid_ids = {item.identifier for item in enum_items}
        if "BLENDER_EEVEE" in valid_ids:
            return "BLENDER_EEVEE"
        if "BLENDER_EEVEE_NEXT" in valid_ids:
            return "BLENDER_EEVEE_NEXT"
    except Exception:
        pass
    return "BLENDER_EEVEE" if is_blender_5_or_newer() else "BLENDER_EEVEE_NEXT"


def set_eevee_engine(scene: bpy.types.Scene) -> None:
    scene.render.engine = get_eevee_engine_id()


# ---------------------------------------------------------------------------
# Materials & Node Trees
# ---------------------------------------------------------------------------

def ensure_material_nodes(mat: bpy.types.Material) -> bpy.types.NodeTree:
    """Enable nodes on a material safely across Blender 4.2–5.3+."""
    if hasattr(mat, "use_nodes"):
        try:
            if not mat.use_nodes:
                mat.use_nodes = True
        except Exception:
            pass
    return mat.node_tree


def set_material_alpha_blended(mat: bpy.types.Material) -> None:
    """Configure alpha blending cleanly for EEVEE (4.2+ surface_render_method & legacy fallback)."""
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    elif hasattr(mat, "blend_method"):
        mat.blend_method = "BLEND"
    if hasattr(mat, "use_backface_culling"):
        mat.use_backface_culling = False


def set_material_opaque_dithered(mat: bpy.types.Material) -> None:
    """Configure dithered/depth-sorted rendering for crisp 3D occlusion edges."""
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "DITHERED"
    elif hasattr(mat, "blend_method"):
        mat.blend_method = "HASHED"


def mix_rgba_node(nodes, links, blend_type: str = "MIX", factor=1.0, color_a=None, color_b=None, clamp_result: bool = False):
    """Create a ShaderNodeMix in RGBA mode with safe socket lookup across versions."""
    node = nodes.new("ShaderNodeMix")
    node.data_type = "RGBA"
    node.blend_type = blend_type
    node.clamp_factor = True
    node.clamp_result = clamp_result

    # In Blender 4.x and 5.x, RGBA sockets on ShaderNodeMix are:
    # inputs[0] = Factor, inputs[6] = A (Color), inputs[7] = B (Color), outputs[2] = Result (Color)
    fac_in = node.inputs[0]
    a_in = node.inputs[6] if len(node.inputs) > 6 else node.inputs["A"]
    b_in = node.inputs[7] if len(node.inputs) > 7 else node.inputs["B"]
    out = node.outputs[2] if len(node.outputs) > 2 else node.outputs["Result"]

    if isinstance(factor, (int, float)):
        fac_in.default_value = float(factor)
    elif factor is not None:
        links.new(factor, fac_in)

    if isinstance(color_a, (tuple, list)):
        a_in.default_value = tuple(color_a)
    elif color_a is not None:
        links.new(color_a, a_in)

    if isinstance(color_b, (tuple, list)):
        b_in.default_value = tuple(color_b)
    elif color_b is not None:
        links.new(color_b, b_in)

    return node, out


# ---------------------------------------------------------------------------
# Compositor Tree (4.x scene.node_tree vs 5.0+ scene.compositing_node_group)
# ---------------------------------------------------------------------------

def get_or_create_compositor_tree(scene: bpy.types.Scene):
    """Return the active compositor node tree on both Blender 4.x and 5.x."""
    if hasattr(scene, "compositing_node_group"):
        tree = scene.compositing_node_group
        if tree is None:
            tree = bpy.data.node_groups.new(f"ML_Compositor_{scene.name}", "CompositorNodeTree")
            scene.compositing_node_group = tree
        # Blender 5.0+ CompositorNodeTree uses NodeGroupOutput which requires an interface Output socket
        if hasattr(tree, "interface"):
            has_out = any(
                getattr(item, "in_out", "") == "OUTPUT"
                for item in getattr(tree.interface, "items_tree", ())
            )
            if not has_out:
                try:
                    tree.interface.new_socket(
                        name="Image",
                        in_out="OUTPUT",
                        socket_type="NodeSocketColor",
                    )
                except Exception:
                    pass
        if hasattr(scene.render, "use_compositing"):
            scene.render.use_compositing = True
        return tree

    # Blender 4.2 – 4.5
    if hasattr(scene, "use_nodes") and not scene.use_nodes:
        scene.use_nodes = True
    return getattr(scene, "node_tree", None)


def comp_new_node(nodes, *bl_idnames: str):
    """Create the first supported compositor node type across Blender 4.2–5.3+."""
    last_err = None
    for bl_id in bl_idnames:
        try:
            return nodes.new(bl_id)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"None of compositor node types {bl_idnames} are supported: {last_err}")


def comp_get_socket(sockets, *names: str, socket_type: str | None = None, fallback_index: int | None = 0):
    """Resolve an enabled node input/output socket safely by candidate name/identifier (and optional type)."""
    # 1. Exact enabled match with optional socket_type (critical for ShaderNodeMix where multiple sockets share 'A'/'B')
    if socket_type is not None:
        for nm in names:
            for s in sockets:
                if not getattr(s, "enabled", True):
                    continue
                if getattr(s, "type", None) != socket_type:
                    continue
                if getattr(s, "name", None) == nm or getattr(s, "identifier", None) == nm:
                    return s

    # 2. First enabled match by name or identifier
    for nm in names:
        for s in sockets:
            if not getattr(s, "enabled", True):
                continue
            if getattr(s, "name", None) == nm or getattr(s, "identifier", None) == nm:
                return s

    # 3. Direct collection lookup (handles mock/simple socket dicts)
    for nm in names:
        try:
            if nm in sockets:
                return sockets[nm]
        except Exception:
            pass

    # 4. Safe fallback by index
    if fallback_index is not None and len(sockets) > fallback_index:
        return sockets[fallback_index]
    return sockets[0] if len(sockets) > 0 else None


def _coerce_socket_value(sock, value):
    """Coerce a scalar/vector/enum value cleanly for a Blender node socket."""
    # Enum / Menu socket matching (Blender 5.0+ menu inputs use display labels like 'Fog Glow', 'Render Size')
    candidates = value if isinstance(value, (tuple, list)) and value and isinstance(value[0], str) else (
        (value,) if isinstance(value, str) else None
    )
    if candidates is not None:
        enum_items = None
        try:
            prop = sock.bl_rna.properties.get("default_value")
            if prop is not None and hasattr(prop, "enum_items"):
                enum_items = list(prop.enum_items)
        except Exception:
            enum_items = None
        if enum_items:
            for cand in candidates:
                cl = cand.lower().replace("_", " ").strip()
                for item in enum_items:
                    if item.identifier == cand or item.name == cand:
                        return item.identifier
                for item in enum_items:
                    if item.identifier.lower().replace("_", " ") == cl or item.name.lower().replace("_", " ") == cl:
                        return item.identifier
        return candidates[0]

    # Vector length adjustment (2D vs 3D vs 4D)
    if isinstance(value, (tuple, list)):
        try:
            cur = sock.default_value
            if hasattr(cur, "__len__"):
                n = len(cur)
                vals = list(value)
                if len(vals) < n:
                    vals.extend([1.0 if n == 4 else 0.0] * (n - len(vals)))
                elif len(vals) > n:
                    vals = vals[:n]
                return tuple(vals)
        except Exception:
            pass
    return value


def comp_set_input(node, names, value, attr_fallback: str | None = None) -> bool:
    """Set a compositor node option via input socket (Blender 5.0+ / 4.5) or attribute fallback (4.2–4.4).

    Never uses Node.width / Node.height UI box properties unless explicitly requested on 4.x when no socket exists.
    """
    if isinstance(names, str):
        names = (names,)

    # 1. Try input socket first (standard in Blender 4.5 / 5.0+)
    sock = comp_get_socket(node.inputs, *names, fallback_index=None)
    if sock is not None:
        # Handle tuple of string candidates (try each cleanly if RNA enum inspection isn't available)
        if isinstance(value, (tuple, list)) and value and isinstance(value[0], str):
            coerced = _coerce_socket_value(sock, value)
            tried = [coerced] + [c for c in value if c != coerced]
            for cand in tried:
                try:
                    sock.default_value = cand
                    return True
                except Exception:
                    continue
        else:
            try:
                sock.default_value = _coerce_socket_value(sock, value)
                return True
            except Exception:
                pass

    # 2. Attribute fallback (Blender 4.2–4.4)
    if attr_fallback and hasattr(node, attr_fallback):
        candidates = value if isinstance(value, (tuple, list)) and value and isinstance(value[0], str) else (value,)
        for cand in candidates:
            try:
                setattr(node, attr_fallback, cand)
                return True
            except Exception:
                continue
    return False


def comp_mix_rgba(nodes, links, blend_type: str = "MIX", factor=1.0, color_a=None, color_b=None, clamp_result: bool = False):
    """Create a color Mix node inside CompositorNodeTree across Blender 4.2–5.3+.

    Blender 5.0 removed CompositorNodeMixRGB in favor of ShaderNodeMix (data_type='RGBA').
    """
    order = ("ShaderNodeMix", "CompositorNodeMixRGB") if is_blender_5_or_newer() else ("CompositorNodeMixRGB", "ShaderNodeMix")
    node = comp_new_node(nodes, *order)

    if getattr(node, "bl_idname", "") == "ShaderNodeMix" or hasattr(node, "data_type"):
        node.data_type = "RGBA"
        node.blend_type = blend_type
        if hasattr(node, "clamp_factor"):
            node.clamp_factor = True
        if hasattr(node, "clamp_result"):
            node.clamp_result = clamp_result
        fac_in = comp_get_socket(node.inputs, "Factor", "Fac", fallback_index=0)
        a_in = comp_get_socket(node.inputs, "A", socket_type="RGBA", fallback_index=6 if len(node.inputs) > 6 else 1)
        b_in = comp_get_socket(node.inputs, "B", socket_type="RGBA", fallback_index=7 if len(node.inputs) > 7 else 2)
        out = comp_get_socket(node.outputs, "Result", "Color", "Image", socket_type="RGBA", fallback_index=2 if len(node.outputs) > 2 else 0)
    else:
        node.blend_type = blend_type
        if hasattr(node, "use_clamp"):
            node.use_clamp = clamp_result
        fac_in = node.inputs[0]
        a_in = node.inputs[1]
        b_in = node.inputs[2]
        out = comp_get_socket(node.outputs, "Image", "Color", fallback_index=0)

    if isinstance(factor, (int, float)):
        fac_in.default_value = float(factor)
    elif factor is not None:
        links.new(factor, fac_in)

    if isinstance(color_a, (tuple, list)):
        a_in.default_value = tuple(color_a)
    elif color_a is not None:
        links.new(color_a, a_in)

    if isinstance(color_b, (tuple, list)):
        b_in.default_value = tuple(color_b)
    elif color_b is not None:
        links.new(color_b, b_in)

    return node, out


def comp_color_ramp(nodes):
    """Create a Color Ramp node inside CompositorNodeTree (ShaderNodeValToRGB on 5.0+, CompositorNodeValToRGB on 4.x)."""
    order = ("ShaderNodeValToRGB", "CompositorNodeValToRGB") if is_blender_5_or_newer() else ("CompositorNodeValToRGB", "ShaderNodeValToRGB")
    ramp = comp_new_node(nodes, *order)
    fac_in = comp_get_socket(ramp.inputs, "Fac", "Factor", fallback_index=0)
    out = comp_get_socket(ramp.outputs, "Color", "Image", fallback_index=0)
    return ramp, fac_in, out


def comp_rgb(nodes, rgba):
    """Create a constant RGB color node inside CompositorNodeTree (ShaderNodeRGB on 5.0+, CompositorNodeRGB on 4.x)."""
    order = ("ShaderNodeRGB", "CompositorNodeRGB") if is_blender_5_or_newer() else ("CompositorNodeRGB", "ShaderNodeRGB")
    node = comp_new_node(nodes, *order)
    c = tuple(rgba)
    node.outputs[0].default_value = (c[0], c[1], c[2], 1.0)
    return node, node.outputs[0]



# ---------------------------------------------------------------------------
# Slotted Actions & F-Curves (4.2 vs 4.4/4.5 vs 5.0+)
# ---------------------------------------------------------------------------

def get_action_fcurves(id_data):
    """Return the F-Curve collection for an animated Blender ID (Object, Scene, Material, etc.).

    Works seamlessly with:
      - Blender 5.0+ Slotted Actions (anim_utils.action_get_channelbag_for_slot / action.layers)
      - Blender 4.4–4.5 hybrid slotted actions
      - Blender 4.2–4.3 flat action.fcurves
    """
    anim_data = getattr(id_data, "animation_data", None)
    if anim_data is None or anim_data.action is None:
        return []

    action = anim_data.action

    # 1. Preferred Blender 4.4+ / 5.0+ slotted channelbag path
    slot = getattr(anim_data, "action_slot", None)
    if slot is not None:
        try:
            from bpy_extras import anim_utils
            if hasattr(anim_utils, "action_get_channelbag_for_slot"):
                cbag = anim_utils.action_get_channelbag_for_slot(action, slot)
                if cbag is not None:
                    return cbag.fcurves
        except Exception:
            pass

        # Fallback manual traversal of action.layers -> strips -> channelbags
        layers = getattr(action, "layers", None)
        if layers:
            for layer in layers:
                for strip in getattr(layer, "strips", ()):
                    if hasattr(strip, "channelbag"):
                        cbag = strip.channelbag(slot)
                        if cbag is not None:
                            return cbag.fcurves
                    for cbag in getattr(strip, "channelbags", ()):
                        if getattr(cbag, "slot_handle", None) == getattr(slot, "handle", None):
                            return cbag.fcurves

    # 2. Legacy flat action.fcurves (Blender 4.2–4.5)
    if hasattr(action, "fcurves"):
        return action.fcurves

    # 3. Last resort: collect from first available channelbag in 5.0+
    layers = getattr(action, "layers", None)
    if layers:
        for layer in layers:
            for strip in getattr(layer, "strips", ()):
                cbags = getattr(strip, "channelbags", ())
                if cbags:
                    return cbags[0].fcurves

    return []


def ensure_action_fcurves(id_data):
    """Ensure an ID has animation_data, an Action, and a bound slot/channelbag, returning its fcurves."""
    if id_data.animation_data is None:
        id_data.animation_data_create()
    anim_data = id_data.animation_data

    if anim_data.action is None:
        anim_data.action = bpy.data.actions.new(name=f"{id_data.name}_Action")

    action = anim_data.action

    # Blender 4.4+ / 5.0+ slotted actions
    if hasattr(action, "slots") and hasattr(anim_data, "action_slot"):
        if anim_data.action_slot is None:
            id_type = getattr(id_data, "id_type", "OBJECT")
            try:
                slot = action.slots.new(id_type=id_type, name=id_data.name)
            except TypeError:
                slot = action.slots.new(id_data.name)
            anim_data.action_slot = slot

        try:
            from bpy_extras import anim_utils
            if hasattr(anim_utils, "action_ensure_channelbag_for_slot"):
                cbag = anim_utils.action_ensure_channelbag_for_slot(action, anim_data.action_slot)
                return cbag.fcurves
        except Exception:
            pass

    return get_action_fcurves(id_data)


def find_fcurves_by_data_path(id_data, data_path: str) -> list:
    """Return all F-Curves matching a data_path on id_data."""
    return [fc for fc in get_action_fcurves(id_data) if fc.data_path == data_path]


def get_keyframe_frames(id_data, data_path: str | None = None) -> list[int]:
    """Return sorted unique integer frame numbers of keyframes on id_data (optionally filtered)."""
    frames: set[int] = set()
    for fc in get_action_fcurves(id_data):
        if data_path is not None and fc.data_path != data_path:
            continue
        for kp in fc.keyframe_points:
            frames.add(int(round(kp.co.x)))
    return sorted(frames)


# ---------------------------------------------------------------------------
# GPU Shader Helper (OpenGL & Vulkan safe)
# ---------------------------------------------------------------------------

_SHADER_CACHE: dict[tuple[int, str], object] = {}


def get_builtin_shader(name: str):
    """Fetch and cache a built-in GPU shader safely across Blender 4.2–5.3."""
    import gpu
    key = (id(gpu.shader), name)
    cached = _SHADER_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        sh = gpu.shader.from_builtin(name)
    except Exception:
        # Fallback alias if ever needed
        fallback_map = {
            "POLYLINE_UNIFORM_COLOR": "UNIFORM_COLOR",
            "SMOOTH_COLOR": "UNIFORM_COLOR",
        }
        fb = fallback_map.get(name, "UNIFORM_COLOR")
        sh = gpu.shader.from_builtin(fb)
    if len(_SHADER_CACHE) > 32:
        _SHADER_CACHE.clear()
    _SHADER_CACHE[key] = sh
    return sh


# ---------------------------------------------------------------------------
# Viewport Shading Helpers
# ---------------------------------------------------------------------------

def set_viewport_material_preview(space) -> None:
    """Switch a 3D viewport to Material Preview / Rendered with EEVEE cleanly."""
    if not hasattr(space, "shading"):
        return
    space.shading.type = "RENDERED"
    if hasattr(space.shading, "use_compositor"):
        try:
            space.shading.use_compositor = "ALWAYS"
        except Exception:
            pass
