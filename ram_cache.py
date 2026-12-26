# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style RAM Preview Frame Cache & Live Realtime Frame Rate Indicator.

Provides:
- Progressive non-blocking Work Area caching into compact RGBA8 RAM + VRAM GPUTextures
- Locked-FPS GPU texture playback (bypasses EEVEE / Compositor / Depsgraph on cached frames)
- Automatic scene-signature invalidation whenever layers, effects, masks, text, or keyframes change
- Configurable RAM budget with LRU eviction and crash-safe cleanup on undo / load / render / exit
- Rolling-window realtime FPS meter with After Effects '(realtime)' / '(NOT realtime)' classification
"""

import array
from collections import deque
import os
import tempfile
import time

import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from . import compat, fx_extras


# ---------------------------------------------------------------------------
# Per-Scene RAM Cache Storage & State
# ---------------------------------------------------------------------------

# scene_name -> {
#   "sig": tuple | None,
#   "frames": dict[int, dict],  # frame -> {"w", "h", "rgba", "tex", "bytes", "ts"}
#   "total_bytes": int,
# }
_SCENE_CACHES: dict[str, dict] = {}

_CACHE_STATE = {
    "caching": False,
    "scene_name": "",
    "queue": [],            # list[int] remaining frames to cache
    "range_start": 1,
    "range_end": 120,
    "current_frame": -1,
    "total_target": 0,
    "auto_play": True,
    "capturing_now": False,
    "timer_registered": False,
}

_RAM_PLAYBACK = {
    "active": False,
    "scene_name": "",
    "range_start": 1,
    "range_end": 120,
    "start_time": 0.0,
    "start_frame": 1,
    "current_frame": 1,
    "target_fps": 30.0,
    "timer_registered": False,
}

# Rolling-window live FPS meter (tracks BOTH RAM Playback and standard live Blender playback!)
_FPS_STATE = {
    "samples": deque(maxlen=24),   # (monotonic_ts, frame_int)
    "last_frame": None,
    "actual_fps": 0.0,
    "target_fps": 30.0,
    "source": "IDLE",              # "IDLE" | "RAM" | "LIVE" | "CACHING"
    "last_update_ts": 0.0,
}

_IMAGE_SHADER = None
_CACHE_TMP_DIR = None


def _get_cache_tmp_dir() -> str:
    global _CACHE_TMP_DIR
    if _CACHE_TMP_DIR is None:
        _CACHE_TMP_DIR = os.path.join(tempfile.gettempdir(), f"motion_layers_ram_cache_{os.getpid()}")
    os.makedirs(_CACHE_TMP_DIR, exist_ok=True)
    return _CACHE_TMP_DIR


def _get_scene_store(scene_name: str) -> dict:
    store = _SCENE_CACHES.get(scene_name)
    if store is None:
        store = {"sig": None, "frames": {}, "total_bytes": 0}
        _SCENE_CACHES[scene_name] = store
    return store


def get_work_area_range(scene: bpy.types.Scene) -> tuple[int, int]:
    """Return inclusive (start_frame, end_frame) for the active Work Area or full composition."""
    if scene is None:
        return (1, 120)
    if getattr(scene, "use_preview_range", False):
        f0 = int(getattr(scene, "frame_preview_start", scene.frame_start))
        f1 = int(getattr(scene, "frame_preview_end", scene.frame_end))
    else:
        f0 = int(getattr(scene, "frame_start", 1))
        f1 = int(getattr(scene, "frame_end", 120))
    if f1 < f0:
        f0, f1 = f1, f0
    return (f0, f1)


def get_target_fps(scene: bpy.types.Scene) -> float:
    """Return exact floating-point composition frame rate (fps / fps_base)."""
    if scene is None or not hasattr(scene, "render"):
        return 30.0
    fps = float(getattr(scene.render, "fps", 30) or 30)
    fps_base = float(getattr(scene.render, "fps_base", 1.0) or 1.0)
    return max(1.0, fps / max(1e-4, fps_base))


def get_ram_limit_bytes(scene: bpy.types.Scene | None) -> int:
    mb = 512
    if scene is not None and hasattr(scene, "motion_layers"):
        mb = int(getattr(scene.motion_layers, "ram_cache_limit_mb", 512) or 512)
    return max(64, min(8192, mb)) * 1024 * 1024


# ---------------------------------------------------------------------------
# Smart Scene Signature & Auto-Invalidation
# ---------------------------------------------------------------------------

def _hash_action_fcurves(id_data) -> tuple:
    """Compact deterministic hash of all keyframe coordinates & handles on an ID."""
    fcurves = compat.get_action_fcurves(id_data)
    if not fcurves:
        return ()
    out = []
    for fc in fcurves:
        pts = tuple(
            (round(float(kp.co.x), 3), round(float(kp.co.y), 4), getattr(kp, "interpolation", ""))
            for kp in getattr(fc, "keyframe_points", ())
        )
        out.append((getattr(fc, "data_path", ""), int(getattr(fc, "array_index", 0)), pts))
    return tuple(out)


def compute_scene_cache_signature(scene: bpy.types.Scene) -> tuple:
    """Compute a fast signature of all scene/layer/effect/mask/keyframe settings that affect rendered pixels."""
    if scene is None or not hasattr(scene, "motion_layers"):
        return ()
    ml = scene.motion_layers
    r = scene.render
    cs = getattr(scene, "view_settings", None)
    scene_sig = (
        int(getattr(r, "resolution_x", 1920)),
        int(getattr(r, "resolution_y", 1080)),
        int(getattr(r, "resolution_percentage", 100)),
        int(getattr(r, "fps", 30)),
        round(float(getattr(r, "fps_base", 1.0)), 4),
        bool(getattr(r, "film_transparent", False)),
        str(getattr(r, "engine", "")),
        str(getattr(ml, "color_depth_bpc", "8")),
        str(getattr(cs, "view_transform", "")) if cs is not None else "",
        _hash_action_fcurves(scene),
    )

    layer_sigs = []
    for lyr in ml.layers:
        masks_sig = tuple(
            (
                m.enabled, m.shape_type, m.mode, m.inverted,
                round(float(m.opacity), 3), round(float(m.feather), 4),
                round(float(m.expansion), 4), round(float(m.roundness), 4),
                int(m.sides),
                tuple(round(float(v), 4) for v in m.position),
                tuple(round(float(v), 4) for v in m.size),
                round(float(m.rotation), 3),
                str(getattr(m, "path_json", "")),
                str(getattr(m, "path_keyframes_json", "")),
            )
            for m in getattr(lyr, "masks", ())
        )
        ta = getattr(lyr, "text_animator", None)
        ta_sig = (
            bool(ta.enabled), str(ta.preset), int(ta.start_frame), int(ta.duration_frames),
            round(float(ta.stagger), 3), round(float(ta.amplitude), 3),
            round(float(ta.range_start), 2), round(float(ta.range_end), 2),
            round(float(ta.range_offset), 2), round(float(ta.wave_frequency), 3),
            round(float(ta.tracking), 3),
        ) if ta is not None else ()
        obj_anim = _hash_action_fcurves(lyr.object_ref) if getattr(lyr, "object_ref", None) is not None else ()
        layer_sigs.append((
            lyr.uid, lyr.layer_type, bool(lyr.visible), bool(lyr.solo),
            int(lyr.in_frame), int(lyr.out_frame),
            bool(lyr.is_3d), str(lyr.blend_mode),
            str(getattr(lyr, "track_matte_type", "NONE")),
            str(getattr(lyr, "track_matte_layer_uid", "")),
            str(getattr(lyr, "parent_layer_uid", "")),
            tuple(round(float(v), 4) for v in lyr.position),
            tuple(round(float(v), 4) for v in lyr.scale),
            tuple(round(float(v), 4) for v in lyr.rotation),
            tuple(round(float(v), 4) for v in getattr(lyr, "anchor_point", (0.0, 0.0, 0.0))),
            round(float(lyr.opacity), 3),
            str(getattr(lyr, "text_body", "")), round(float(getattr(lyr, "text_size", 1.0)), 4),
            str(getattr(lyr, "text_font_path", "")),
            bool(getattr(lyr, "text_bold", False)),
            bool(getattr(lyr, "text_italic", False)),
            bool(getattr(lyr, "text_underline", False)),
            bool(getattr(lyr, "text_all_caps", False)),
            bool(getattr(lyr, "text_small_caps", False)),
            tuple(round(float(c), 4) for c in getattr(lyr, "text_color", ())),
            tuple(round(float(c), 4) for c in getattr(lyr, "fill_color", ())),
            tuple(round(float(c), 4) for c in getattr(lyr, "stroke_color", ())),
            tuple(round(float(c), 4) for c in getattr(lyr, "solid_color", ())),
            round(float(getattr(lyr, "stroke_width", 0.0)), 4),
            round(float(getattr(lyr, "trim_start", 0.0)), 3),
            round(float(getattr(lyr, "trim_end", 100.0)), 3),
            fx_extras.effects_signature(lyr),
            masks_sig,
            ta_sig,
            obj_anim,
        ))
    return (scene_sig, tuple(layer_sigs))


def validate_cache(scene: bpy.types.Scene) -> bool:
    """Validate cached frames against the live scene signature; purge automatically if anything changed.

    Returns True if cache remained valid, False if it was invalidated.
    """
    if scene is None:
        return True
    store = _SCENE_CACHES.get(scene.name)
    if store is None or not store["frames"]:
        return True
    cur_sig = compute_scene_cache_signature(scene)
    if store["sig"] is not None and store["sig"] != cur_sig:
        clear_scene_cache(scene.name)
        return False
    store["sig"] = cur_sig
    return True


def invalidate_scene(scene_name: str | None = None) -> None:
    """Explicitly invalidate cached frames for a scene (or all scenes if None)."""
    if scene_name is None:
        clear_all_caches()
    else:
        clear_scene_cache(scene_name)


def clear_scene_cache(scene_name: str) -> None:
    """Free all cached frames and GPU textures for one scene."""
    if _CACHE_STATE["caching"] and _CACHE_STATE["scene_name"] == scene_name:
        stop_caching()
    if _RAM_PLAYBACK["active"] and _RAM_PLAYBACK["scene_name"] == scene_name:
        stop_ram_playback(sync_scene_frame=False)
    store = _SCENE_CACHES.pop(scene_name, None)
    if store is not None:
        for entry in store["frames"].values():
            entry["tex"] = None
            entry["rgba"] = None
        store["frames"].clear()
        store["total_bytes"] = 0


def clear_all_caches() -> None:
    """Stop caching & RAM playback and free every cached frame & GPU texture (safe for undo/load/exit)."""
    stop_caching()
    stop_ram_playback(sync_scene_frame=False)
    for sc_name in list(_SCENE_CACHES.keys()):
        store = _SCENE_CACHES.pop(sc_name, None)
        if store is not None:
            for entry in store["frames"].values():
                entry["tex"] = None
                entry["rgba"] = None
            store["frames"].clear()
            store["total_bytes"] = 0
    reset_fps_meter()


# ---------------------------------------------------------------------------
# Cache Storage Helpers (LRU Budget + Lazy GPU Texture Upload)
# ---------------------------------------------------------------------------

def _evict_to_budget(store: dict, budget_bytes: int, protect_frame: int | None = None) -> None:
    frames = store["frames"]
    while store["total_bytes"] > budget_bytes and len(frames) > 1:
        # Evict oldest-accessed frame (never evict the frame just written)
        cand_f = None
        cand_ts = float("inf")
        for f, entry in frames.items():
            if f == protect_frame:
                continue
            if entry["ts"] < cand_ts:
                cand_ts = entry["ts"]
                cand_f = f
        if cand_f is None:
            break
        removed = frames.pop(cand_f, None)
        if removed is not None:
            store["total_bytes"] = max(0, store["total_bytes"] - int(removed["bytes"]))
            removed["tex"] = None
            removed["rgba"] = None


def store_cached_frame(scene: bpy.types.Scene, frame: int, width: int, height: int, rgba_bytes: bytes | bytearray) -> None:
    """Store a compact RGBA8 frame in the scene RAM cache under the configured memory budget."""
    if scene is None or width <= 0 or height <= 0:
        return
    store = _get_scene_store(scene.name)
    if store["sig"] is None:
        store["sig"] = compute_scene_cache_signature(scene)
    f = int(frame)
    old = store["frames"].pop(f, None)
    if old is not None:
        store["total_bytes"] = max(0, store["total_bytes"] - int(old["bytes"]))
        old["tex"] = None
        old["rgba"] = None

    raw = bytes(rgba_bytes) if not isinstance(rgba_bytes, (bytes, bytearray)) else rgba_bytes
    nbytes = len(raw)
    store["frames"][f] = {
        "w": int(width),
        "h": int(height),
        "rgba": raw,
        "tex": None,
        "bytes": nbytes,
        "ts": time.monotonic(),
    }
    store["total_bytes"] += nbytes
    _evict_to_budget(store, get_ram_limit_bytes(scene), protect_frame=f)


def has_cached_frame(scene: bpy.types.Scene, frame: int) -> bool:
    if scene is None:
        return False
    store = _SCENE_CACHES.get(scene.name)
    return bool(store is not None and int(frame) in store["frames"])


def get_cached_frame_set(scene: bpy.types.Scene) -> set[int]:
    if scene is None:
        return set()
    store = _SCENE_CACHES.get(scene.name)
    if store is None:
        return set()
    return set(store["frames"].keys())


def get_cached_frame_runs(scene: bpy.types.Scene) -> list[tuple[int, int]]:
    """Return sorted contiguous inclusive (start_frame, end_frame) runs of cached frames for the Timeline green bar."""
    fset = get_cached_frame_set(scene)
    if not fset:
        return []
    ordered = sorted(fset)
    runs = []
    r0 = prev = ordered[0]
    for f in ordered[1:]:
        if f == prev + 1:
            prev = f
        else:
            runs.append((r0, prev))
            r0 = prev = f
    runs.append((r0, prev))
    return runs


def is_work_area_cached(scene: bpy.types.Scene) -> bool:
    if scene is None:
        return False
    f0, f1 = get_work_area_range(scene)
    if f1 < f0:
        return False
    store = _SCENE_CACHES.get(scene.name)
    if store is None or len(store["frames"]) < (f1 - f0 + 1):
        return False
    frames = store["frames"]
    return all(f in frames for f in range(f0, f1 + 1))


def get_cache_stats(scene: bpy.types.Scene) -> dict:
    """Return live RAM cache stats for UI display (Preview panel, Info panel, Viewer badge)."""
    f0, f1 = get_work_area_range(scene)
    work_total = max(1, f1 - f0 + 1)
    store = _SCENE_CACHES.get(scene.name) if scene is not None else None
    frames = store["frames"] if store is not None else {}
    cached_in_work = sum(1 for f in frames if f0 <= f <= f1)
    total_mb = (store["total_bytes"] / (1024.0 * 1024.0)) if store is not None else 0.0
    limit_mb = get_ram_limit_bytes(scene) / (1024.0 * 1024.0)
    return {
        "cached_count": len(frames),
        "cached_in_work": cached_in_work,
        "work_total": work_total,
        "work_start": f0,
        "work_end": f1,
        "ram_mb": total_mb,
        "limit_mb": limit_mb,
        "is_caching": is_caching() and (_CACHE_STATE["scene_name"] == (scene.name if scene else "")),
        "caching_frame": _CACHE_STATE["current_frame"] if is_caching() else -1,
        "is_ram_playing": is_ram_playing() and (_RAM_PLAYBACK["scene_name"] == (scene.name if scene else "")),
    }


def is_caching() -> bool:
    return bool(_CACHE_STATE["caching"])


def is_capturing_frame() -> bool:
    return bool(_CACHE_STATE["capturing_now"])


def is_ram_playing() -> bool:
    return bool(_RAM_PLAYBACK["active"])


def get_display_frame(scene: bpy.types.Scene) -> int:
    """Return the active playhead frame (RAM Playback frame while RAM-playing, else scene.frame_current)."""
    if scene is None:
        return 1
    if _RAM_PLAYBACK["active"] and _RAM_PLAYBACK["scene_name"] == scene.name:
        return int(_RAM_PLAYBACK["current_frame"])
    return int(scene.frame_current)


# ---------------------------------------------------------------------------
# GPU Texture Upload & Camera-Locked Quad Blit (< 0.2ms per frame!)
# ---------------------------------------------------------------------------

def _get_image_shader():
    global _IMAGE_SHADER
    if _IMAGE_SHADER is None and gpu is not None:
        _IMAGE_SHADER = compat.get_builtin_shader("IMAGE")
    return _IMAGE_SHADER


def _ensure_gpu_texture(entry: dict):
    """Lazily upload RGBA8 bytes to a Blender gpu.types.GPUTexture."""
    if entry.get("tex") is not None:
        return entry["tex"]
    if gpu is None or not hasattr(gpu, "types") or not hasattr(gpu.types, "GPUTexture"):
        return None
    raw = entry.get("rgba")
    w, h = int(entry.get("w", 0)), int(entry.get("h", 0))
    if not raw or w <= 0 or h <= 0:
        return None
    try:
        buf = gpu.types.Buffer("UBYTE", w * h * 4, raw)
        tex = gpu.types.GPUTexture((w, h), format="RGBA8", data=buf)
        entry["tex"] = tex
        return tex
    except Exception:
        try:
            # Fallback via FLOAT buffer if a backend rejects UBYTE upload
            fbuf = gpu.types.Buffer("FLOAT", w * h * 4, [b * (1.0 / 255.0) for b in raw])
            tex = gpu.types.GPUTexture((w, h), format="RGBA8", data=fbuf)
            entry["tex"] = tex
            return tex
        except Exception:
            return None


def draw_cached_frame_in_viewer(scene: bpy.types.Scene, quad, ui_scale: float = 1.0) -> bool:
    """Draw the cached frame GPUTexture locked to the exact projected camera quad (tl, tr, br, bl).

    Returns True if a cached frame was drawn, False to let Blender's live viewport show through.
    """
    if scene is None or quad is None or gpu is None or batch_for_shader is None:
        return False
    ml = getattr(scene, "motion_layers", None)
    if ml is None or getattr(ml, "viewer_orbit_mode", False):
        return False

    # Draw cached GPU frame during locked RAM Playback, or optionally when scrubbing cached frames
    ram_active = (_RAM_PLAYBACK["active"] and _RAM_PLAYBACK["scene_name"] == scene.name)
    use_on_scrub = bool(getattr(ml, "ram_cache_use_on_scrub", True))
    if not ram_active and not use_on_scrub:
        return False

    # Validate cache lazily on non-RAM-playing frames so edits always show live immediately!
    if not ram_active and not is_caching():
        if not validate_cache(scene):
            return False

    store = _SCENE_CACHES.get(scene.name)
    if store is None:
        return False

    f = get_display_frame(scene)
    entry = store["frames"].get(f)
    if entry is None:
        return False

    entry["ts"] = time.monotonic()
    tex = _ensure_gpu_texture(entry)
    if tex is None:
        return False

    shader = _get_image_shader()
    if shader is None:
        return False

    tl, tr, br, bl = quad
    s = float(ui_scale)
    verts = (
        (bl[0] * s, bl[1] * s),
        (br[0] * s, br[1] * s),
        (tr[0] * s, tr[1] * s),
        (tl[0] * s, tl[1] * s),
    )
    uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))

    try:
        gpu.state.blend_set("ALPHA")
        batch = batch_for_shader(
            shader, "TRIS", {"pos": verts, "texCoord": uvs},
            indices=((0, 1, 2), (0, 2, 3)),
        )
        shader.bind()
        shader.uniform_sampler("image", tex)
        batch.draw(shader)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Frame Capture Engine (Captures Full EEVEE + Compositor + Masks cleanly)
# ---------------------------------------------------------------------------

def _image_pixels_to_rgba8(img) -> tuple[int, int, bytes]:
    """Read a Blender Image into compact RGBA8 bytes (numpy fast path + pure-Python fallback)."""
    w, h = int(img.size[0]), int(img.size[1])
    n = w * h * 4
    if n <= 0:
        return 0, 0, b""
    try:
        import numpy as np
        arr = np.empty(n, dtype=np.float32)
        img.pixels.foreach_get(arr)
        u8 = np.clip(arr * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        return w, h, u8.tobytes()
    except Exception:
        fbuf = array.array("f", [0.0]) * n
        img.pixels.foreach_get(fbuf)
        u8 = bytearray(n)
        for i, val in enumerate(fbuf):
            iv = int(val * 255.0 + 0.5)
            u8[i] = 0 if iv < 0 else (255 if iv > 255 else iv)
        return w, h, bytes(u8)


def capture_frame_to_cache(scene: bpy.types.Scene, frame: int) -> tuple[bool, str]:
    """Render and cache a single frame at the current Viewer resolution without altering user render settings."""
    if scene is None:
        return False, "No active scene"

    from . import exporter, layer_manager
    if layer_manager.is_render_active() or layer_manager.is_undo_active():
        return False, "Busy rendering or undoing"

    if getattr(scene, "camera", None) is None:
        try:
            layer_manager.get_comp_camera(scene)
        except Exception:
            pass
        if getattr(scene, "camera", None) is None:
            return False, "No active camera in composition"

    r = scene.render
    img_set = r.image_settings
    prefs_view = getattr(getattr(bpy.context, "preferences", None), "view", None)

    # Save user render & display settings so caching NEVER alters their export configuration
    saved_fp = r.filepath
    has_media_type = hasattr(img_set, "media_type")
    saved_media_type = getattr(img_set, "media_type", None) if has_media_type else None
    saved_fmt = img_set.file_format
    saved_cm = getattr(img_set, "color_mode", "RGBA")
    saved_cd = getattr(img_set, "color_depth", "8")
    saved_comp = getattr(img_set, "compression", 15)
    saved_use_ext = getattr(r, "use_file_extension", True)
    saved_use_overwrite = getattr(r, "use_overwrite", True)
    saved_use_placeholder = getattr(r, "use_placeholder", False)
    saved_lock = getattr(r, "use_lock_interface", False)
    saved_disp = getattr(prefs_view, "render_display_type", None) if prefs_view is not None else None

    # Switching away from FFMPEG and back resets ffmpeg.format (e.g. MPEG4 -> MKV) in Blender;
    # snapshot key ffmpeg fields so the user's video export settings remain 100% untouched.
    _FFMPEG_FIELDS = (
        "format",
        "codec",
        "constant_rate_factor",
        "ffmpeg_preset",
        "gopsize",
        "use_max_b_frames",
        "max_b_frames",
        "video_bitrate",
        "minrate",
        "maxrate",
        "buffersize",
        "muxrate",
        "packetsize",
        "audio_codec",
        "audio_bitrate",
        "audio_channels",
        "audio_mixrate",
        "audio_volume",
    )
    ffmpeg_obj = getattr(r, "ffmpeg", None)
    saved_ffmpeg = {}
    if ffmpeg_obj is not None:
        for attr in _FFMPEG_FIELDS:
            if hasattr(ffmpeg_obj, attr):
                try:
                    saved_ffmpeg[attr] = getattr(ffmpeg_obj, attr)
                except Exception:
                    pass

    tmp_path = os.path.join(_get_cache_tmp_dir(), f"ml_cache_f{int(frame):06d}.png")
    _CACHE_STATE["capturing_now"] = True
    try:
        scene.frame_set(int(frame))
        # Ensure live layers, masks, and compositor are evaluated at this exact frame
        layer_manager.on_frame_change_post(scene)

        # Switch to still IMAGE format safely across Blender 4.2-4.5 and 5.0+ (where media_type='VIDEO'
        # restricts file_format to ('FFMPEG',)).
        capture_ext = ".png"
        exporter.set_image_format_compat(img_set, "PNG")
        if str(getattr(img_set, "file_format", "")) != "PNG":
            for fallback_fmt, ext in (("TIFF", ".tif"), ("BMP", ".bmp"), ("OPEN_EXR", ".exr")):
                exporter.set_image_format_compat(img_set, fallback_fmt)
                if str(getattr(img_set, "file_format", "")) == fallback_fmt:
                    capture_ext = ext
                    break
        tmp_path = os.path.join(_get_cache_tmp_dir(), f"ml_cache_f{int(frame):06d}{capture_ext}")
        r.filepath = tmp_path

        if hasattr(r, "use_file_extension"):
            try:
                r.use_file_extension = True
            except Exception:
                pass
        if hasattr(r, "use_overwrite"):
            try:
                r.use_overwrite = True
            except Exception:
                pass
        if hasattr(r, "use_placeholder"):
            try:
                r.use_placeholder = False
            except Exception:
                pass
        if hasattr(img_set, "color_mode"):
            try:
                img_set.color_mode = "RGBA"
            except Exception:
                try:
                    img_set.color_mode = "RGB"
                except Exception:
                    pass
        if hasattr(img_set, "color_depth"):
            try:
                img_set.color_depth = "8"
            except Exception:
                pass
        if hasattr(img_set, "compression"):
            try:
                img_set.compression = 0  # Uncompressed PNG for fastest disk round-trip
            except Exception:
                pass
        if hasattr(r, "use_lock_interface"):
            r.use_lock_interface = True
        if prefs_view is not None and saved_disp is not None:
            try:
                prefs_view.render_display_type = "NONE"
            except Exception:
                pass

        bpy.ops.render.render(write_still=True)

        if not os.path.isfile(tmp_path):
            return False, f"Frame {frame} render produced no output"

        loaded = bpy.data.images.load(tmp_path, check_existing=False)
        try:
            w, h, raw = _image_pixels_to_rgba8(loaded)
        finally:
            try:
                bpy.data.images.remove(loaded)
            except Exception:
                pass
            try:
                os.remove(tmp_path)
            except Exception:
                pass

        if w <= 0 or h <= 0 or not raw:
            return False, f"Frame {frame} empty pixel buffer"

        store_cached_frame(scene, int(frame), w, h, raw)
        return True, f"Cached frame {frame} ({w}x{h})"
    except Exception as exc:
        return False, f"Cache error on F{frame}: {exc}"
    finally:
        _CACHE_STATE["capturing_now"] = False
        r.filepath = saved_fp
        # Restore media_type BEFORE file_format so Blender 5.0+ accepts FFMPEG / MULTI_LAYER_IMAGE again
        if has_media_type and saved_media_type is not None:
            try:
                img_set.media_type = saved_media_type
            except Exception:
                pass
        try:
            img_set.file_format = saved_fmt
        except Exception:
            exporter.set_image_format_compat(img_set, saved_fmt)
        if ffmpeg_obj is not None and saved_ffmpeg:
            for attr, val in saved_ffmpeg.items():
                try:
                    setattr(ffmpeg_obj, attr, val)
                except Exception:
                    pass
        if hasattr(img_set, "color_mode"):
            try:
                img_set.color_mode = saved_cm
            except Exception:
                pass
        if hasattr(img_set, "color_depth"):
            try:
                img_set.color_depth = saved_cd
            except Exception:
                pass
        if hasattr(img_set, "compression"):
            try:
                img_set.compression = saved_comp
            except Exception:
                pass
        if hasattr(r, "use_file_extension"):
            try:
                r.use_file_extension = saved_use_ext
            except Exception:
                pass
        if hasattr(r, "use_overwrite"):
            try:
                r.use_overwrite = saved_use_overwrite
            except Exception:
                pass
        if hasattr(r, "use_placeholder"):
            try:
                r.use_placeholder = saved_use_placeholder
            except Exception:
                pass
        if hasattr(r, "use_lock_interface"):
            try:
                r.use_lock_interface = saved_lock
            except Exception:
                pass
        if prefs_view is not None and saved_disp is not None:
            try:
                prefs_view.render_display_type = saved_disp
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Progressive Non-Blocking Caching Timer & Locked-FPS RAM Playback Timer
# ---------------------------------------------------------------------------

def _get_scene_by_name(name: str):
    if not name:
        return None
    scenes = getattr(bpy.data, "scenes", None)
    if scenes is None:
        return getattr(bpy.context, "scene", None)
    return scenes.get(name) if hasattr(scenes, "get") else None


def _caching_timer_step():
    from . import workspace_ui

    if not _CACHE_STATE["caching"]:
        _CACHE_STATE["timer_registered"] = False
        return None

    scene = _get_scene_by_name(_CACHE_STATE["scene_name"])
    if scene is None or not hasattr(scene, "motion_layers") or not scene.motion_layers.is_studio_mode:
        stop_caching()
        return None

    if not _CACHE_STATE["queue"]:
        f0, f1 = _CACHE_STATE["range_start"], _CACHE_STATE["range_end"]
        auto_play = _CACHE_STATE["auto_play"]
        stop_caching()
        workspace_ui._UI_STATE.set_status(f"RAM Preview cached F{f0}-{f1} — playing realtime!")
        if auto_play:
            start_ram_playback(scene, start_frame=f0)
        workspace_ui._tag_redraw_all()
        return None

    next_f = _CACHE_STATE["queue"].pop(0)
    _CACHE_STATE["current_frame"] = next_f

    ok, msg = capture_frame_to_cache(scene, next_f)
    if not ok:
        stop_caching()
        workspace_ui._UI_STATE.set_status(msg)
        workspace_ui._tag_redraw_all()
        return None

    st = get_cache_stats(scene)
    _FPS_STATE["source"] = "CACHING"
    _FPS_STATE["target_fps"] = get_target_fps(scene)
    _FPS_STATE["last_update_ts"] = time.monotonic()
    workspace_ui._UI_STATE.set_status(
        f"RAM Preview: Caching F{next_f} ({st['cached_in_work']}/{st['work_total']} · {st['ram_mb']:.0f} MB) — Esc to cancel"
    )
    workspace_ui._tag_redraw_all()

    if not _CACHE_STATE["queue"]:
        f0, f1 = _CACHE_STATE["range_start"], _CACHE_STATE["range_end"]
        auto_play = _CACHE_STATE["auto_play"]
        stop_caching()
        workspace_ui._UI_STATE.set_status(f"RAM Preview ready ({st['cached_in_work']}f · {st['ram_mb']:.0f} MB) — playing realtime!")
        if auto_play:
            start_ram_playback(scene, start_frame=f0)
        workspace_ui._tag_redraw_all()
        return None

    return 0.005


def _register_timer_once(fn, first_interval: float) -> bool:
    timers = getattr(bpy.app, "timers", None)
    if timers is None or not hasattr(timers, "register") or getattr(bpy.app, "background", False):
        return False
    try:
        if hasattr(timers, "is_registered") and timers.is_registered(fn):
            return True
    except Exception:
        pass
    try:
        timers.register(fn, first_interval=first_interval)
        return True
    except Exception:
        return False


def _unregister_timer_safe(fn) -> None:
    timers = getattr(bpy.app, "timers", None)
    if timers is None or not hasattr(timers, "unregister"):
        return
    try:
        if not hasattr(timers, "is_registered") or timers.is_registered(fn):
            timers.unregister(fn)
    except Exception:
        pass


def start_ram_preview(context=None, auto_play: bool = True) -> tuple[bool, str]:
    """Start progressive RAM Preview caching for the Work Area, then play back at locked realtime FPS."""
    from . import workspace_ui

    scene = (context.scene if (context and getattr(context, "scene", None)) else getattr(bpy.context, "scene", None))
    if scene is None:
        return False, "No active composition"

    # Stop any live Blender animation playback before caching
    win = workspace_ui._get_active_window(context)
    if win is not None and win.screen is not None and getattr(win.screen, "is_animation_playing", False):
        workspace_ui.toggle_playback(context)

    if is_ram_playing():
        stop_ram_playback(sync_scene_frame=True)

    validate_cache(scene)
    f0, f1 = get_work_area_range(scene)
    store = _get_scene_store(scene.name)
    store["sig"] = compute_scene_cache_signature(scene)

    missing = [f for f in range(f0, f1 + 1) if f not in store["frames"]]
    if not missing:
        if auto_play:
            start_ram_playback(scene, start_frame=int(scene.frame_current))
            return True, f"Playing cached RAM Preview (F{f0}-F{f1}) at {get_target_fps(scene):.0f} fps"
        return True, f"Work Area F{f0}-F{f1} already cached"

    _CACHE_STATE.update({
        "caching": True,
        "scene_name": scene.name,
        "queue": missing,
        "range_start": f0,
        "range_end": f1,
        "current_frame": missing[0],
        "total_target": len(missing),
        "auto_play": bool(auto_play),
    })
    _FPS_STATE["source"] = "CACHING"
    _FPS_STATE["target_fps"] = get_target_fps(scene)

    _CACHE_STATE["timer_registered"] = _register_timer_once(_caching_timer_step, first_interval=0.01)

    workspace_ui._tag_redraw_all()
    return True, f"Caching {len(missing)} frame(s) (F{f0}-F{f1})..."


def stop_caching() -> None:
    _CACHE_STATE["caching"] = False
    _CACHE_STATE["queue"] = []
    _CACHE_STATE["current_frame"] = -1
    _CACHE_STATE["timer_registered"] = False
    _unregister_timer_safe(_caching_timer_step)
    if _FPS_STATE["source"] == "CACHING":
        _FPS_STATE["source"] = "IDLE"


def _ram_playback_timer_step():
    from . import workspace_ui

    if not _RAM_PLAYBACK["active"]:
        _RAM_PLAYBACK["timer_registered"] = False
        return None

    scene = _get_scene_by_name(_RAM_PLAYBACK["scene_name"])
    if scene is None or not hasattr(scene, "motion_layers") or not scene.motion_layers.is_studio_mode:
        stop_ram_playback(sync_scene_frame=False)
        return None

    f0 = _RAM_PLAYBACK["range_start"]
    f1 = _RAM_PLAYBACK["range_end"]
    span = max(1, f1 - f0 + 1)
    target_fps = max(1.0, _RAM_PLAYBACK["target_fps"])

    now = time.perf_counter()
    elapsed = max(0.0, now - _RAM_PLAYBACK["start_time"])
    offset = int(elapsed * target_fps)
    start_off = max(0, min(span - 1, _RAM_PLAYBACK["start_frame"] - f0))
    new_f = f0 + ((start_off + offset) % span)

    if new_f != _RAM_PLAYBACK["current_frame"]:
        _RAM_PLAYBACK["current_frame"] = new_f
        record_frame_tick(new_f, target_fps, source="RAM", now=now)
        workspace_ui._tag_redraw_all()

    return max(0.002, 0.45 / target_fps)


def start_ram_playback(scene: bpy.types.Scene, start_frame: int | None = None) -> bool:
    """Start locked-FPS GPU RAM Playback across the cached Work Area."""
    if scene is None:
        return False
    f0, f1 = get_work_area_range(scene)
    sf = int(scene.frame_current if start_frame is None else start_frame)
    if sf < f0 or sf > f1:
        sf = f0
    target_fps = get_target_fps(scene)
    now = time.perf_counter()

    _RAM_PLAYBACK.update({
        "active": True,
        "scene_name": scene.name,
        "range_start": f0,
        "range_end": f1,
        "start_time": now,
        "start_frame": sf,
        "current_frame": sf,
        "target_fps": target_fps,
    })
    reset_fps_meter(target_fps=target_fps, source="RAM")
    record_frame_tick(sf, target_fps, source="RAM", now=now)

    _RAM_PLAYBACK["timer_registered"] = _register_timer_once(
        _ram_playback_timer_step, first_interval=max(0.002, 0.45 / target_fps)
    )
    return True


def stop_ram_playback(sync_scene_frame: bool = True) -> int:
    """Stop locked-FPS RAM Playback and optionally snap Blender's playhead to the exact stopped frame."""
    was_active = _RAM_PLAYBACK["active"]
    stopped_f = int(_RAM_PLAYBACK["current_frame"])
    sc_name = _RAM_PLAYBACK["scene_name"]
    _RAM_PLAYBACK["active"] = False
    _RAM_PLAYBACK["timer_registered"] = False
    _unregister_timer_safe(_ram_playback_timer_step)

    if was_active and _FPS_STATE["source"] == "RAM":
        _FPS_STATE["source"] = "IDLE"

    if was_active and sync_scene_frame:
        scene = _get_scene_by_name(sc_name)
        if scene is not None:
            try:
                scene.frame_set(stopped_f)
            except Exception:
                pass
    return stopped_f


