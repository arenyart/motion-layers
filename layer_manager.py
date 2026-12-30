# SPDX-License-Identifier: GPL-3.0-or-later
"""Layer lifecycle, 2D camera frustum plane, 3D occlusion toggle, parenting, and timeline sync."""

import math
import os
import uuid
import bpy
from mathutils import Euler, Matrix

from . import geometry_shapes, text_animators
from .properties import DEFAULT_LABEL_BY_TYPE, begin_sync_guard, end_sync_guard


COLLECTION_NAME = "MotionLayers"
RIG_2D_NAME = "MotionLayers_2D_Rig"
LAYER_Z_STEP = 0.025  # Crisp hardware Z-depth separation between stacked 2D layers


# ---------------------------------------------------------------------------
# Collection & Camera Rig Helpers
# ---------------------------------------------------------------------------

def get_or_create_collection(scene: bpy.types.Scene) -> bpy.types.Collection:
    """Return this Composition's isolated layer collection (used for clean multi-comp & Pre-Comp instancing)."""
    ml = getattr(scene, "motion_layers", None)
    coll = getattr(ml, "comp_collection", None) if ml is not None else None
    if coll is not None and coll.name in bpy.data.collections:
        if coll.name not in scene.collection.children:
            scene.collection.children.link(coll)
        return coll

    # Preserve legacy 'MotionLayers' collection if already linked to this scene
    legacy = bpy.data.collections.get(COLLECTION_NAME)
    if legacy is not None and legacy.name in scene.collection.children:
        coll = legacy
    else:
        cname = f"ML_Comp_{scene.name}"
        coll = bpy.data.collections.get(cname)
        if coll is None:
            coll = bpy.data.collections.new(cname)
        if coll.name not in scene.collection.children:
            scene.collection.children.link(coll)

    if ml is not None and hasattr(ml, "comp_collection"):
        ml.comp_collection = coll
    return coll