def toggle_ram_preview(context=None) -> tuple[bool, str]:
    """Toggle RAM Preview (Numpad 0): stops if caching/playing, else caches missing frames & plays realtime."""
    if is_caching():
        stop_caching()
        return False, "RAM Preview caching cancelled"
    if is_ram_playing():
        f = stop_ram_playback(sync_scene_frame=True)
        return False, f"RAM Preview paused at F{f}"
    return start_ram_preview(context, auto_play=True)


# ---------------------------------------------------------------------------
# After Effects-Style Live Frame Rate Indicator Meter
# ---------------------------------------------------------------------------

def reset_fps_meter(target_fps: float = 30.0, source: str = "IDLE") -> None:
    _FPS_STATE["samples"].clear()
    _FPS_STATE["last_frame"] = None
    _FPS_STATE["actual_fps"] = 0.0
    _FPS_STATE["target_fps"] = max(1.0, float(target_fps))
    _FPS_STATE["source"] = source
    _FPS_STATE["last_update_ts"] = time.perf_counter()


def record_frame_tick(frame: int, target_fps: float, source: str = "LIVE", now: float | None = None) -> float:
    """Record a frame transition during playback and update the rolling-window actual FPS."""
    ts = time.perf_counter() if now is None else float(now)
    f = int(frame)
    _FPS_STATE["target_fps"] = max(1.0, float(target_fps))
    _FPS_STATE["source"] = source
    _FPS_STATE["last_update_ts"] = ts

    samples = _FPS_STATE["samples"]
    if _FPS_STATE["last_frame"] == f and len(samples) > 0:
        return float(_FPS_STATE["actual_fps"])

    # If there was a long pause (> 1.5s), start a fresh measurement window
    if samples and (ts - samples[-1][0]) > 1.5:
        samples.clear()

    _FPS_STATE["last_frame"] = f
    samples.append((ts, f))

    if len(samples) >= 2:
        dt = samples[-1][0] - samples[0][0]
        if dt > 1e-4:
            # Count transitions (handles loop wrap-around cleanly!)
            n_steps = len(samples) - 1
            raw_fps = n_steps / dt
            # Clamp absurd bursts during synthetic unit tests or instant ticks
            _FPS_STATE["actual_fps"] = min(max(0.0, raw_fps), max(240.0, float(target_fps) * 2.0))
    return float(_FPS_STATE["actual_fps"])


def get_fps_status(scene: bpy.types.Scene, is_blender_playing: bool = False) -> dict:
    """Return After Effects-style live FPS readout state for Viewer Header, Info Panel, & Preview Panel."""
    target = get_target_fps(scene)
    caching = is_caching() and (_CACHE_STATE["scene_name"] == (scene.name if scene else ""))
    ram_playing = is_ram_playing() and (_RAM_PLAYBACK["scene_name"] == (scene.name if scene else ""))
    playing = bool(ram_playing or is_blender_playing)

    if caching:
        st = get_cache_stats(scene)
        return {
            "mode": "CACHING",
            "actual_fps": 0.0,
            "target_fps": target,
            "is_realtime": True,
            "label": f"Caching {st['cached_in_work']}/{st['work_total']}",
            "short_label": f"Cache {st['cached_in_work']}/{st['work_total']}",
            "info_label": f"Caching: {st['cached_in_work']}/{st['work_total']}f · {st['ram_mb']:.0f} MB",
        }

    if not playing:
        if _FPS_STATE["source"] in ("LIVE", "RAM"):
            _FPS_STATE["source"] = "IDLE"
        st = get_cache_stats(scene)
        c_txt = f" · RAM {st['cached_in_work']}/{st['work_total']}f" if st["cached_in_work"] > 0 else ""
        return {
            "mode": "IDLE",
            "actual_fps": 0.0,
            "target_fps": target,
            "is_realtime": True,
            "label": f"{target:.0f} fps{c_txt}",
            "short_label": f"{target:.0f} fps",
            "info_label": f"fps: {target:.1f} target{c_txt}",
        }

    actual = float(_FPS_STATE["actual_fps"])
    # On the very first frame of playback before 2 ticks arrive, show target cleanly
    if len(_FPS_STATE["samples"]) < 2:
        actual = target
    is_rt = actual >= (target * 0.94)
    rt_txt = "realtime" if is_rt else "NOT realtime"
    prefix = "RAM " if ram_playing else ""
    return {
        "mode": "RAM" if ram_playing else "LIVE",
        "actual_fps": actual,
        "target_fps": target,
        "is_realtime": is_rt,
        "label": f"{prefix}{actual:.1f}/{target:.0f} fps ({rt_txt})",
        "short_label": f"{prefix}{actual:.1f}/{target:.0f} fps",
        "info_label": f"fps: {actual:.1f} / {target:.1f} ({rt_txt})",
    }