def get_comp_camera(scene: bpy.types.Scene) -> bpy.types.Object:
    """Return the active composition camera, creating a clean front-facing one if none exists."""
    ml = scene.motion_layers
    cam = ml.comp_camera
    if cam is not None and cam.name in bpy.data.objects and cam.type == "CAMERA":
        return cam
    if scene.camera is not None and scene.camera.type == "CAMERA":
        ml.comp_camera = scene.camera
        return scene.camera

    # Create a clean front-facing motion-graphics camera so 2D Rig sits cleanly at world origin (0,0,0)
    dist = max(0.5, float(ml.comp_plane_distance))
    cam_data = bpy.data.cameras.new(f"ML_Camera_{scene.name}")
    cam_data.lens = 50.0
    cam_obj = bpy.data.objects.new(f"ML_Camera_{scene.name}", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = (0.0, 0.0, dist)
    cam_obj.rotation_euler = (0.0, 0.0, 0.0)
    scene.camera = cam_obj
    ml.comp_camera = cam_obj
    return cam_obj


def compute_frustum_dimensions(cam_obj: bpy.types.Object, distance: float, res_x: int, res_y: int) -> tuple[float, float]:
    """Compute exact width & height (in Blender world units) of camera frustum at given distance."""
    aspect = max(0.01, float(res_x) / max(1.0, float(res_y)))
    cam = cam_obj.data
    if cam.type == "ORTHO":
        scale = float(cam.ortho_scale)
        if aspect >= 1.0:
            return scale, scale / aspect
        return scale * aspect, scale

    lens = max(1.0, float(cam.lens))
    sensor_w = max(1.0, float(cam.sensor_width))
    # Horizontal fit by default when sensor_fit == AUTO and aspect >= 1
    sensor_fit = getattr(cam, "sensor_fit", "AUTO")
    if sensor_fit == "VERTICAL" or (sensor_fit == "AUTO" and aspect < 1.0):
        sensor_h = max(1.0, float(getattr(cam, "sensor_height", 24.0)))
        h = 2.0 * distance * (sensor_h * 0.5 / lens)
        w = h * aspect
    else:
        w = 2.0 * distance * (sensor_w * 0.5 / lens)
        h = w / aspect
    return w, h


def get_or_create_2d_rig(scene: bpy.types.Scene) -> bpy.types.Object:
    """Return this Composition's camera-locked Empty that hosts 2D layers cleanly in front of the camera."""
    ml = scene.motion_layers
    coll = get_or_create_collection(scene)
    cam = get_comp_camera(scene)
    rig = getattr(ml, "rig_2d_object", None)
    if rig is None or rig.name not in bpy.data.objects:
        rname = f"ML_2D_Rig_{scene.name}"
        rig = bpy.data.objects.get(rname)
        if rig is None:
            rig = bpy.data.objects.new(rname, None)
            rig.empty_display_type = "PLAIN_AXES"
            rig.empty_display_size = 0.25
            rig.hide_viewport = True
            rig.hide_render = True
            coll.objects.link(rig)
        if hasattr(ml, "rig_2d_object"):
            ml.rig_2d_object = rig

    if rig.parent != cam:
        rig.parent = cam
        rig.matrix_parent_inverse = Matrix.Identity(4)

    dist = max(0.5, float(ml.comp_plane_distance))
    rig.location = (0.0, 0.0, -dist)
    rig.rotation_euler = (0.0, 0.0, 0.0)
    rig.scale = (1.0, 1.0, 1.0)
    return rig


def get_layer_by_uid(scene: bpy.types.Scene, uid: str):
    if not uid:
        return None
    for layer in scene.motion_layers.layers:
        if layer.uid == uid:
            return layer
    return None


def get_active_layer(scene: bpy.types.Scene):
    ml = scene.motion_layers
    if 0 <= ml.active_layer_index < len(ml.layers):
        return ml.layers[ml.active_layer_index]
    return None


def get_layer_index(scene: bpy.types.Scene, layer) -> int:
    for idx, item in enumerate(scene.motion_layers.layers):
        if item.uid == layer.uid:
            return idx
    return -1


# ---------------------------------------------------------------------------
# Mesh Builders for Solid / Image / Video / Reflective Floor
# ---------------------------------------------------------------------------

def _build_quad_mesh(name: str, width: float, height: float, subdivisions: int = 1) -> bpy.types.Mesh:
    mesh = bpy.data.meshes.new(name)
    hw = width * 0.5
    hh = height * 0.5
    verts = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    faces = [(0, 1, 2, 3)]
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    uv_layer = mesh.uv_layers.new(name="UVMap")
    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    for loop_idx, uv in enumerate(uvs):
        uv_layer.data[loop_idx].uv = uv
    return mesh


def _update_quad_mesh_dimensions(mesh: bpy.types.Mesh, width: float, height: float) -> None:
    if len(mesh.vertices) != 4:
        return
    hw = width * 0.5
    hh = height * 0.5
    coords = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    for i, co in enumerate(coords):
        mesh.vertices[i].co = co
    mesh.update()


# ---------------------------------------------------------------------------
# Layer Creation & Geometry Rebuild
# ---------------------------------------------------------------------------

def create_layer(
    scene: bpy.types.Scene,
    layer_type: str,
    name: str | None = None,
    is_3d: bool = False,
    insert_at_top: bool = True,
    **kwargs,
):
    """Create a new MotionLayer with its backing Blender object, material, and 2D/3D placement."""
    ml = scene.motion_layers
    coll = get_or_create_collection(scene)
    rig_2d = get_or_create_2d_rig(scene)

    uid = uuid.uuid4().hex[:8]
    count = len(ml.layers) + 1
    default_names = {
        "TEXT": f"Text {count}",
        "SHAPE": f"Shape {count}",
        "SOLID": f"Solid {count}",
        "IMAGE": f"Image {count}",
        "VIDEO": f"Video {count}",
        "NULL": f"Null {count}",
        "ADJUSTMENT": f"Adjustment {count}",
        "REFLECTIVE_FLOOR": f"Reflective Floor {count}",
        "PRECOMP": f"Pre-Comp {count}",
    }
    layer_name = name or default_names.get(layer_type, f"Layer {count}")

    guard = begin_sync_guard()
    try:
        layer = ml.layers.add()
        layer.uid = uid
        layer.name = layer_name
        layer.layer_type = layer_type
        layer.label_color = DEFAULT_LABEL_BY_TYPE.get(layer_type, "CYAN")
        layer.in_frame = scene.frame_start
        layer.out_frame = scene.frame_end
        layer.is_3d = True if layer_type == "REFLECTIVE_FLOOR" else bool(is_3d)

        # Apply optional initial property overrides
        for k, v in kwargs.items():
            if hasattr(layer, k):
                setattr(layer, k, v)

        # Move to top of layer stack (index 0) like After Effects & shift existing layer F-Curves!
        if insert_at_top and len(ml.layers) > 1:
            last_idx = len(ml.layers) - 1
            ml.layers.move(last_idx, 0)
            from . import animation
            animation.remap_layer_fcurves_for_move(scene, len(ml.layers), last_idx, 0)
            layer = ml.layers[0]
            ml.active_layer_index = 0
        else:
            ml.active_layer_index = len(ml.layers) - 1

        # Build backing geometry
        _create_backing_object(scene, layer, coll, rig_2d)
    finally:
        end_sync_guard(guard)

    # Now sync transforms, materials, visibility & stacking
    sync_all_layer_depths(scene)
    sync_layer_transform_to_object(scene, layer)
    from . import effects_engine
    effects_engine.rebuild_layer_material(scene, layer)
    sync_all_visibility(scene)

    # Select created object in viewport
    if layer.object_ref is not None:
        try:
            for o in scene.objects:
                o.select_set(False)
            layer.object_ref.select_set(True)
            bpy.context.view_layer.objects.active = layer.object_ref
        except Exception:
            pass

    return layer


def _create_backing_object(scene: bpy.types.Scene, layer, coll: bpy.types.Collection, rig_2d: bpy.types.Object) -> None:
    ltype = layer.layer_type
    cam = get_comp_camera(scene)
    fw, fh = compute_frustum_dimensions(
        cam,
        scene.motion_layers.comp_plane_distance,
        scene.render.resolution_x,
        scene.render.resolution_y,
    )

    if ltype == "TEXT":
        font_data = bpy.data.curves.new(name=f"ML_Text_{layer.uid}", type="FONT")
        font_data.body = layer.text_body
        font_data.size = layer.font_size
        font_data.align_x = layer.text_align_x
        font_data.align_y = "CENTER"
        font_data.space_character = layer.letter_spacing
        font_data.space_line = layer.line_spacing
        font_data.extrude = layer.text_extrude
        font_data.bevel_depth = layer.text_bevel
        obj = bpy.data.objects.new(f"ML_{layer.name}", font_data)
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "SHAPE":
        geometry_shapes.build_or_update_shape_objects(scene, layer, coll)
        obj = layer.object_ref

    elif ltype == "SOLID":
        w = fw * (layer.solid_width / max(1.0, float(scene.render.resolution_x)))
        h = fh * (layer.solid_height / max(1.0, float(scene.render.resolution_y)))
        mesh = _build_quad_mesh(f"ML_Solid_{layer.uid}", w, h)
        obj = bpy.data.objects.new(f"ML_{layer.name}", mesh)
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype in ("IMAGE", "VIDEO"):
        w, h = fw * 0.6, fh * 0.6
        img = _load_media_image(layer)
        if img is not None and img.size[0] > 0 and img.size[1] > 0:
            aspect = img.size[0] / float(img.size[1])
            h = fh * 0.65
            w = h * aspect
        mesh = _build_quad_mesh(f"ML_Media_{layer.uid}", w, h)
        obj = bpy.data.objects.new(f"ML_{layer.name}", mesh)
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "NULL":
        obj = bpy.data.objects.new(f"ML_{layer.name}", None)
        obj.empty_display_type = "ARROWS"
        obj.empty_display_size = 0.4
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "ADJUSTMENT":
        # Lightweight invisible marker object; Adjustment effects drive the live compositor!
        obj = bpy.data.objects.new(f"ML_{layer.name}", None)
        obj.empty_display_type = "CUBE"
        obj.empty_display_size = 0.2
        obj.hide_viewport = True
        obj.hide_render = True
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "REFLECTIVE_FLOOR":
        s = layer.floor_size
        mesh = _build_quad_mesh(f"ML_Floor_{layer.uid}", s, s)
        obj = bpy.data.objects.new(f"ML_{layer.name}", mesh)
        coll.objects.link(obj)
        # Floor lies horizontally on XY plane at Z=0 in 3D space
        layer.object_ref = obj
        layer.is_3d = True
        return

    elif ltype == "PRECOMP":
        obj = bpy.data.objects.new(f"ML_{layer.name}", None)
        obj.empty_display_type = "PLAIN_AXES"
        obj.empty_display_size = 0.5
        target_scene = layer.precomp_scene
        if target_scene is not None and target_scene != scene:
            child_coll = get_or_create_collection(target_scene)
            obj.instance_type = "COLLECTION"
            obj.instance_collection = child_coll
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "SVG":
        obj = bpy.data.objects.new(f"ML_SVG_Root_{layer.uid}", None)
        obj.empty_display_type = "PLAIN_AXES"
        obj.empty_display_size = 0.25
        coll.objects.link(obj)
        layer.object_ref = obj

    elif ltype == "GREASE_PENCIL":
        from . import gp_paint
        obj = gp_paint.create_gp_object(scene, layer, coll)
        layer.object_ref = obj
        gp_paint.sync_gp_layer(scene, layer, update_mask=False)

    # Parent to 2D rig when in 2D mode
    if not layer.is_3d and layer.object_ref is not None:
        layer.object_ref.parent = rig_2d
        layer.object_ref.matrix_parent_inverse = Matrix.Identity(4)


def _load_media_image(layer):
    if layer.image_ref is not None:
        return layer.image_ref
    path = bpy.path.abspath(layer.media_path) if layer.media_path else ""
    if path and os.path.exists(path):
        try:
            img = bpy.data.images.load(path, check_existing=True)
            if layer.layer_type == "VIDEO":
                img.source = "MOVIE"
            layer.image_ref = img
            return img
        except Exception:
            pass
    return None


_SYSTEM_FONTS_CACHE: list[tuple[str, str]] | None = None
_FONT_EXTS = (".ttf", ".otf", ".ttc", ".woff")


def list_system_fonts(force_refresh: bool = False) -> list[tuple[str, str]]:
    """Scan standard Windows/macOS/Linux system font folders once and return [(display_name, path), ...]."""
    global _SYSTEM_FONTS_CACHE
    if _SYSTEM_FONTS_CACHE is not None and not force_refresh:
        return _SYSTEM_FONTS_CACHE

    dirs = []
    if os.name == "nt":
        win_dir = os.environ.get("WINDIR", r"C:\Windows")
        local_app = os.environ.get("LOCALAPPDATA", "")
        dirs.append(os.path.join(win_dir, "Fonts"))
        if local_app:
            dirs.append(os.path.join(local_app, "Microsoft", "Windows", "Fonts"))
    else:
        home = os.path.expanduser("~")
        dirs.extend([
            "/System/Library/Fonts",
            "/Library/Fonts",
            os.path.join(home, "Library", "Fonts"),
            "/usr/share/fonts/truetype",
            "/usr/share/fonts/opentype",
            "/usr/share/fonts",
            "/usr/local/share/fonts",
            os.path.join(home, ".local", "share", "fonts"),
            os.path.join(home, ".fonts"),
        ])

    found: dict[str, tuple[str, str]] = {}
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            for root, _sub, files in os.walk(d):
                for fn in files:
                    low = fn.lower()
                    if not low.endswith(_FONT_EXTS):
                        continue
                    stem = os.path.splitext(fn)[0].replace("_", " ").replace("-", " ").strip()
                    if not stem:
                        continue
                    key = stem.lower()
                    if key not in found:
                        found[key] = (stem, os.path.join(root, fn))
        except Exception:
            continue

    _SYSTEM_FONTS_CACHE = sorted(found.values(), key=lambda it: it[0].lower())
    return _SYSTEM_FONTS_CACHE


def list_available_fonts() -> list[tuple[str, str]]:
    """Return [(label, font_ref), ...] combining Blender built-in Bfont, loaded bpy.data.fonts, and OS system fonts."""
    out: list[tuple[str, str]] = [("Bfont Regular (Built-in)", "")]
    seen_labels = {"bfont regular", "bfont"}
    fonts_coll = getattr(bpy.data, "fonts", None)
    if fonts_coll is not None:
        for fnt in fonts_coll:
            fname = str(getattr(fnt, "name", "") or "")
            if not fname or fname.lower() in seen_labels:
                continue
            fp = str(getattr(fnt, "filepath", "") or "")
            ref = fp if (fp and fp != "<builtin>") else f"__BPY_FONT__:{fname}"
            out.append((fname, ref))
            seen_labels.add(fname.lower())
    for label, fp in list_system_fonts():
        if label.lower() not in seen_labels:
            out.append((label, fp))
            seen_labels.add(label.lower())
    return out


def get_layer_font_display_name(layer) -> str:
    """Return a clean short display name for a Text layer's currently active font."""
    if layer is None:
        return "Bfont Regular"
    obj = getattr(layer, "object_ref", None)
    if obj is not None and getattr(obj, "type", "") == "FONT" and getattr(obj, "data", None) is not None:
        fnt = getattr(obj.data, "font", None)
        if fnt is not None and getattr(fnt, "name", ""):
            return str(fnt.name)
    fp = str(getattr(layer, "font_path", "") or "").strip()
    if fp:
        return os.path.splitext(os.path.basename(fp))[0].replace("_", " ").replace("-", " ").strip() or "Custom Font"
    return "Bfont Regular"


def _load_blender_font(font_ref: str):
    """Load or resolve a Blender VectorFont from a filesystem path, '__BPY_FONT__:<name>', or '' (built-in Bfont)."""
    fonts_coll = getattr(bpy.data, "fonts", None)
    if not font_ref:
        if fonts_coll is not None:
            for nm in ("Bfont Regular", "Bfont"):
                f = fonts_coll.get(nm)
                if f is not None:
                    return f
        return None
    if font_ref.startswith("__BPY_FONT__:"):
        nm = font_ref[len("__BPY_FONT__:"):]
        return fonts_coll.get(nm) if fonts_coll is not None else None
    fpath = bpy.path.abspath(font_ref)
    if os.path.exists(fpath) and fonts_coll is not None and hasattr(fonts_coll, "load"):
        try:
            return fonts_coll.load(fpath, check_existing=True)
        except Exception:
            pass
    return None


def apply_font_to_layer(scene: bpy.types.Scene, layer, font_ref: str, slot: str = "REGULAR") -> str:
    """Assign a font file or loaded Blender VectorFont to a Text layer's Regular/Bold/Italic/Bold-Italic slot."""
    if layer is None or layer.layer_type != "TEXT":
        return "Select a Text layer first."
    slot_attr = {
        "REGULAR": "font_path",
        "BOLD": "font_bold_path",
        "ITALIC": "font_italic_path",
        "BOLD_ITALIC": "font_bold_italic_path",
    }.get(slot, "font_path")
    clean_ref = "" if (not font_ref or font_ref.startswith("__BPY_FONT__:")) else font_ref
    if hasattr(layer, slot_attr):
        setattr(layer, slot_attr, clean_ref)
    obj = getattr(layer, "object_ref", None)
    fnt = _load_blender_font(font_ref)
    if obj is not None and getattr(obj, "type", "") == "FONT" and getattr(obj, "data", None) is not None and fnt is not None:
        cdata_attr = {
            "REGULAR": "font",
            "BOLD": "font_bold",
            "ITALIC": "font_italic",
            "BOLD_ITALIC": "font_bold_italic",
        }.get(slot, "font")
        if hasattr(obj.data, cdata_attr):
            try:
                setattr(obj.data, cdata_attr, fnt)
            except Exception:
                pass
    rebuild_layer_geometry(scene, layer)
    lbl = get_layer_font_display_name(layer) if slot == "REGULAR" else (getattr(fnt, "name", "") or os.path.basename(font_ref) or "Bfont")
    return f"Font ({slot.replace('_', ' ').title()}) -> {lbl}"


def apply_text_style_to_curve(cdata, layer, body_override: str | None = None, is_char_copy: bool = False) -> None:
    """Apply all native Blender TextCurve typography, font slots, styling, and layout settings from a layer."""
    if cdata is None or layer is None:
        return
    cdata.size = float(getattr(layer, "font_size", 0.85))
    if not is_char_copy:
        try:
            cdata.align_x = str(getattr(layer, "text_align_x", "CENTER"))
        except Exception:
            cdata.align_x = "CENTER"
        if hasattr(cdata, "align_y"):
            try:
                cdata.align_y = str(getattr(layer, "text_align_y", "CENTER"))
            except Exception:
                pass
    if hasattr(cdata, "space_character"):
        cdata.space_character = float(getattr(layer, "letter_spacing", 1.0))
    if hasattr(cdata, "space_word"):
        cdata.space_word = float(getattr(layer, "word_spacing", 1.0))
    if hasattr(cdata, "space_line"):
        cdata.space_line = float(getattr(layer, "line_spacing", 1.1))
    if hasattr(cdata, "extrude"):
        cdata.extrude = float(getattr(layer, "text_extrude", 0.0))
    if hasattr(cdata, "bevel_depth"):
        cdata.bevel_depth = float(getattr(layer, "text_bevel", 0.0))
    if hasattr(cdata, "bevel_resolution"):
        cdata.bevel_resolution = int(getattr(layer, "text_bevel_resolution", 2))
    if hasattr(cdata, "resolution_u"):
        cdata.resolution_u = max(1, int(getattr(layer, "text_resolution", 12)))
    if hasattr(cdata, "fill_mode"):
        try:
            cdata.fill_mode = str(getattr(layer, "text_fill_mode", "FULL"))
        except Exception:
            pass
    if hasattr(cdata, "small_caps_scale"):
        cdata.small_caps_scale = float(getattr(layer, "text_small_caps_scale", 0.75))

    # Load Regular font first, then sync Bold/Italic/Bold-Italic slots (inheriting Regular if no dedicated slot is set
    # so toggling Bold/Italic on a custom font never snaps back to Bfont Regular!)
    reg_fp = str(getattr(layer, "font_path", "") or "").strip()
    if reg_fp and hasattr(cdata, "font"):
        rf = _load_blender_font(reg_fp)
        if rf is not None:
            try:
                cdata.font = rf
            except Exception:
                pass
    base_font = getattr(cdata, "font", None)

    for l_attr, c_attr in (
        ("font_bold_path", "font_bold"),
        ("font_italic_path", "font_italic"),
        ("font_bold_italic_path", "font_bold_italic"),
    ):
        if not hasattr(cdata, c_attr):
            continue
        fp = str(getattr(layer, l_attr, "") or "").strip()
        if fp:
            fnt = _load_blender_font(fp)
            if fnt is not None:
                try:
                    setattr(cdata, c_attr, fnt)
                except Exception:
                    pass
        elif base_font is not None:
            # If the slot still points at default Bfont Regular while Regular is a custom font, match Regular!
            cur_slot = getattr(cdata, c_attr, None)
            cur_nm = str(getattr(cur_slot, "name", "") or "").lower()
            if cur_slot is None or cur_nm in ("bfont regular", "bfont"):
                try:
                    setattr(cdata, c_attr, base_font)
                except Exception:
                    pass

    # Text box wrapping width (for multi-line paragraphs & Justify alignment)
    if not is_char_copy and hasattr(cdata, "text_boxes") and len(cdata.text_boxes) > 0:
        try:
            cdata.text_boxes[0].width = max(0.0, float(getattr(layer, "text_box_width", 0.0)))
        except Exception:
            pass

    use_bold = bool(getattr(layer, "text_bold", False))
    use_italic = bool(getattr(layer, "text_italic", False))
    use_underline = bool(getattr(layer, "text_underline", False))
    use_all_caps = bool(getattr(layer, "text_all_caps", False))
    use_small_caps = bool(getattr(layer, "text_small_caps", False))

    # Smart faux-bold & faux-italic fallback when no dedicated Bold/Italic typeface is loaded (just like AE!)
    has_real_bold = bool(getattr(layer, "font_bold_path", "")) or (
        getattr(cdata, "font_bold", None) is not None and getattr(cdata, "font_bold", None) != base_font
    )
    has_real_italic = bool(getattr(layer, "font_italic_path", "")) or (
        getattr(cdata, "font_italic", None) is not None and getattr(cdata, "font_italic", None) != base_font
    )

    if hasattr(cdata, "offset"):
        base_off = float(getattr(layer, "text_offset", 0.0))
        faux_bold_off = (0.018 * float(getattr(layer, "font_size", 0.85))) if (use_bold and not has_real_bold) else 0.0
        cdata.offset = base_off + faux_bold_off

    if hasattr(cdata, "shear"):
        base_shear = float(getattr(layer, "text_shear", 0.0))
        faux_italic_shear = 0.22 if (use_italic and not has_real_italic) else 0.0
        cdata.shear = max(-1.0, min(1.0, base_shear + faux_italic_shear))

    if body_override is not None:
        raw_text = body_override
        cdata.body = raw_text.upper() if use_all_caps else raw_text

    # Apply native Blender per-character body_format styles (Bold, Italic, Underline, Small Caps)
    b_fmt = getattr(cdata, "body_format", None)
    if b_fmt is not None:
        for ch_fmt in b_fmt:
            if hasattr(ch_fmt, "use_bold"):
                ch_fmt.use_bold = use_bold
            if hasattr(ch_fmt, "use_italic"):
                ch_fmt.use_italic = use_italic
            if hasattr(ch_fmt, "use_underline"):
                ch_fmt.use_underline = use_underline
            if hasattr(ch_fmt, "use_small_caps"):
                ch_fmt.use_small_caps = (use_small_caps and not use_all_caps)


def rebuild_layer_geometry(scene: bpy.types.Scene, layer) -> None:
    """Rebuild geometry when text, shape dimensions, stroke trim, solid size, or media changes."""
    obj = layer.object_ref
    if obj is None:
        return

    coll = get_or_create_collection(scene)
    ltype = layer.layer_type

    if ltype == "TEXT" and obj.type == "FONT":
        cdata = obj.data
        if layer.text_animator.enabled and layer.text_animator.preset != "NONE":
            apply_text_style_to_curve(cdata, layer, body_override=None)
            text_animators.rebuild_text_animator(scene, layer)
            text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
        else:
            text_animators.clear_char_objects(layer)
            apply_text_style_to_curve(cdata, layer, body_override=layer.text_body)

    elif ltype == "SHAPE":
        geometry_shapes.build_or_update_shape_objects(scene, layer, coll)
        from . import effects_engine
        effects_engine.rebuild_layer_material(scene, layer)

    elif ltype == "GREASE_PENCIL":
        from . import gp_paint
        gp_paint.sync_gp_layer(scene, layer, update_mask=True)

    elif ltype == "SOLID" and obj.type == "MESH":
        cam = get_comp_camera(scene)
        fw, fh = compute_frustum_dimensions(
            cam,
            scene.motion_layers.comp_plane_distance,
            scene.render.resolution_x,
            scene.render.resolution_y,
        )
        w = fw * (layer.solid_width / max(1.0, float(scene.render.resolution_x)))
        h = fh * (layer.solid_height / max(1.0, float(scene.render.resolution_y)))
        _update_quad_mesh_dimensions(obj.data, w, h)

    elif ltype in ("IMAGE", "VIDEO") and obj.type == "MESH":
        img = _load_media_image(layer)
        if img is not None and img.size[0] > 0 and img.size[1] > 0:
            cam = get_comp_camera(scene)
            _fw, fh = compute_frustum_dimensions(
                cam,
                scene.motion_layers.comp_plane_distance,
                scene.render.resolution_x,
                scene.render.resolution_y,
            )
            aspect = img.size[0] / float(img.size[1])
            h = fh * 0.65
            w = h * aspect
            _update_quad_mesh_dimensions(obj.data, w, h)
        from . import effects_engine
        effects_engine.rebuild_layer_material(scene, layer)

    elif ltype == "REFLECTIVE_FLOOR" and obj.type == "MESH":
        s = layer.floor_size
        _update_quad_mesh_dimensions(obj.data, s, s)

    elif ltype == "SVG":
        from . import svg_importer
        svg_importer.sync_svg_extrude(layer)


# ---------------------------------------------------------------------------
# 2D / 3D Switch, Parenting & Transforms
# ---------------------------------------------------------------------------

def sync_all_layer_depths(scene: bpy.types.Scene) -> None:
    """Update Z-stack offsets for all 2D layers so stack order matches compositing order."""
    ml = scene.motion_layers
    rig_2d = get_or_create_2d_rig(scene) if len(ml.layers) > 0 else None
    for idx, layer in enumerate(ml.layers):
        if not layer.is_3d and layer.object_ref is not None and layer.parent_object is None:
            if rig_2d is not None and layer.object_ref.parent != rig_2d:
                layer.object_ref.parent = rig_2d
                layer.object_ref.matrix_parent_inverse = Matrix.Identity(4)
            sync_layer_transform_to_object(scene, layer, stack_index=idx)
    if not is_render_active():
        try:
            vl = getattr(bpy.context, "view_layer", None)
            if vl is not None and hasattr(vl, "update"):
                vl.update()
        except Exception:
            pass


def sync_layer_transform_to_object(scene: bpy.types.Scene, layer, stack_index: int | None = None) -> None:
    """Push MotionLayerItem transform values to its backing Blender Object."""
    obj = layer.object_ref
    if obj is None:
        return

    if stack_index is None:
        stack_index = max(0, get_layer_index(scene, layer))

    sx = layer.scale[0] / 100.0
    sy = layer.scale[1] / 100.0
    sz = layer.scale[2] / 100.0

    rx = math.radians(layer.rotation[0])
    ry = math.radians(layer.rotation[1])
    rz = math.radians(layer.rotation[2])

    px, py, pz = layer.position[0], layer.position[1], layer.position[2]
    ax, ay, az = layer.anchor_point[0], layer.anchor_point[1], layer.anchor_point[2]

    if not layer.is_3d and layer.parent_object is None:
        # In 2D mode, Z offset encodes stack order (top layer = closer to camera = larger +Z in rig local space)
        total_layers = max(1, len(scene.motion_layers.layers))
        z_order = (total_layers - stack_index) * LAYER_Z_STEP
        obj.location = (px - ax, py - ay, z_order + pz * 0.01)
        obj.rotation_euler = Euler((0.0, 0.0, rz), "XYZ")
        obj.scale = (sx, sy, 1.0)
    else:
        obj.location = (px - ax, py - ay, pz - az)
        obj.rotation_euler = Euler((rx, ry, rz), "XYZ")
        obj.scale = (sx, sy, sz)


def sync_object_transform_to_layer(scene: bpy.types.Scene, layer) -> None:
    """Pull interactive Blender viewport transforms back into MotionLayerItem properties."""
    obj = layer.object_ref
    if obj is None:
        return

    guard = begin_sync_guard()
    try:
        ax, ay, az = layer.anchor_point
        if not layer.is_3d and layer.parent_object is None:
            layer.position = (obj.location.x + ax, obj.location.y + ay, layer.position[2])
            layer.rotation = (0.0, 0.0, math.degrees(obj.rotation_euler.z))
            layer.scale = (obj.scale.x * 100.0, obj.scale.y * 100.0, 100.0)
        else:
            layer.position = (obj.location.x + ax, obj.location.y + ay, obj.location.z + az)
            layer.rotation = (
                math.degrees(obj.rotation_euler.x),
                math.degrees(obj.rotation_euler.y),
                math.degrees(obj.rotation_euler.z),
            )
            layer.scale = (obj.scale.x * 100.0, obj.scale.y * 100.0, obj.scale.z * 100.0)
    finally:
        end_sync_guard(guard)


def apply_layer_3d_mode(scene: bpy.types.Scene, layer) -> None:
    """Toggle a layer seamlessly between 2D camera-locked mode and real 3D scene space!

    Preserves exact visual placement when stepping into the 3D scene so the artist can
    immediately push it behind 3D geometry (headphones, walls, bottles) with real occlusion.
    """
    obj = layer.object_ref
    if obj is None:
        return

    rig_2d = get_or_create_2d_rig(scene)

    # Capture current world matrix before reparenting
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    world_mat = obj.matrix_world.copy()

    guard = begin_sync_guard()
    try:
        if layer.is_3d:
            # Detach from 2D rig -> enter real 3D world space (or keep custom parent)
            if layer.parent_object is None:
                obj.parent = None
                obj.matrix_world = world_mat
            else:
                obj.parent = layer.parent_object
                obj.matrix_parent_inverse = layer.parent_object.matrix_world.inverted()
                obj.matrix_world = world_mat
        else:
            # Re-attach to 2D camera rig
            if layer.parent_object is None:
                obj.parent = rig_2d
                obj.matrix_parent_inverse = Matrix.Identity(4)
                local_mat = rig_2d.matrix_world.inverted() @ world_mat
                loc, rot, scl = local_mat.decompose()
                obj.location = (loc.x, loc.y, 0.0)
                obj.rotation_euler = Euler((0.0, 0.0, rot.to_euler().z), "XYZ")
                obj.scale = (scl.x, scl.y, 1.0)
    finally:
        end_sync_guard(guard)

    sync_object_transform_to_layer(scene, layer)
    sync_all_layer_depths(scene)

    # Update material render method for crisp 3D depth sorting
    from . import effects_engine
    effects_engine.rebuild_layer_material(scene, layer)


def apply_layer_parenting(scene: bpy.types.Scene, layer) -> None:
    """Parent a layer to another layer or ANY 3D object in the scene (e.g. a perfume bottle)."""
    obj = layer.object_ref
    if obj is None:
        return

    parent = layer.parent_object
    if parent == obj:
        guard = begin_sync_guard()
        layer.parent_object = None
        end_sync_guard(guard)
        return

    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    world_mat = obj.matrix_world.copy()

    if parent is None:
        if layer.is_3d:
            obj.parent = None
            obj.matrix_world = world_mat
        else:
            rig_2d = get_or_create_2d_rig(scene)
            obj.parent = rig_2d
            obj.matrix_parent_inverse = Matrix.Identity(4)
    else:
        # Automatically promote to 3D if parented to a non-2D scene object
        is_parent_2d_layer = False
        for other in scene.motion_layers.layers:
            if other.object_ref == parent and not other.is_3d:
                is_parent_2d_layer = True
                break

        if not is_parent_2d_layer and not layer.is_3d:
            guard = begin_sync_guard()
            layer.is_3d = True
            end_sync_guard(guard)

        obj.parent = parent
        try:
            obj.matrix_parent_inverse = parent.matrix_world.inverted()
            obj.matrix_world = world_mat
        except Exception:
            obj.matrix_parent_inverse = Matrix.Identity(4)

    sync_object_transform_to_layer(scene, layer)


# ---------------------------------------------------------------------------
# Visibility, Solo, Lock & In/Out Frame Range
# ---------------------------------------------------------------------------

def sync_all_visibility(scene: bpy.types.Scene, frame: int | None = None, sync_compositor: bool = True) -> None:
    """Synchronize viewport, render, and Adjustment Layer compositor visibility for Eye, Solo, Lock, and In/Out."""
    ml = scene.motion_layers
    cur_frame = scene.frame_current if frame is None else frame
    any_solo = any(layer.solo for layer in ml.layers)

    for layer in ml.layers:
        obj = layer.object_ref
        if obj is None:
            continue

        in_range = layer.in_frame <= cur_frame <= layer.out_frame
        is_shown = layer.visible and in_range and (not any_solo or layer.solo)

        if layer.layer_type == "ADJUSTMENT":
            obj.hide_viewport = True
            obj.hide_render = True
            from . import fx_extras
            fx_extras.update_frame(scene, layer, cur_frame)
            continue

        # Check if this layer is hidden automatically because a layer below uses it as a Track Matte
        obj.hide_viewport = not is_shown
        obj.hide_render = not is_shown
        obj.hide_select = layer.locked

        # Sync stroke child object on SHAPE layers
        if layer.stroke_object_ref is not None:
            show_stroke = is_shown and (layer.stroke_enabled or layer.shape_kind in ("LINE", "RING"))
            layer.stroke_object_ref.hide_viewport = not show_stroke
            layer.stroke_object_ref.hide_render = not show_stroke
            layer.stroke_object_ref.hide_select = layer.locked

        # Sync per-character objects on TEXT layers
        if layer.layer_type == "TEXT" and layer.text_animator.enabled:
            for cobj in text_animators.get_char_objects(layer):
                if not is_shown:
                    cobj.hide_viewport = True
                    cobj.hide_render = True

        # Sync vector curve children on SVG layers
        if layer.layer_type == "SVG":
            from . import svg_importer
            for cobj in svg_importer.get_svg_child_objects(layer):
                cobj.hide_viewport = not is_shown
                cobj.hide_render = not is_shown
                cobj.hide_select = layer.locked

    if sync_compositor:
        from . import effects_engine
        effects_engine.sync_adjustment_compositor_for_frame(scene, cur_frame)


# ---------------------------------------------------------------------------
# Delete, Duplicate, Reorder & Split Layer
# ---------------------------------------------------------------------------

def delete_layer(scene: bpy.types.Scene, index: int) -> bool:
    ml = scene.motion_layers
    if not (0 <= index < len(ml.layers)):
        return False

    layer = ml.layers[index]
    from . import fx_extras
    fx_extras.clear_layer_extras(layer)
    if layer.layer_type == "TEXT":
        text_animators.clear_char_objects(layer)
    elif layer.layer_type == "SVG":
        from . import svg_importer
        svg_importer.clear_svg_child_objects(layer)

    for ref in (layer.stroke_object_ref, layer.object_ref):
        if ref is not None and ref.name in bpy.data.objects:
            bpy.data.objects.remove(ref, do_unlink=True)

    old_count = len(ml.layers)
    ml.layers.remove(index)
    from . import animation
    animation.remap_layer_fcurves_for_remove(scene, old_count, index)
    ml.active_layer_index = min(max(0, index), max(0, len(ml.layers) - 1))
    sync_all_layer_depths(scene)
    sync_all_visibility(scene)

    from . import effects_engine
    effects_engine.sync_adjustment_compositor(scene)
    return True


def duplicate_layer(scene: bpy.types.Scene, index: int):
    ml = scene.motion_layers
    if not (0 <= index < len(ml.layers)):
        return None
    src = ml.layers[index]
    props = {
        "is_3d": src.is_3d,
        "label_color": src.label_color,
        "blend_mode": src.blend_mode,
        "opacity": src.opacity,
        "position": tuple(src.position),
        "scale": tuple(src.scale),
        "rotation": tuple(src.rotation),
        "anchor_point": tuple(src.anchor_point),
        "in_frame": src.in_frame,
        "out_frame": src.out_frame,
        "text_body": src.text_body,
        "font_size": src.font_size,
        "font_path": src.font_path,
        "font_bold_path": getattr(src, "font_bold_path", ""),
        "font_italic_path": getattr(src, "font_italic_path", ""),
        "font_bold_italic_path": getattr(src, "font_bold_italic_path", ""),
        "text_align_x": src.text_align_x,
        "text_align_y": getattr(src, "text_align_y", "CENTER"),
        "text_bold": getattr(src, "text_bold", False),
        "text_italic": getattr(src, "text_italic", False),
        "text_underline": getattr(src, "text_underline", False),
        "text_all_caps": getattr(src, "text_all_caps", False),
        "text_small_caps": getattr(src, "text_small_caps", False),
        "text_small_caps_scale": getattr(src, "text_small_caps_scale", 0.75),
        "text_shear": getattr(src, "text_shear", 0.0),
        "letter_spacing": src.letter_spacing,
        "word_spacing": getattr(src, "word_spacing", 1.0),
        "line_spacing": src.line_spacing,
        "text_offset": getattr(src, "text_offset", 0.0),
        "text_extrude": src.text_extrude,
        "text_bevel": src.text_bevel,
        "text_bevel_resolution": getattr(src, "text_bevel_resolution", 2),
        "text_resolution": getattr(src, "text_resolution", 12),
        "text_fill_mode": getattr(src, "text_fill_mode", "FULL"),
        "text_box_width": getattr(src, "text_box_width", 0.0),
        "text_color": tuple(src.text_color),
        "shape_kind": src.shape_kind,
        "shape_width": src.shape_width,
        "shape_height": src.shape_height,
        "corner_radius": src.corner_radius,
        "fill_enabled": src.fill_enabled,
        "fill_color": tuple(src.fill_color),
        "stroke_enabled": src.stroke_enabled,
        "stroke_color": tuple(src.stroke_color),
        "stroke_width": src.stroke_width,
        "trim_start": src.trim_start,
        "trim_end": src.trim_end,
        "solid_color": tuple(src.solid_color),
        "media_path": src.media_path,
        "image_ref": src.image_ref,
        "svg_extrude": getattr(src, "svg_extrude", 0.0),
        "svg_bevel": getattr(src, "svg_bevel", 0.0),
        "svg_use_color_override": getattr(src, "svg_use_color_override", False),
        "gp_strokes_json": getattr(src, "gp_strokes_json", ""),
        "gp_write_on_start": getattr(src, "gp_write_on_start", 0.0),
        "gp_write_on_end": getattr(src, "gp_write_on_end", 100.0),
        "gp_write_on_offset": getattr(src, "gp_write_on_offset", 0.0),
        "gp_write_on_mode": getattr(src, "gp_write_on_mode", "SEQUENTIAL"),
        "gp_stroke_scale": getattr(src, "gp_stroke_scale", 1.0),
        "gp_use_color_override": getattr(src, "gp_use_color_override", False),
        "gp_mask_feather": getattr(src, "gp_mask_feather", 0.02),
    }
    dup = create_layer(scene, src.layer_type, name=f"{src.name} Copy", insert_at_top=False, **props)

    if src.layer_type == "GREASE_PENCIL" and dup is not None:
        from . import gp_paint
        for _gk in ("gp_strokes_json", "gp_write_on_start", "gp_write_on_end", "gp_write_on_offset", "gp_write_on_mode", "gp_stroke_scale", "gp_use_color_override", "gp_mask_feather"):
            if hasattr(src, _gk):
                setattr(dup, _gk, getattr(src, _gk))
        gp_paint.sync_gp_layer(scene, dup, update_mask=True)

    if src.layer_type == "SVG" and dup is not None and dup.object_ref is not None:
        from . import svg_importer
        coll = get_or_create_collection(scene)
        for src_ch in svg_importer.get_svg_child_objects(src):
            order = int(src_ch.get("ml_svg_order", 0))
            new_data = src_ch.data.copy() if (src_ch.data is not None and hasattr(src_ch.data, "copy")) else src_ch.data
            new_ch = bpy.data.objects.new(f"ML_SVG_{dup.uid}_{order:03d}", new_data)
            coll.objects.link(new_ch)
            new_ch.parent = dup.object_ref
            new_ch.location = tuple(src_ch.location)
            new_ch["ml_svg_order"] = order
            if "ml_svg_color" in src_ch:
                new_ch["ml_svg_color"] = list(src_ch["ml_svg_color"])
            new_ch["ml_svg_is_stroke"] = bool(src_ch.get("ml_svg_is_stroke", False))

    # Copy effects stack
    guard = begin_sync_guard()
    try:
        for seff in src.effects:
            deff = dup.effects.add()
            deff.uid = uuid.uuid4().hex[:8]
            for attr in (
                "effect_type", "name", "enabled", "intensity", "radius", "amount",
                "threshold", "angle", "scale", "scale_y", "speed", "softness", "offset_x",
                "offset_y", "end_x", "end_y", "mix", "mode", "invert", "color_a", "color_b",
                "color_c", "color_d",
            ):
                val = getattr(seff, attr)
                setattr(deff, attr, tuple(val) if hasattr(val, "__len__") and not isinstance(val, str) else val)
    finally:
        end_sync_guard(guard)

    from . import masks_engine
    masks_engine.copy_layer_masks(src, dup)

    # Move directly above source, remap existing layer F-Curves, and clone source keyframes onto copy!
    from . import animation
    dup_idx = get_layer_index(scene, dup)
    if dup_idx != index:
        ml.layers.move(dup_idx, index)
        animation.remap_layer_fcurves_for_move(scene, len(ml.layers), dup_idx, index)
        src_new_idx = index + 1 if dup_idx > index else index - 1
        animation.copy_layer_fcurves(scene, src_new_idx, index)
        ml.active_layer_index = index
        dup = ml.layers[index]

    from . import effects_engine
    effects_engine.rebuild_layer_material(scene, dup)
    sync_all_layer_depths(scene)
    return dup


def reorder_layer(scene: bpy.types.Scene, from_idx: int, to_idx: int) -> bool:
    ml = scene.motion_layers
    n = len(ml.layers)
    if not (0 <= from_idx < n) or not (0 <= to_idx < n) or from_idx == to_idx:
        return False
    ml.layers.move(from_idx, to_idx)
    from . import animation
    animation.remap_layer_fcurves_for_move(scene, n, from_idx, to_idx)
    ml.active_layer_index = to_idx
    if hasattr(scene, "update_tag"):
        try:
            scene.update_tag()
        except Exception:
            pass
    sync_all_layer_depths(scene)
    # Track mattes referencing "ABOVE" may have changed neighbors
    from . import effects_engine
    for layer in ml.layers:
        if layer.track_matte_type != "NONE":
            effects_engine.rebuild_layer_material(scene, layer)
    effects_engine.sync_adjustment_compositor(scene)
    return True


def split_layer_at_frame(scene: bpy.types.Scene, index: int, frame: int | None = None):
    """Split a layer into two consecutive layers at the playhead (AE Ctrl+Shift+D)."""
    ml = scene.motion_layers
    if not (0 <= index < len(ml.layers)):
        return None
    cur = scene.frame_current if frame is None else frame
    src = ml.layers[index]
    if not (src.in_frame < cur <= src.out_frame):
        return None
    orig_out = src.out_frame
    src.out_frame = cur - 1
    dup = duplicate_layer(scene, index)
    if dup is not None:
        dup.in_frame = cur
        dup.out_frame = orig_out
        sync_all_visibility(scene)
    return dup


# ---------------------------------------------------------------------------
# Live Frame Change Handler
# ---------------------------------------------------------------------------

def _eval_scene_at_frame(scene, frame: int, visited: set, is_rendering: bool = False) -> None:
    if scene is None or not hasattr(scene, "motion_layers") or scene.name in visited:
        return
    visited.add(scene.name)
    ml = scene.motion_layers
    if len(ml.layers) == 0:
        return

    # Keep this Composition's 2D rig cleanly synced to its comp camera distance
    rig = getattr(ml, "rig_2d_object", None) or bpy.data.objects.get(f"ML_2D_Rig_{scene.name}") or bpy.data.objects.get(RIG_2D_NAME)
    if rig is not None:
        rig.location = (0.0, 0.0, -max(0.5, float(ml.comp_plane_distance)))

    sync_all_visibility(scene, frame=frame, sync_compositor=False)

    for idx, layer in enumerate(ml.layers):
        # Sync keyframed transform properties from layer -> Blender object
        sync_layer_transform_to_object(scene, layer, stack_index=idx)

        # Evaluate per-character text animators (only when not on background render thread to avoid curve/mesh races)
        if layer.layer_type == "TEXT" and layer.text_animator.enabled and not is_rendering:
            text_animators.evaluate_text_animator(scene, layer, frame)

        # Update animated trim paths on SHAPE layers
        if layer.layer_type == "SHAPE" and layer.stroke_object_ref is not None:
            sc = layer.stroke_object_ref.data
            if sc is not None and hasattr(sc, "bevel_factor_start"):
                t0 = max(0.0, min(1.0, layer.trim_start / 100.0))
                t1 = max(0.0, min(1.0, layer.trim_end / 100.0))
                if t1 < t0:
                    t0, t1 = t1, t0
                sc.bevel_factor_start = t0
                sc.bevel_factor_end = t1

        # Update animated Write-On & Track Matte mask on GREASE_PENCIL layers
        if layer.layer_type == "GREASE_PENCIL":
            from . import gp_paint
            gp_paint.sync_gp_layer(scene, layer, update_mask=True)

        # Recursively evaluate nested Pre-Comp at its time-shifted local frame!
        if layer.layer_type == "PRECOMP" and layer.precomp_scene is not None:
            child_scene = layer.precomp_scene
            child_frame = int(child_scene.frame_start + (frame - layer.in_frame))
            _eval_scene_at_frame(child_scene, child_frame, visited, is_rendering=is_rendering)

        # Update time/opacity uniforms inside shader nodes without destructive node-tree rebuilds during render
        from . import effects_engine
        effects_engine.update_layer_material_frame(scene, layer, frame, is_rendering=is_rendering)

    from . import effects_engine
    effects_engine.sync_adjustment_compositor_for_frame(scene, frame, is_rendering=is_rendering)


_PERSISTENT = getattr(getattr(bpy.app, "handlers", None), "persistent", lambda fn: fn)
_FRAME_EVAL_GUARD = False
_IS_RENDERING = False
_IS_UNDOING = False


def is_render_active() -> bool:
    """Return True whenever Blender is actively executing a render job (prevents UI/depsgraph thread crashes)."""
    if _IS_RENDERING:
        return True
    try:
        fn = getattr(bpy.app, "is_job_running", None)
        if callable(fn) and fn("RENDER"):
            return True
    except Exception:
        pass
    return False


def set_render_active(active: bool) -> None:
    global _IS_RENDERING
    _IS_RENDERING = bool(active)


def is_undo_active() -> bool:
    """Return True while Blender is reloading bMain during Undo/Redo/File Load."""
    return _IS_UNDOING


def set_undo_active(active: bool) -> None:
    global _IS_UNDOING
    _IS_UNDOING = bool(active)


def clear_all_runtime_caches() -> None:
    """Invalidate all module-level caches that may hold stale references/signatures across Undo/Redo/Load."""
    for mod_name, attr_name in (
        ("fx_extras", "_GHOST_CACHE"),
        ("fx_extras", "_LAST_SIG"),
        ("effects_engine", "_LAST_COMP_SIG"),
        ("masks_engine", "_MASK_IMG_SIG"),
        ("gp_paint", "_MASK_SIG_CACHE"),
        ("panel_layout", "_LAYOUT_CACHE"),
        ("project_folders", "_TREE_CACHE"),
        ("gpu_timeline", "_TIMELINE_EXPANDED_EFFECTS"),
    ):
        try:
            mod = __import__(f"{__package__}.{mod_name}", fromlist=[mod_name])
            obj = getattr(mod, attr_name, None)
            if obj is not None and hasattr(obj, "clear"):
                obj.clear()
        except Exception:
            pass
    try:
        from . import gpu_viewer
        gpu_viewer._LAST_CLICK["time"] = 0.0
        gpu_viewer._LAST_CLICK["layer_index"] = -1
    except Exception:
        pass
    try:
        from . import workspace_ui
        workspace_ui.clear_transient_ui_state()
    except Exception:
        pass
    try:
        from . import ram_cache
        ram_cache.clear_all_caches()
    except Exception:
        pass


def push_undo_step(message: str = "Motion Studio Action") -> bool:
    """Safely record a Blender Undo step for edits performed inside Motion Studio's modal UI."""
    if is_render_active() or _IS_UNDOING:
        return False
    try:
        ed = getattr(getattr(bpy, "ops", None), "ed", None)
        if ed is not None and hasattr(ed, "undo_push"):
            ed.undo_push(message=str(message or "Motion Studio Action"))
            return True
    except Exception:
        pass
    return False


@_PERSISTENT
def on_render_init(scene, depsgraph=None):
    global _IS_RENDERING
    _IS_RENDERING = True


@_PERSISTENT
def on_render_pre(scene, depsgraph=None):
    global _IS_RENDERING
    _IS_RENDERING = True


@_PERSISTENT
def on_render_complete(scene, depsgraph=None):
    global _IS_RENDERING
    _IS_RENDERING = False
    try:
        from . import ram_cache
        if ram_cache.is_capturing_frame():
            return
    except Exception:
        pass
    try:
        from . import exporter
        exporter.notify_render_finished(cancelled=False)
    except Exception:
        pass


@_PERSISTENT
def on_render_cancel(scene, depsgraph=None):
    global _IS_RENDERING
    _IS_RENDERING = False
    try:
        from . import ram_cache
        if ram_cache.is_capturing_frame():
            return
    except Exception:
        pass
    try:
        from . import exporter
        exporter.notify_render_finished(cancelled=True)
    except Exception:
        pass


@_PERSISTENT
def on_undo_pre(scene=None, depsgraph=None):
    """Pause GPU draw handlers and clear transient UI state BEFORE Blender reloads bMain on Undo/Redo/Load."""
    global _IS_UNDOING
    _IS_UNDOING = True
    try:
        from . import workspace_ui
        workspace_ui.on_before_undo_or_load()
    except Exception:
        pass


@_PERSISTENT
def on_undo_post(scene=None, depsgraph=None):
    """Clear stale caches and safely restore Motion Studio after Blender finishes Undo/Redo."""
    global _IS_UNDOING
    clear_all_runtime_caches()
    _IS_UNDOING = False
    try:
        from . import workspace_ui
        workspace_ui.on_after_undo()
    except Exception:
        pass


@_PERSISTENT
def on_load_pre(filepath=None):
    global _IS_UNDOING, _IS_RENDERING
    _IS_UNDOING = True
    _IS_RENDERING = False
    try:
        from . import workspace_ui
        workspace_ui.on_before_undo_or_load()
    except Exception:
        pass


@_PERSISTENT
def on_load_post(filepath=None):
    global _IS_UNDOING
    clear_all_runtime_caches()
    _IS_UNDOING = False


@_PERSISTENT
def on_frame_change_post(scene, depsgraph=None):
    """Evaluate frame-driven layer visibility, transforms, text animators, shape trim, masks, shader time, and Pre-Comps."""
    global _FRAME_EVAL_GUARD
    if _FRAME_EVAL_GUARD or _IS_UNDOING or scene is None or not hasattr(scene, "motion_layers"):
        return
    ml = scene.motion_layers
    rendering = is_render_active()

    # Record live playback FPS tick whenever Blender's screen playback advances frames
    if not rendering:
        try:
            scr = getattr(bpy.context, "screen", None)
            if scr is not None and getattr(scr, "is_animation_playing", False):
                from . import ram_cache
                if not ram_cache.is_caching() and not ram_cache.is_ram_playing():
                    ram_cache.record_frame_tick(scene.frame_current, ram_cache.get_target_fps(scene), source="LIVE")
        except Exception:
            pass

    if len(ml.layers) == 0:
        return
    _FRAME_EVAL_GUARD = True
    try:
        _eval_scene_at_frame(scene, scene.frame_current, set(), is_rendering=rendering)
        # Push updated object transforms/visibility into the evaluated depsgraph during interactive playback ONLY!
        # CRITICAL: NEVER call depsgraph.update() or view_layer.update() during an active render — calling it on
        # Blender's background render thread inside frame_change_post causes C++ segfaults / access violations!
        if not rendering:
            if depsgraph is not None and hasattr(depsgraph, "update"):
                try:
                    depsgraph.update()
                except Exception:
                    pass
            else:
                try:
                    vl = getattr(bpy.context, "view_layer", None)
                    if vl is not None and hasattr(vl, "update"):
                        vl.update()
                except Exception:
                    pass
    finally:
        _FRAME_EVAL_GUARD = False


_HANDLER_SPECS = (
    ("frame_change_post", on_frame_change_post),
    ("render_init", on_render_init),
    ("render_pre", on_render_pre),
    ("render_complete", on_render_complete),
    ("render_cancel", on_render_cancel),
    ("undo_pre", on_undo_pre),
    ("undo_post", on_undo_post),
    ("redo_pre", on_undo_pre),
    ("redo_post", on_undo_post),
    ("load_pre", on_load_pre),
    ("load_post", on_load_post),
)


def register_handlers():
    handlers = getattr(bpy.app, "handlers", None)
    if handlers is None:
        return
    for list_name, fn in _HANDLER_SPECS:
        hlist = getattr(handlers, list_name, None)
        if hlist is not None and fn not in hlist:
            hlist.append(fn)


def unregister_handlers():
    global _IS_RENDERING, _IS_UNDOING
    _IS_RENDERING = False
    _IS_UNDOING = False
    handlers = getattr(bpy.app, "handlers", None)
    if handlers is None:
        return
    for list_name, fn in _HANDLER_SPECS:
        hlist = getattr(handlers, list_name, None)
        if hlist is not None and fn in hlist:
            hlist.remove(fn)
