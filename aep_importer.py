# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Adobe After Effects Project (.aep binary RIFX & .aepx XML) importer for MotionLayers.

Parses After Effects project files directly in pure Python (zero external dependencies):
  - Binary .aep / .aet (big-endian RIFX / Egg! container)
  - XML .aepx (AfterEffectsProject XML with hex bdata chunks)

Imports into MotionLayers:
  - Project bit depth (8 / 16 / 32 bpc) & Project Bin folder organization
  - Compositions (resolution, fps, duration, background color) & nested Pre-Comps
  - Layers: Solid, Text (CoolType btdk), Shape, Image, Video, Null, Adjustment, Pre-Comp
  - Layer timing (In/Out), 3D switch, visibility/solo/lock, label color, blend modes, track mattes
  - Parenting hierarchies
  - Transforms (Anchor Point, Position, Scale, Rotation, Opacity) + animated Keyframes & Easing
  - Masks & 20+ mapped After Effects built-in Effects
  - Relative footage relinking (including AE Collect Files '(Footage)' folders)
  - Transparent import report for any missing media, expressions, or unmapped third-party plugins
"""

import json
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
import bpy


# ---------------------------------------------------------------------------
# Constants & After Effects -> MotionLayers Mapping Tables
# ---------------------------------------------------------------------------

_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".bmp",
    ".exr", ".hdr", ".webp", ".psd", ".gif",
}
_VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpg", ".mpeg", ".mxf",
}

# AE Blend Mode enum (from ldta[52:54]) -> MotionLayers BLEND_MODE_ITEMS
_AE_BLEND_MAP = {
    1: "NORMAL",
    2: "NORMAL",        # Dissolve -> Normal fallback
    4: "DARKEN",
    5: "MULTIPLY",
    6: "COLOR_BURN",
    7: "COLOR_BURN",    # Classic Color Burn
    8: "DARKEN",        # Linear Burn
    9: "ADD",
    10: "LIGHTEN",
    11: "SCREEN",
    12: "COLOR_DODGE",
    13: "COLOR_DODGE",  # Classic Color Dodge
    14: "ADD",          # Linear Dodge
    15: "OVERLAY",
    16: "SOFT_LIGHT",
    17: "HARD_LIGHT",
    18: "HARD_LIGHT",   # Linear Light
    19: "HARD_LIGHT",   # Vivid Light
    20: "HARD_LIGHT",   # Pin Light
    21: "HARD_LIGHT",   # Hard Mix
    23: "DIFFERENCE",
    24: "DIFFERENCE",   # Classic Difference
    25: "EXCLUSION",
    27: "COLOR",        # Hue
    28: "COLOR",        # Saturation
    29: "COLOR",
    30: "COLOR",        # Luminosity
}

# AE Track Matte enum (from ldta[56]) -> MotionLayers TRACK_MATTE_ITEMS
_AE_MATTE_MAP = {
    0: "NONE",
    1: "ALPHA",
    2: "ALPHA_INV",
    3: "LUMA",
    4: "LUMA_INV",
}

# AE Label Color index (0..16) -> MotionLayers LABEL_COLOR_ITEMS
_AE_LABEL_MAP = {
    0: "GRAY",
    1: "RED",
    2: "YELLOW",
    3: "CYAN",
    4: "PINK",
    5: "PURPLE",
    6: "ORANGE",
    7: "MINT",
    8: "BLUE",
    9: "GREEN",
    10: "PURPLE",
    11: "ORANGE",
    12: "YELLOW",
    13: "PINK",
    14: "CYAN",
    15: "YELLOW",
    16: "GRAY",
}

# AE Effect matchName (tdmn) -> MotionLayers EFFECT_TYPE_ITEMS
_AE_EFFECT_MAP = {
    "ADBE Gaussian Blur 2": "GAUSSIAN_BLUR",
    "ADBE Gaussian Blur": "GAUSSIAN_BLUR",
    "ADBE Fast Blur": "GAUSSIAN_BLUR",
    "ADBE Box Blur2": "GAUSSIAN_BLUR",
    "ADBE Motion Blur": "DIRECTIONAL_BLUR",
    "ADBE Radial Blur": "RADIAL_BLUR",
    "CC Radial Fast Blur": "RADIAL_BLUR",
    "ADBE Sharpen": "SHARPEN",
    "ADBE Unsharp Mask2": "SHARPEN",
    "ADBE Glo2": "GLOW",
    "ADBE Glow": "GLOW",
    "ADBE Drop Shadow": "DROP_SHADOW",
    "ADBE Simple Choker": "STROKE_OUTLINE",
    "ADBE Posterize": "POSTERIZE",
    "ADBE Threshold2": "THRESHOLD",
    "ADBE Mosaic": "MOSAIC",
    "ADBE Ramp": "GRADIENT_RAMP",
    "ADBE 4ColorGradient": "FOUR_COLOR_GRADIENT",
    "ADBE Fill": "FILL_COLOR",
    "ADBE Checkerboard": "CHECKER_GRID",
    "ADBE Grid": "CHECKER_GRID",
    "ADBE Fractal Noise": "NOISE_PLASMA",
    "ADBE Turbulent Noise": "NOISE_PLASMA",
    "ADBE Brightness & Contrast 2": "BRIGHT_CONTRAST",
    "ADBE Brightness & Contrast": "BRIGHT_CONTRAST",
    "ADBE HUE SATURATION": "HUE_SATURATION",
    "ADBE Exposure2": "EXPOSURE",
    "ADBE Easy Levels2": "LEVELS",
    "ADBE Pro Levels2": "LEVELS",
    "ADBE Tint": "TINT",
    "ADBE Tritone": "TRITONE",
    "ADBE Invert": "INVERT",
    "ADBE Turbulent Displace": "TURBULENT_DISPLACE",
    "ADBE Wave Warp": "WAVE_WARP",
    "ADBE Add Grain": "FILM_GRAIN",
    "ADBE Noise": "FILM_GRAIN",
    "ADBE Noise2": "FILM_GRAIN",
    "CC Vignette": "VIGNETTE",
    "ADBE Venetian Blinds": "SCANLINES",
}

# Mask mode enum -> MotionLayers MASK_MODE_ITEMS
_AE_MASK_MODE_MAP = {
    0: "NONE",
    1: "ADD",
    2: "SUBTRACT",
    3: "INTERSECT",
    4: "ADD",
    5: "SUBTRACT",
    6: "ADD",
}


# ---------------------------------------------------------------------------
# Generic Chunk Tree (shared between RIFX .aep and XML .aepx)
# ---------------------------------------------------------------------------

class AepChunk:
    """Unified chunk node produced by either the binary RIFX reader or the XML .aepx reader."""
    __slots__ = ("tag", "list_type", "data", "children")

    def __init__(self, tag: str, list_type: str = "", data: bytes = b"", children: list | None = None):
        self.tag = tag
        self.list_type = list_type
        self.data = data
        self.children = children if children is not None else []

    def find(self, tag: str, list_type: str | None = None):
        for ch in self.children:
            if ch.tag == tag and (list_type is None or ch.list_type == list_type):
                return ch
        return None

    def find_all(self, tag: str, list_type: str | None = None) -> list:
        return [
            ch for ch in self.children
            if ch.tag == tag and (list_type is None or ch.list_type == list_type)
        ]

    def text_value(self) -> str:
        if not self.data:
            return ""
        raw = self.data.split(b"\x00", 1)[0]
        try:
            return raw.decode("utf-8", errors="replace").strip()
        except Exception:
            return ""


# ---------------------------------------------------------------------------
# Binary RIFX (.aep / .aet) Reader
# ---------------------------------------------------------------------------

# LIST types whose payload is an opaque binary blob rather than nested RIFX sub-chunks
_OPAQUE_LIST_TYPES = {"btdk"}


def _parse_rifx_chunks(buf: bytes, start: int, end: int) -> list[AepChunk]:
    chunks = []
    pos = start
    limit = min(end, len(buf))
    while pos + 8 <= limit:
        tag_bytes = buf[pos:pos + 4]
        size = struct.unpack_from(">I", buf, pos + 4)[0]
        pos += 8
        payload_end = min(pos + size, limit)
        tag = tag_bytes.decode("latin-1", errors="replace")

        if tag == "LIST" and size >= 4 and pos + 4 <= payload_end:
            ltype = buf[pos:pos + 4].decode("latin-1", errors="replace")
            if ltype in _OPAQUE_LIST_TYPES:
                chunks.append(AepChunk("LIST", ltype, buf[pos + 4:payload_end], []))
            else:
                children = _parse_rifx_chunks(buf, pos + 4, payload_end)
                chunks.append(AepChunk("LIST", ltype, b"", children))
        else:
            chunks.append(AepChunk(tag, "", buf[pos:payload_end], []))

        pos = pos + size
        if size % 2 == 1:
            pos += 1  # RIFF/RIFX 2-byte word alignment padding
    return chunks


def parse_rifx_bytes(raw: bytes) -> AepChunk:
    """Parse a binary Adobe After Effects (.aep / .aet) RIFX file into an AepChunk tree."""
    if len(raw) < 12 or raw[:4] != b"RIFX":
        raise ValueError("Not a valid binary After Effects (.aep) RIFX file (missing 'RIFX' header)")
    total_size = struct.unpack_from(">I", raw, 4)[0]
    form_type = raw[8:12].decode("latin-1", errors="replace")
    if form_type != "Egg!":
        raise ValueError(f"Unsupported RIFX form type '{form_type}' (expected 'Egg!')")
    end = min(len(raw), 8 + total_size)
    children = _parse_rifx_chunks(raw, 12, end)
    return AepChunk("RIFX", "Egg!", b"", children)


# ---------------------------------------------------------------------------
# XML (.aepx) Reader -> Same AepChunk Tree
# ---------------------------------------------------------------------------

def _strip_xml_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _xml_elem_to_chunk(elem) -> AepChunk:
    tag = _strip_xml_ns(elem.tag)
    bdata_hex = elem.attrib.get("bdata", "")
    data = b""
    if bdata_hex:
        clean_hex = re.sub(r"\s+", "", bdata_hex)
        try:
            data = bytes.fromhex(clean_hex)
        except Exception:
            data = b""
    elif tag in ("string", "Utf8", "tdmn", "tdsn", "alas") and elem.text:
        data = elem.text.encode("utf-8")

    # Map XML structural tags to the same LIST/leaf conventions as binary RIFX
    if tag == "string":
        return AepChunk("Utf8", "", data, [])
    if tag in ("Fold", "Item", "Layr", "tdgp", "tdbs", "Pin", "Pin ", "Als2", "list", "Sfdr", "fnam", "shph", "Lhd3"):
        ltype = "Pin " if tag == "Pin" else tag
        children = [_xml_elem_to_chunk(c) for c in elem]
        return AepChunk("LIST", ltype, data, children)
    if tag == "btdk":
        return AepChunk("LIST", "btdk", data, [])
    if tag == "List" or tag == "LIST":
        ltype = elem.attrib.get("type", "")
        children = [_xml_elem_to_chunk(c) for c in elem]
        return AepChunk("LIST", ltype, data, children)

    children = [_xml_elem_to_chunk(c) for c in elem]
    return AepChunk(tag, "", data, children)


def parse_aepx_bytes(raw: bytes) -> AepChunk:
    """Parse an After Effects XML (.aepx) file into the unified AepChunk tree."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid .aepx XML file: {exc}")
    children = [_xml_elem_to_chunk(c) for c in root]
    return AepChunk("RIFX", "Egg!", b"", children)


# ---------------------------------------------------------------------------
# Semantic AEP Data Model
# ---------------------------------------------------------------------------

class AepKeyframe:
    __slots__ = ("time_sec", "values", "interp")

    def __init__(self, time_sec: float, values: list[float], interp: str = "LINEAR"):
        self.time_sec = float(time_sec)
        self.values = list(values)
        self.interp = interp  # "LINEAR" | "BEZIER" | "HOLD"


class AepStream:
    __slots__ = ("match_name", "name", "num_dims", "static_value", "keyframes", "expression")

    def __init__(self, match_name: str = "", name: str = ""):
        self.match_name = match_name
        self.name = name
        self.num_dims = 1
        self.static_value: list[float] = []
        self.keyframes: list[AepKeyframe] = []
        self.expression: str = ""


class AepEffect:
    __slots__ = ("match_name", "name", "enabled", "params")

    def __init__(self, match_name: str, name: str = "", enabled: bool = True):
        self.match_name = match_name
        self.name = name or match_name
        self.enabled = enabled
        self.params: list[AepStream] = []


class AepMask:
    __slots__ = ("name", "mode", "inverted", "feather", "opacity", "expansion")

    def __init__(self, name: str = "Mask 1"):
        self.name = name
        self.mode = "ADD"
        self.inverted = False
        self.feather = 0.0
        self.opacity = 100.0
        self.expansion = 0.0


class AepTextDoc:
    __slots__ = ("text", "font_name", "font_size", "fill_rgba", "align", "tracking", "leading")

    def __init__(self):
        self.text = ""
        self.font_name = ""
        self.font_size = 72.0
        self.fill_rgba = (1.0, 1.0, 1.0, 1.0)
        self.align = "CENTER"
        self.tracking = 0.0
        self.leading = 0.0


class AepShapeInfo:
    __slots__ = ("shape_kind", "fill_rgba", "has_fill", "stroke_rgba", "has_stroke", "stroke_width", "trim_start", "trim_end")

    def __init__(self):
        self.shape_kind = "RECT"
        self.fill_rgba = (0.20, 0.55, 0.98, 1.0)
        self.has_fill = True
        self.stroke_rgba = (1.0, 1.0, 1.0, 1.0)
        self.has_stroke = False
        self.stroke_width = 0.03
        self.trim_start = 0.0
        self.trim_end = 100.0


class AepLayer:
    def __init__(self):
        self.layer_id: int = 0
        self.name: str = "Layer"
        self.source_id: int = 0
        self.layer_kind: int = 0  # 0=AV, 1=Light, 2=Camera, 3=Text, 4=Shape
        self.in_sec: float = 0.0
        self.out_sec: float = 5.0
        self.start_sec: float = 0.0
        self.visible: bool = True
        self.locked: bool = False
        self.solo: bool = False
        self.is_3d: bool = False
        self.is_adjustment: bool = False
        self.is_null: bool = False
        self.effects_active: bool = True
        self.blend_mode: str = "NORMAL"
        self.track_matte_mode: str = "NONE"
        self.matte_layer_id: int = 0
        self.parent_layer_id: int = 0
        self.label_color: str = "CYAN"
        self.transforms: dict[str, AepStream] = {}
        self.effects: list[AepEffect] = []
        self.masks: list[AepMask] = []
        self.text_doc: AepTextDoc | None = None
        self.shape_info: AepShapeInfo | None = None
        self.expression_count: int = 0


class AepItem:
    def __init__(self):
        self.item_id: int = 0
        self.name: str = "Item"
        self.item_type: str = "FOOTAGE"  # "FOLDER" | "COMP" | "FOOTAGE"
        self.label_color: str = "CYAN"
        self.folder_path: list[str] = []
        # Composition fields
        self.width: int = 1920
        self.height: int = 1080
        self.fps: float = 30.0
        self.duration_sec: float = 5.0
        self.time_scale: float = 600.0
        self.bg_rgb: tuple[float, float, float] = (0.015, 0.016, 0.022)
        self.layers: list[AepLayer] = []
        # Footage fields
        self.footage_kind: str = "PLACEHOLDER"  # "SOLID" | "FILE" | "PLACEHOLDER"
        self.solid_rgba: tuple[float, float, float, float] = (0.2, 0.5, 0.9, 1.0)
        self.file_path: str = ""


class AepProject:
    def __init__(self):
        self.bit_depth: str = "8"
        self.items_by_id: dict[int, AepItem] = {}
        self.compositions: list[AepItem] = []
        self.footage: list[AepItem] = []


# ---------------------------------------------------------------------------
# Semantic Chunk Extractors
# ---------------------------------------------------------------------------

def _safe_u16(data: bytes, offset: int, default: int = 0) -> int:
    if offset + 2 <= len(data):
        return struct.unpack_from(">H", data, offset)[0]
    return default


def _safe_u32(data: bytes, offset: int, default: int = 0) -> int:
    if offset + 4 <= len(data):
        return struct.unpack_from(">I", data, offset)[0]
    return default


def _safe_i32(data: bytes, offset: int, default: int = 0) -> int:
    if offset + 4 <= len(data):
        return struct.unpack_from(">i", data, offset)[0]
    return default


def _safe_f32(data: bytes, offset: int, default: float = 0.0) -> float:
    if offset + 4 <= len(data):
        val = struct.unpack_from(">f", data, offset)[0]
        return val if math.isfinite(val) else default
    return default


def _safe_ratio(data: bytes, offset: int, fallback_scale: float = 0.0) -> float:
    """Decode AE signed rational time (int32 num, uint32 den) at offset."""
    if offset + 8 > len(data):
        return 0.0
    num = _safe_i32(data, offset, 0)
    den = _safe_u32(data, offset + 4, 0)
    if den > 0:
        return float(num) / float(den)
    if fallback_scale > 0.0:
        return float(num) / fallback_scale
    return 0.0


def _parse_btdk_text_doc(raw: bytes) -> AepTextDoc:
    """Extract text string, font size, fill color, alignment, and font name from Adobe Cos/CoolType LIST:btdk."""
    doc = AepTextDoc()
    if not raw:
        return doc

    # 1. Extract /Text ( ... ) — AE encodes text as UTF-16BE with BOM \xfe\xff inside parentheses
    m_txt = re.search(rb"/Text\s*\((.*?)\)", raw, re.DOTALL)
    if m_txt:
        payload = m_txt.group(1)
        # Unescape PDF/Cos backslash sequences \( \) \\ \r \n
        unesc = bytearray()
        i = 0
        while i < len(payload):
            if payload[i] == 0x5C and i + 1 < len(payload):
                nxt = payload[i + 1]
                if nxt == ord("r"):
                    unesc.append(0x0D)
                elif nxt == ord("n"):
                    unesc.append(0x0A)
                elif nxt == ord("t"):
                    unesc.append(0x09)
                else:
                    unesc.append(nxt)
                i += 2
            else:
                unesc.append(payload[i])
                i += 1
        b = bytes(unesc)
        if b.startswith(b"\xfe\xff"):
            try:
                doc.text = b[2:].decode("utf-16-be", errors="replace").replace("\r", "\n").strip("\x00")
            except Exception:
                doc.text = b.decode("latin-1", errors="replace").strip("\x00")
        else:
            doc.text = b.decode("utf-8", errors="replace").replace("\r", "\n").strip("\x00")

    # 2. /FontSize <float>
    m_fs = re.search(rb"/FontSize\s+([+-]?\d+(?:\.\d+)?)", raw)
    if m_fs:
        try:
            doc.font_size = max(4.0, min(1000.0, float(m_fs.group(1))))
        except Exception:
            pass

    # 3. /FillColor << ... /Values [ a r g b ] >>
    m_fc = re.search(rb"/FillColor.*?/Values\s*\[\s*([^\]]+)\]", raw, re.DOTALL)
    if m_fc:
        nums = re.findall(rb"[+-]?\d+(?:\.\d+)?", m_fc.group(1))
        if len(nums) >= 4:
            try:
                a, r, g, b = (float(nums[0]), float(nums[1]), float(nums[2]), float(nums[3]))
                doc.fill_rgba = (
                    max(0.0, min(1.0, r)),
                    max(0.0, min(1.0, g)),
                    max(0.0, min(1.0, b)),
                    max(0.0, min(1.0, a)),
                )
            except Exception:
                pass
        elif len(nums) == 3:
            try:
                r, g, b = (float(nums[0]), float(nums[1]), float(nums[2]))
                doc.fill_rgba = (max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)), 1.0)
            except Exception:
                pass

    # 4. /Justification 0=Left, 1=Right, 2=Center
    m_just = re.search(rb"/Justification\s+(\d+)", raw)
    if m_just:
        j = int(m_just.group(1))
        doc.align = {0: "LEFT", 1: "RIGHT", 2: "CENTER"}.get(j, "CENTER")

    # 5. /Tracking & /Leading
    m_tr = re.search(rb"/Tracking\s+([+-]?\d+(?:\.\d+)?)", raw)
    if m_tr:
        try:
            doc.tracking = float(m_tr.group(1))
        except Exception:
            pass
    m_ld = re.search(rb"/Leading\s+([+-]?\d+(?:\.\d+)?)", raw)
    if m_ld:
        try:
            doc.leading = float(m_ld.group(1))
        except Exception:
            pass

    # 6. /CoolTypeFont /Name (\xfe\xff...)
    m_font = re.search(rb"/Name\s*\((.*?)\)", raw, re.DOTALL)
    if m_font:
        fb = m_font.group(1)
        if fb.startswith(b"\xfe\xff"):
            try:
                doc.font_name = fb[2:].decode("utf-16-be", errors="replace").strip("\x00")
            except Exception:
                pass
        else:
            doc.font_name = fb.decode("utf-8", errors="replace").strip("\x00")

    return doc


def _parse_tdbs_stream(tdbs_chunk: AepChunk, match_name: str, time_scale: float) -> AepStream:
    """Parse an AE property stream (LIST:tdbs) including static cdat and animated lhd3/ldat keyframes."""
    st = AepStream(match_name=match_name)
    tdsn = tdbs_chunk.find("tdsn")
    if tdsn is not None:
        st.name = tdsn.text_value()
    # Also check child Utf8 for expression text
    for u in tdbs_chunk.find_all("Utf8"):
        txt = u.text_value()
        if txt and not st.expression:
            st.expression = txt

    tdb4 = tdbs_chunk.find("tdb4")
    if tdb4 is not None and len(tdb4.data) >= 16:
        dims = _safe_u16(tdb4.data, 14, 1)
        if 1 <= dims <= 4:
            st.num_dims = dims

    # Static value (cdat: big-endian IEEE 754 doubles)
    cdat = tdbs_chunk.find("cdat")
    if cdat is not None and len(cdat.data) >= 8:
        n_doubles = min(4, len(cdat.data) // 8)
        vals = list(struct.unpack_from(f">{n_doubles}d", cdat.data, 0))
        vals = [v if math.isfinite(v) else 0.0 for v in vals]
        st.static_value = vals
        if len(vals) > st.num_dims:
            st.num_dims = len(vals)

    # Animated keyframes inside LIST:list -> lhd3 + ldat
    kf_list = tdbs_chunk.find("LIST", "list")
    if kf_list is not None:
        lhd3 = kf_list.find("lhd3")
        ldat = kf_list.find("ldat")
        if lhd3 is not None and ldat is not None and len(lhd3.data) >= 20:
            key_count = _safe_u16(lhd3.data, 10, 0)
            entry_size = _safe_u16(lhd3.data, 18, 0)
            ts = time_scale if time_scale > 0.0 else 600.0
            if key_count > 0 and entry_size >= 16 and len(ldat.data) >= key_count * entry_size:
                for ki in range(key_count):
                    base = ki * entry_size
                    # Standard AE ldat keyframe header:
                    # [0:4] uint32_be time_ticks, [4] interp (1=Linear, 2=Bezier, 3=Hold)
                    # Values start at offset 8 (if compact/synthetic) or after tangent header;
                    # detect standard AE 8-byte header vs 16-byte header cleanly.
                    t_ticks = _safe_u32(ldat.data, base, 0)
                    interp_code = ldat.data[base + 4] if base + 4 < len(ldat.data) else 1
                    interp = {1: "LINEAR", 2: "BEZIER", 3: "HOLD"}.get(interp_code, "LINEAR")

                    # Determine double value offset:
                    # In AE ldat, for 1D/2D/3D streams:
                    # - compact layout: 8-byte header + num_dims*8 bytes
                    # - full AE layout: 40-byte or 16-byte header + values
                    val_off = 8
                    if entry_size >= 16 + st.num_dims * 8 and ldat.data[base + 5:base + 8] == b"\x00\x00\x00" and _safe_u32(ldat.data, base + 8, 0) == 0:
                        # Check if bytes at +8 are non-zero double or zero padding
                        test_d = struct.unpack_from(">d", ldat.data, base + 8)[0]
                        if not math.isfinite(test_d) or abs(test_d) > 1e12:
                            val_off = 16
                    if base + val_off + st.num_dims * 8 <= len(ldat.data):
                        kvals = list(struct.unpack_from(f">{st.num_dims}d", ldat.data, base + val_off))
                        kvals = [v if math.isfinite(v) else 0.0 for v in kvals]
                        st.keyframes.append(AepKeyframe(t_ticks / ts, kvals, interp))

    return st


def _walk_tdgp_children(tdgp_chunk: AepChunk) -> list[tuple[str, AepChunk]]:
    """Pair each tdmn matchName chunk with its immediately following LIST:tdbs or LIST:tdgp chunk."""
    pairs = []
    cur_match = ""
    for ch in tdgp_chunk.children:
        if ch.tag == "tdmn":
            cur_match = ch.text_value()
        elif ch.tag == "LIST" and ch.list_type in ("tdbs", "tdgp"):
            pairs.append((cur_match, ch))
            cur_match = ""
    return pairs


def _parse_transform_group(tdgp: AepChunk, layer: AepLayer, time_scale: float) -> None:
    for mname, ch in _walk_tdgp_children(tdgp):
        if ch.list_type == "tdbs" and mname:
            st = _parse_tdbs_stream(ch, mname, time_scale)
            layer.transforms[mname] = st
            if st.expression:
                layer.expression_count += 1


def _parse_effect_parade(tdgp: AepChunk, layer: AepLayer, time_scale: float) -> None:
    for mname, ch in _walk_tdgp_children(tdgp):
        if ch.list_type != "tdgp" or not mname:
            continue
        tdsn = ch.find("tdsn")
        eff_name = tdsn.text_value() if tdsn is not None else mname
        eff = AepEffect(match_name=mname, name=eff_name, enabled=True)
        for pmname, pch in _walk_tdgp_children(ch):
            if pch.list_type == "tdbs":
                st = _parse_tdbs_stream(pch, pmname, time_scale)
                eff.params.append(st)
                if st.expression:
                    layer.expression_count += 1
        layer.effects.append(eff)


def _parse_mask_parade(tdgp: AepChunk, layer: AepLayer, time_scale: float) -> None:
    idx = 0
    for mname, ch in _walk_tdgp_children(tdgp):
        if ch.list_type != "tdgp":
            continue
        idx += 1
        tdsn = ch.find("tdsn")
        mask = AepMask(name=(tdsn.text_value() if tdsn is not None else "") or f"Mask {idx}")
        mkif = ch.find("mkif")
        if mkif is not None and len(mkif.data) >= 2:
            mask.inverted = bool(mkif.data[0] & 0x01)
            mode_code = mkif.data[1]
            mask.mode = _AE_MASK_MODE_MAP.get(mode_code, "ADD")
        for pmname, pch in _walk_tdgp_children(ch):
            if pch.list_type != "tdbs":
                continue
            st = _parse_tdbs_stream(pch, pmname, time_scale)
            if pmname == "ADBE Mask Feather" and st.static_value:
                mask.feather = max(0.0, float(st.static_value[0]))
            elif pmname == "ADBE Mask Opacity" and st.static_value:
                mask.opacity = max(0.0, min(100.0, float(st.static_value[0])))
            elif pmname == "ADBE Mask Offset" and st.static_value:
                mask.expansion = float(st.static_value[0])
        layer.masks.append(mask)


def _parse_shape_vectors(tdgp: AepChunk, info: AepShapeInfo, time_scale: float) -> None:
    """Recursively inspect ADBE Root Vectors Group for shape primitive, fill, stroke, and trim."""
    for mname, ch in _walk_tdgp_children(tdgp):
        if mname == "ADBE Vector Shape - Ellipse":
            info.shape_kind = "ELLIPSE"
        elif mname == "ADBE Vector Shape - Star":
            info.shape_kind = "STAR"
        elif mname == "ADBE Vector Shape - Rect":
            info.shape_kind = "RECT"
        elif mname == "ADBE Vector Graphic - Fill" and ch.list_type == "tdgp":
            info.has_fill = True
            for fm, fch in _walk_tdgp_children(ch):
                if fm == "ADBE Vector Fill Color" and fch.list_type == "tdbs":
                    st = _parse_tdbs_stream(fch, fm, time_scale)
                    if len(st.static_value) >= 3:
                        r, g, b = st.static_value[0], st.static_value[1], st.static_value[2]
                        a = st.static_value[3] if len(st.static_value) >= 4 else 1.0
                        info.fill_rgba = (
                            max(0.0, min(1.0, r)),
                            max(0.0, min(1.0, g)),
                            max(0.0, min(1.0, b)),
                            max(0.0, min(1.0, a)),
                        )
        elif mname == "ADBE Vector Graphic - Stroke" and ch.list_type == "tdgp":
            info.has_stroke = True
            for sm, sch in _walk_tdgp_children(ch):
                if sm == "ADBE Vector Stroke Color" and sch.list_type == "tdbs":
                    st = _parse_tdbs_stream(sch, sm, time_scale)
                    if len(st.static_value) >= 3:
                        info.stroke_rgba = (
                            max(0.0, min(1.0, st.static_value[0])),
                            max(0.0, min(1.0, st.static_value[1])),
                            max(0.0, min(1.0, st.static_value[2])),
                            1.0,
                        )
                elif sm == "ADBE Vector Stroke Width" and sch.list_type == "tdbs":
                    st = _parse_tdbs_stream(sch, sm, time_scale)
                    if st.static_value:
                        info.stroke_width = max(0.002, min(0.5, float(st.static_value[0]) / 200.0))
        elif mname == "ADBE Vector Filter - Trim" and ch.list_type == "tdgp":
            for tm, tch in _walk_tdgp_children(ch):
                if tch.list_type != "tdbs":
                    continue
                st = _parse_tdbs_stream(tch, tm, time_scale)
                if tm == "ADBE Vector Trim Start" and st.static_value:
                    info.trim_start = max(0.0, min(100.0, float(st.static_value[0])))
                elif tm == "ADBE Vector Trim End" and st.static_value:
                    info.trim_end = max(0.0, min(100.0, float(st.static_value[0])))
        elif ch.list_type == "tdgp":
            _parse_shape_vectors(ch, info, time_scale)


def _find_btdk_recursive(chunk: AepChunk) -> AepChunk | None:
    if chunk.tag == "LIST" and chunk.list_type == "btdk":
        return chunk
    for ch in chunk.children:
        found = _find_btdk_recursive(ch)
        if found is not None:
            return found
    return None


def _parse_layer_chunk(layr_chunk: AepChunk, comp_duration_sec: float, time_scale: float) -> AepLayer:
    layer = AepLayer()
    layer.out_sec = comp_duration_sec

    utf8 = layr_chunk.find("Utf8")
    if utf8 is not None and utf8.text_value():
        layer.name = utf8.text_value()

    ldta = layr_chunk.find("ldta")
    if ldta is not None and len(ldta.data) >= 48:
        d = ldta.data
        layer.layer_id = _safe_u32(d, 0, 0)
        layer.start_sec = _safe_ratio(d, 16, time_scale)
        in_s = _safe_ratio(d, 24, time_scale)
        out_s = _safe_ratio(d, 32, time_scale)
        layer.in_sec = max(0.0, in_s)
        layer.out_sec = out_s if out_s > layer.in_sec else comp_duration_sec

        flags = _safe_u16(d, 40, 0x01)
        layer.visible = bool(flags & 0x01)
        layer.effects_active = bool(flags & 0x04)
        layer.locked = bool(flags & 0x20)
        layer.is_adjustment = bool(flags & 0x200)
        layer.is_3d = bool(flags & 0x800)
        layer.solo = bool(flags & 0x1000)
        layer.is_null = bool(flags & 0x2000)

        layer.source_id = _safe_u32(d, 44, 0)
        if len(d) >= 54:
            layer.blend_mode = _AE_BLEND_MAP.get(_safe_u16(d, 52, 1), "NORMAL")
        if len(d) >= 57:
            layer.track_matte_mode = _AE_MATTE_MAP.get(d[56], "NONE")
        if len(d) >= 112:
            layer.parent_layer_id = _safe_u32(d, 108, 0)
        if len(d) >= 121:
            layer.label_color = _AE_LABEL_MAP.get(d[120], "CYAN")
        if len(d) >= 128:
            layer.matte_layer_id = _safe_u32(d, 124, 0)
        if len(d) >= 132:
            layer.layer_kind = d[131]

    # Parse top-level property group LIST:tdgp inside Layr
    for root_tdgp in layr_chunk.find_all("LIST", "tdgp"):
        for mname, ch in _walk_tdgp_children(root_tdgp):
            if mname == "ADBE Transform Group" and ch.list_type == "tdgp":
                _parse_transform_group(ch, layer, time_scale)
            elif mname == "ADBE Effect Parade" and ch.list_type == "tdgp":
                _parse_effect_parade(ch, layer, time_scale)
            elif mname == "ADBE Mask Parade" and ch.list_type == "tdgp":
                _parse_mask_parade(ch, layer, time_scale)
            elif mname == "ADBE Text Properties" and ch.list_type == "tdgp":
                layer.layer_kind = 3
                btdk = _find_btdk_recursive(ch)
                if btdk is not None:
                    layer.text_doc = _parse_btdk_text_doc(btdk.data)
            elif mname == "ADBE Root Vectors Group" and ch.list_type == "tdgp":
                layer.layer_kind = 4
                info = AepShapeInfo()
                _parse_shape_vectors(ch, info, time_scale)
                layer.shape_info = info

    return layer


def _extract_footage_path(pin_chunk: AepChunk) -> str:
    """Extract file path from Pin -> Als2 -> alas JSON or Utf8/fspc chunks."""
    # Modern AE (CC 2015–2026): LIST:Als2 -> alas (UTF-8 JSON {"fullpath": "..."})
    for als2 in pin_chunk.find_all("LIST", "Als2"):
        alas = als2.find("alas")
        if alas is not None and alas.data:
            raw_txt = alas.text_value()
            if raw_txt.startswith("{"):
                try:
                    parsed = json.loads(raw_txt)
                    fp = parsed.get("fullpath") or parsed.get("path") or ""
                    if fp:
                        return str(fp)
                except Exception:
                    pass
            elif raw_txt:
                return raw_txt
        u = als2.find("Utf8")
        if u is not None and u.text_value():
            return u.text_value()
    # Direct alas or Utf8 fallback
    for tag in ("alas", "Utf8"):
        ch = pin_chunk.find(tag)
        if ch is not None and ch.text_value():
            txt = ch.text_value()
            if txt.startswith("{"):
                try:
                    parsed = json.loads(txt)
                    if parsed.get("fullpath"):
                        return str(parsed["fullpath"])
                except Exception:
                    pass
            else:
                return txt
    return ""


def _parse_item_chunk(item_chunk: AepChunk, proj: AepProject, folder_path: list[str]) -> None:
    item = AepItem()
    item.folder_path = list(folder_path)

    utf8 = item_chunk.find("Utf8")
    if utf8 is not None and utf8.text_value():
        item.name = utf8.text_value()

    idta = item_chunk.find("idta")
    item_type_code = 7
    if idta is not None and len(idta.data) >= 20:
        item_type_code = _safe_u16(idta.data, 0, 7)
        item.item_id = _safe_u32(idta.data, 16, 0)
        if len(idta.data) > 58:
            item.label_color = _AE_LABEL_MAP.get(idta.data[58], "CYAN")

    if item_type_code == 1:
        item.item_type = "FOLDER"
        proj.items_by_id[item.item_id] = item
        sub_fold = item_chunk.find("LIST", "Fold") or item_chunk.find("LIST", "Sfdr")
        if sub_fold is not None:
            next_path = folder_path + ([item.name] if item.name else [])
            for sub_item in sub_fold.find_all("LIST", "Item"):
                _parse_item_chunk(sub_item, proj, next_path)
        return

    if item_type_code == 4:
        item.item_type = "COMP"
        cdta = item_chunk.find("cdta")
        if cdta is not None and len(cdta.data) >= 158:
            d = cdta.data
            ts = _safe_u32(d, 4, 600)
            item.time_scale = float(ts) if ts > 0 else 600.0
            dur_s = _safe_ratio(d, 32, item.time_scale)
            item.duration_sec = dur_s if 0.01 < dur_s < 86400.0 else 5.0
            item.bg_rgb = (d[136] / 255.0, d[137] / 255.0, d[138] / 255.0)
            w = _safe_u16(d, 140, 1920)
            h = _safe_u16(d, 142, 1080)
            item.width = w if 16 <= w <= 16384 else 1920
            item.height = h if 16 <= h <= 16384 else 1080
            fps_int = _safe_u16(d, 156, 30)
            item.fps = float(fps_int) if 1 <= fps_int <= 240 else 30.0
        for layr in item_chunk.find_all("LIST", "Layr"):
            item.layers.append(_parse_layer_chunk(layr, item.duration_sec, item.time_scale))
        proj.items_by_id[item.item_id] = item
        proj.compositions.append(item)
        return

    # Footage item (Solid, File, or Placeholder)
    item.item_type = "FOOTAGE"
    pin = item_chunk.find("LIST", "Pin ")
    if pin is not None:
        sspc = pin.find("sspc")
        if sspc is not None and len(sspc.data) >= 34:
            w = _safe_u16(sspc.data, 30, 1920)
            h = _safe_u16(sspc.data, 32, 1080)
            if 1 <= w <= 16384:
                item.width = w
            if 1 <= h <= 16384:
                item.height = h
        opti = pin.find("opti")
        if opti is not None and len(opti.data) >= 4:
            subtype = opti.data[:4]
            if subtype == b"Soli":
                item.footage_kind = "SOLID"
                if len(opti.data) >= 22:
                    a = _safe_f32(opti.data, 6, 1.0)
                    r = _safe_f32(opti.data, 10, 0.2)
                    g = _safe_f32(opti.data, 14, 0.5)
                    b = _safe_f32(opti.data, 18, 0.9)
                    item.solid_rgba = (
                        max(0.0, min(1.0, r)),
                        max(0.0, min(1.0, g)),
                        max(0.0, min(1.0, b)),
                        max(0.0, min(1.0, a)),
                    )
            elif subtype == b"Plac":
                item.footage_kind = "PLACEHOLDER"
            else:
                fp = _extract_footage_path(pin)
                if fp:
                    item.footage_kind = "FILE"
                    item.file_path = fp
        else:
            fp = _extract_footage_path(pin)
            if fp:
                item.footage_kind = "FILE"
                item.file_path = fp

    proj.items_by_id[item.item_id] = item
    proj.footage.append(item)


def parse_aep_bytes(raw: bytes) -> AepProject:
    """Auto-detect binary .aep (RIFX) vs XML .aepx and return a parsed AepProject."""
    stripped = raw.lstrip()
    if stripped.startswith(b"RIFX"):
        root = parse_rifx_bytes(raw)
    elif stripped.startswith(b"<") or stripped.startswith(b"\xef\xbb\xbf<"):
        root = parse_aepx_bytes(raw)
    else:
        raise ValueError("Unsupported file format (expected After Effects .aep RIFX or .aepx XML)")

    proj = AepProject()

    # Project bit depth from nhed or head
    nhed = root.find("nhed") or root.find("head")
    if nhed is not None and len(nhed.data) > 15:
        bpc_code = nhed.data[15]
        proj.bit_depth = {0: "8", 1: "16", 2: "32"}.get(bpc_code, "8")

    # Root project items folder: LIST:Fold
    for fold in root.find_all("LIST", "Fold"):
        for item_ch in fold.find_all("LIST", "Item"):
            _parse_item_chunk(item_ch, proj, [])

    return proj


def parse_aep_file(filepath: str) -> AepProject:
    """Read and parse an After Effects .aep, .aet, or .aepx file from disk."""
    if not filepath or not os.path.isfile(filepath):
        raise FileNotFoundError(f"After Effects project not found: {filepath}")
    with open(filepath, "rb") as fh:
        raw = fh.read()
    return parse_aep_bytes(raw)


# ---------------------------------------------------------------------------
# Coordinate Conversion & Footage Path Resolution
# ---------------------------------------------------------------------------

def _resolve_footage_path(raw_path: str, aep_dir: str) -> str:
    """Resolve an AE footage path (handles absolute paths, relative paths, and Collect Files '(Footage)')."""
    if not raw_path:
        return ""
    norm = raw_path.replace("\\", os.sep)
    if os.path.isfile(norm):
        return norm
    base = os.path.basename(norm)
    if not base or not aep_dir:
        return ""
    candidates = [
        os.path.join(aep_dir, base),
        os.path.join(aep_dir, "(Footage)", base),
        os.path.join(aep_dir, "Footage", base),
        os.path.join(aep_dir, "Assets", base),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return ""


def _ae_pos_to_ml(ae_x: float, ae_y: float, ae_z: float, comp_w: int, comp_h: int, fw: float, fh: float) -> tuple[float, float, float]:
    cw = max(1.0, float(comp_w))
    ch = max(1.0, float(comp_h))
    mx = ((float(ae_x) - cw * 0.5) / cw) * fw
    my = ((ch * 0.5 - float(ae_y)) / ch) * fh
    mz = -(float(ae_z) / cw) * fw
    return (mx, my, mz)


def _ae_anchor_to_ml(ae_ax: float, ae_ay: float, ae_az: float, src_w: int, src_h: int, comp_w: int, comp_h: int, fw: float, fh: float, is_text: bool = False) -> tuple[float, float, float]:
    cw = max(1.0, float(comp_w))
    ch = max(1.0, float(comp_h))
    if is_text:
        dx, dy = float(ae_ax), float(ae_ay)
    else:
        dx = float(ae_ax) - float(src_w) * 0.5
        dy = float(ae_ay) - float(src_h) * 0.5
    return ((dx / cw) * fw, (-dy / ch) * fh, -(float(ae_az) / cw) * fw)


def _topological_sort_comps(comps: list[AepItem]) -> list[AepItem]:
    """Order compositions so nested pre-comps are created before parent compositions."""
    by_id = {c.item_id: c for c in comps}
    visited = set()
    visiting = set()
    ordered = []

    def _visit(cid: int):
        if cid in visited or cid in visiting:
            return
        visiting.add(cid)
        comp = by_id.get(cid)
        if comp is not None:
            for lyr in comp.layers:
                if lyr.source_id in by_id and lyr.source_id != cid:
                    _visit(lyr.source_id)
            ordered.append(comp)
        visiting.discard(cid)
        visited.add(cid)

    for c in comps:
        _visit(c.item_id)
    return ordered


def _apply_ae_effect_to_layer(layer, ae_eff: AepEffect, comp_h: int, report: dict) -> bool:
    """Map an After Effects effect onto a MotionLayers effect item."""
    from . import properties

    ml_type = _AE_EFFECT_MAP.get(ae_eff.match_name)
    if not ml_type:
        report["unmapped_effects"].append(ae_eff.name or ae_eff.match_name)
        return False

    eff = layer.effects.add()
    eff.effect_type = ml_type
    properties.apply_effect_defaults(eff)
    eff.enabled = bool(ae_eff.enabled)

    # Map primary numeric/color parameter values from AE effect stream
    ch = max(1.0, float(comp_h))
    first_val = None
    for st in ae_eff.params:
        if st.static_value:
            first_val = st.static_value
            break
    if first_val is not None:
        v0 = float(first_val[0])
        if ml_type in ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR"):
            eff.radius = max(0.0, min(0.5, v0 / ch))
        elif ml_type == "SHARPEN":
            eff.amount = max(0.0, min(5.0, v0 / 50.0))
        elif ml_type == "GLOW":
            eff.threshold = max(0.0, min(1.0, v0 / 100.0))
        elif ml_type == "POSTERIZE":
            eff.scale = max(2.0, min(32.0, v0))
        elif ml_type == "THRESHOLD":
            eff.threshold = max(0.0, min(1.0, v0 / 255.0 if v0 > 1.0 else v0))
        elif ml_type == "MOSAIC":
            eff.scale = max(1.0, min(64.0, v0 / 10.0))
        elif ml_type == "BRIGHT_CONTRAST":
            eff.offset_x = max(-1.0, min(1.0, v0 / 100.0))
        elif ml_type == "EXPOSURE":
            eff.amount = max(-5.0, min(5.0, v0))
        elif ml_type == "FILM_GRAIN":
            eff.amount = max(0.0, min(2.0, v0 / 100.0 if v0 > 2.0 else v0))
        elif ml_type == "TURBULENT_DISPLACE":
            eff.amount = max(0.0, min(2.0, v0 / 100.0))
        elif ml_type == "WAVE_WARP":
            eff.amount = max(0.0, min(2.0, v0 / 50.0))
        elif ml_type == "FILL_COLOR" and len(first_val) >= 3:
            eff.color_a = (
                max(0.0, min(1.0, float(first_val[0]))),
                max(0.0, min(1.0, float(first_val[1]))),
                max(0.0, min(1.0, float(first_val[2]))),
                1.0,
            )

    report["effects_mapped"] += 1
    return True


def _apply_keyframes_for_stream(scene, layer_idx: int, prop_name: str, keyframes: list[tuple[int, object, str]], report: dict) -> None:
    """Write real Blender keyframes for a MotionLayers layer property."""
    from . import animation

    if not keyframes:
        return
    ml = scene.motion_layers
    layer = ml.layers[layer_idx]
    has_bezier = False
    for frame, val, interp in keyframes:
        f = max(1, int(frame))
        setattr(layer, prop_name, val)
        if animation.insert_layer_keyframe(scene, layer_idx, prop_name, frame=f):
            report["keyframes_imported"] += 1
        if interp == "BEZIER":
            has_bezier = True
    if has_bezier:
        try:
            animation.apply_easy_ease(scene, layer_index=layer_idx, prop_name=prop_name)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Main Importer Entry Point
# ---------------------------------------------------------------------------

def import_aep_into_blender(context, filepath: str) -> tuple[bool, str, dict]:
    """Import an After Effects .aep / .aet / .aepx project into MotionLayers Compositions."""
    from . import comp_manager, effects_engine, exporter, layer_manager, masks_engine, project_folders

    report = {
        "file": os.path.basename(filepath),
        "comps_imported": 0,
        "layers_imported": 0,
        "keyframes_imported": 0,
        "effects_mapped": 0,
        "masks_imported": 0,
        "missing_footage": [],
        "unmapped_effects": [],
        "expressions_found": 0,
    }

    try:
        proj = parse_aep_file(filepath)
    except Exception as exc:
        return False, f"Failed to parse After Effects file: {exc}", report

    if not proj.compositions:
        return False, f"No compositions found in '{os.path.basename(filepath)}'", report

    aep_dir = os.path.dirname(os.path.abspath(filepath))
    ordered_comps = _topological_sort_comps(proj.compositions)
    comp_scenes_by_id: dict[int, bpy.types.Scene] = {}

    # Create a Project Bin folder for this imported .aep project
    base_scene = context.scene if (context and getattr(context, "scene", None)) else getattr(bpy.context, "scene", None)
    import_folder_id = ""
    if base_scene is not None and hasattr(base_scene, "motion_layers"):
        try:
            fld, _fmsg = project_folders.create_folder(
                base_scene, name=os.path.splitext(os.path.basename(filepath))[0]
            )
            import_folder_id = fld.get("id", "")
        except Exception:
            import_folder_id = ""

    # Determine root compositions (not referenced as a precomp by another comp)
    referenced_comp_ids = set()
    for c in proj.compositions:
        for lyr in c.layers:
            if lyr.source_id in proj.items_by_id and proj.items_by_id[lyr.source_id].item_type == "COMP":
                referenced_comp_ids.add(lyr.source_id)

    primary_scene = None
    for comp in ordered_comps:
        fps = max(1, int(round(comp.fps)))
        dur_frames = max(1, int(round(comp.duration_sec * fps)))
        sc = comp_manager.create_composition(
            context,
            name=comp.name or "AE Comp",
            width=comp.width,
            height=comp.height,
            fps=fps,
            duration_frames=dur_frames,
            switch=False,
        )
        comp_manager._setup_comp_world(sc, bg_rgb=comp.bg_rgb)
        comp_scenes_by_id[comp.item_id] = sc
        report["comps_imported"] += 1

        if import_folder_id:
            try:
                project_folders.move_comp_to_folder(sc, sc.name, import_folder_id)
            except Exception:
                pass

        if primary_scene is None or comp.item_id not in referenced_comp_ids:
            primary_scene = sc

        cam = layer_manager.get_comp_camera(sc)
        fw, fh = layer_manager.compute_frustum_dimensions(
            cam, sc.motion_layers.comp_plane_distance, comp.width, comp.height
        )

        # Create layers in reverse so insert_at_top=True preserves AE's exact top-to-bottom stack order!
        # Store layer UIDs (strings), never raw MotionLayerItem RNA refs, since layers.add() can reallocate.
        created_uid_by_ae_id: dict[int, str] = {}
        created_idx_by_ae_id: dict[int, int] = {}

        for ae_lyr in reversed(comp.layers):
            report["expressions_found"] += ae_lyr.expression_count

            # Skip AE cameras/lights (MotionLayers uses Blender's scene camera/lights)
            if ae_lyr.layer_kind in (1, 2):
                continue

            src_item = proj.items_by_id.get(ae_lyr.source_id)
            ml_layer = None
            src_w, src_h = comp.width, comp.height

            if ae_lyr.is_adjustment:
                ml_layer = layer_manager.create_layer(sc, "ADJUSTMENT", name=ae_lyr.name, is_3d=ae_lyr.is_3d)
            elif ae_lyr.is_null:
                ml_layer = layer_manager.create_layer(sc, "NULL", name=ae_lyr.name, is_3d=ae_lyr.is_3d)
            elif ae_lyr.layer_kind == 3:
                tdoc = ae_lyr.text_doc or AepTextDoc()
                ml_layer = layer_manager.create_layer(
                    sc,
                    "TEXT",
                    name=ae_lyr.name,
                    is_3d=ae_lyr.is_3d,
                    text_body=tdoc.text or ae_lyr.name,
                )
                ml_layer.text_body = tdoc.text or ae_lyr.name
                ml_layer.text_color = tdoc.fill_rgba
                ml_layer.text_align_x = tdoc.align
                ml_layer.font_size = max(0.05, min(20.0, tdoc.font_size / max(1.0, comp.height * 0.14)))
                if tdoc.tracking:
                    ml_layer.letter_spacing = max(0.2, min(5.0, 1.0 + tdoc.tracking / 1000.0))
                layer_manager.rebuild_layer_geometry(sc, ml_layer)
            elif ae_lyr.layer_kind == 4:
                sinfo = ae_lyr.shape_info or AepShapeInfo()
                ml_layer = layer_manager.create_layer(sc, "SHAPE", name=ae_lyr.name, is_3d=ae_lyr.is_3d)
                ml_layer.shape_kind = sinfo.shape_kind
                ml_layer.fill_color = sinfo.fill_rgba
                ml_layer.fill_enabled = sinfo.has_fill
                ml_layer.stroke_enabled = sinfo.has_stroke
                ml_layer.stroke_color = sinfo.stroke_rgba
                ml_layer.stroke_width = sinfo.stroke_width
                ml_layer.trim_start = sinfo.trim_start
                ml_layer.trim_end = sinfo.trim_end
                layer_manager.rebuild_layer_geometry(sc, ml_layer)
            elif src_item is not None and src_item.item_type == "COMP" and src_item.item_id in comp_scenes_by_id:
                child_sc = comp_scenes_by_id[src_item.item_id]
                ml_layer, _pmsg = comp_manager.add_comp_as_layer(sc, child_sc, name=ae_lyr.name)
                src_w, src_h = src_item.width, src_item.height
            elif src_item is not None and src_item.footage_kind == "SOLID":
                ml_layer = layer_manager.create_layer(
                    sc, "SOLID", name=ae_lyr.name, is_3d=ae_lyr.is_3d, solid_color=src_item.solid_rgba
                )
                ml_layer.solid_color = src_item.solid_rgba
                src_w, src_h = src_item.width, src_item.height
            elif src_item is not None and src_item.footage_kind == "FILE":
                resolved = _resolve_footage_path(src_item.file_path, aep_dir)
                ext = os.path.splitext(src_item.file_path)[1].lower()
                ltype = "VIDEO" if ext in _VIDEO_EXTS else "IMAGE"
                if resolved:
                    ml_layer = layer_manager.create_layer(
                        sc, ltype, name=ae_lyr.name, is_3d=ae_lyr.is_3d, filepath=resolved
                    )
                else:
                    report["missing_footage"].append(src_item.file_path or src_item.name)
                    ml_layer = layer_manager.create_layer(
                        sc, "SOLID", name=f"{ae_lyr.name} (Missing)", is_3d=ae_lyr.is_3d,
                        color=(0.45, 0.12, 0.38, 1.0),
                    )
                src_w, src_h = src_item.width, src_item.height
            else:
                ml_layer = layer_manager.create_layer(sc, "SOLID", name=ae_lyr.name, is_3d=ae_lyr.is_3d)

            if ml_layer is None:
                continue

            report["layers_imported"] += 1
            created_uid_by_ae_id[ae_lyr.layer_id] = ml_layer.uid

            # Switches, timing, blend mode, label color
            ml_layer.visible = ae_lyr.visible
            ml_layer.locked = ae_lyr.locked
            ml_layer.solo = ae_lyr.solo
            ml_layer.is_3d = ae_lyr.is_3d
            ml_layer.blend_mode = ae_lyr.blend_mode
            ml_layer.label_color = ae_lyr.label_color
            ml_layer.in_frame = max(1, int(round(ae_lyr.in_sec * fps)) + 1)
            ml_layer.out_frame = max(ml_layer.in_frame + 1, int(round(ae_lyr.out_sec * fps)) + 1)

            # Static Transforms (AE pixel space -> MotionLayers frustum space)
            tr = ae_lyr.transforms
            is_text = (ae_lyr.layer_kind == 3)

            # Position
            pos_st = tr.get("ADBE Position")
            ae_px, ae_py, ae_pz = comp.width * 0.5, comp.height * 0.5, 0.0
            if pos_st is not None and pos_st.static_value:
                sv = pos_st.static_value
                ae_px = sv[0]
                ae_py = sv[1] if len(sv) >= 2 else ae_py
                ae_pz = sv[2] if len(sv) >= 3 else 0.0
            else:
                if "ADBE Position_0" in tr and tr["ADBE Position_0"].static_value:
                    ae_px = tr["ADBE Position_0"].static_value[0]
                if "ADBE Position_1" in tr and tr["ADBE Position_1"].static_value:
                    ae_py = tr["ADBE Position_1"].static_value[0]
                if "ADBE Position_2" in tr and tr["ADBE Position_2"].static_value:
                    ae_pz = tr["ADBE Position_2"].static_value[0]
            ml_layer.position = _ae_pos_to_ml(ae_px, ae_py, ae_pz, comp.width, comp.height, fw, fh)

            # Anchor Point
            anc_st = tr.get("ADBE Anchor Point")
            if anc_st is not None and anc_st.static_value:
                av = anc_st.static_value
                ml_layer.anchor_point = _ae_anchor_to_ml(
                    av[0],
                    av[1] if len(av) >= 2 else 0.0,
                    av[2] if len(av) >= 3 else 0.0,
                    src_w, src_h, comp.width, comp.height, fw, fh, is_text=is_text,
                )

            # Scale (%)
            scl_st = tr.get("ADBE Scale")
            if scl_st is not None and scl_st.static_value:
                scv = scl_st.static_value
                sx = scv[0]
                sy = scv[1] if len(scv) >= 2 else sx
                sz = scv[2] if len(scv) >= 3 else 100.0
                ml_layer.scale = (sx, sy, sz)

            # Rotation (deg, AE Z is CW -> negate for Blender CCW)
            rx = tr["ADBE Rotate X"].static_value[0] if ("ADBE Rotate X" in tr and tr["ADBE Rotate X"].static_value) else 0.0
            ry = tr["ADBE Rotate Y"].static_value[0] if ("ADBE Rotate Y" in tr and tr["ADBE Rotate Y"].static_value) else 0.0
            rz = tr["ADBE Rotate Z"].static_value[0] if ("ADBE Rotate Z" in tr and tr["ADBE Rotate Z"].static_value) else 0.0
            ml_layer.rotation = (rx, ry, -rz)

            # Opacity (0..100)
            opa_st = tr.get("ADBE Opacity")
            if opa_st is not None and opa_st.static_value:
                ml_layer.opacity = max(0.0, min(100.0, float(opa_st.static_value[0])))

            # Masks
            for ae_mask in ae_lyr.masks:
                try:
                    m = masks_engine.add_mask(sc, ml_layer, shape_type="RECT", name=ae_mask.name)
                    m.mode = ae_mask.mode
                    m.inverted = ae_mask.inverted
                    m.feather = max(0.0, min(0.5, ae_mask.feather / max(1.0, float(comp.height))))
                    m.opacity = ae_mask.opacity
                    m.expansion = max(-0.5, min(0.5, ae_mask.expansion / max(1.0, float(comp.height))))
                    report["masks_imported"] += 1
                except Exception:
                    pass

            # Effects
            if ae_lyr.effects_active:
                for ae_eff in ae_lyr.effects:
                    _apply_ae_effect_to_layer(ml_layer, ae_eff, comp.height, report)

            layer_manager.sync_layer_transform_to_object(sc, ml_layer)
            effects_engine.rebuild_layer_material(sc, ml_layer)

        # Rebuild index lookup now that all layers are in their final stack positions
        uid_to_idx = {l.uid: idx for idx, l in enumerate(sc.motion_layers.layers)}
        for ae_id, uid in created_uid_by_ae_id.items():
            if uid in uid_to_idx:
                created_idx_by_ae_id[ae_id] = uid_to_idx[uid]

        # Pass 2: Parenting, Track Mattes, and Animated Keyframes
        for ae_lyr in comp.layers:
            uid = created_uid_by_ae_id.get(ae_lyr.layer_id)
            ml_layer = layer_manager.get_layer_by_uid(sc, uid) if uid else None
            if ml_layer is None:
                continue
            li = created_idx_by_ae_id.get(ae_lyr.layer_id, -1)

            # Parenting
            if ae_lyr.parent_layer_id and ae_lyr.parent_layer_id in created_uid_by_ae_id:
                parent_uid = created_uid_by_ae_id[ae_lyr.parent_layer_id]
                parent_ml = layer_manager.get_layer_by_uid(sc, parent_uid)
                if parent_ml is not None and parent_ml.object_ref is not None and parent_ml.uid != ml_layer.uid:
                    ml_layer.parent_object = parent_ml.object_ref
                    layer_manager.apply_layer_parenting(sc, ml_layer)

            # Track Matte
            if ae_lyr.track_matte_mode != "NONE":
                ml_layer.track_matte_type = ae_lyr.track_matte_mode
                if ae_lyr.matte_layer_id and ae_lyr.matte_layer_id in created_uid_by_ae_id:
                    ml_layer.track_matte_layer_uid = created_uid_by_ae_id[ae_lyr.matte_layer_id]
                else:
                    ml_layer.track_matte_layer_uid = "ABOVE"
                effects_engine.rebuild_layer_material(sc, ml_layer)

            # Keyframes
            if li >= 0:
                tr = ae_lyr.transforms
                if "ADBE Position" in tr and tr["ADBE Position"].keyframes:
                    kfs = []
                    for kf in tr["ADBE Position"].keyframes:
                        v = kf.values
                        f = int(round(kf.time_sec * fps)) + 1
                        kfs.append((
                            f,
                            _ae_pos_to_ml(
                                v[0],
                                v[1] if len(v) >= 2 else comp.height * 0.5,
                                v[2] if len(v) >= 3 else 0.0,
                                comp.width, comp.height, fw, fh,
                            ),
                            kf.interp,
                        ))
                    _apply_keyframes_for_stream(sc, li, "position", kfs, report)

                if "ADBE Scale" in tr and tr["ADBE Scale"].keyframes:
                    kfs = []
                    for kf in tr["ADBE Scale"].keyframes:
                        v = kf.values
                        f = int(round(kf.time_sec * fps)) + 1
                        kfs.append((
                            f,
                            (v[0], v[1] if len(v) >= 2 else v[0], v[2] if len(v) >= 3 else 100.0),
                            kf.interp,
                        ))
                    _apply_keyframes_for_stream(sc, li, "scale", kfs, report)

                if "ADBE Rotate Z" in tr and tr["ADBE Rotate Z"].keyframes:
                    kfs = []
                    for kf in tr["ADBE Rotate Z"].keyframes:
                        f = int(round(kf.time_sec * fps)) + 1
                        kfs.append((f, (ml_layer.rotation[0], ml_layer.rotation[1], -kf.values[0]), kf.interp))
                    _apply_keyframes_for_stream(sc, li, "rotation", kfs, report)

                if "ADBE Opacity" in tr and tr["ADBE Opacity"].keyframes:
                    kfs = []
                    for kf in tr["ADBE Opacity"].keyframes:
                        f = int(round(kf.time_sec * fps)) + 1
                        kfs.append((f, max(0.0, min(100.0, kf.values[0])), kf.interp))
                    _apply_keyframes_for_stream(sc, li, "opacity", kfs, report)

        effects_engine.sync_adjustment_compositor(sc)
        layer_manager.sync_all_visibility(sc)

    if primary_scene is not None:
        exporter.apply_project_color_depth(primary_scene, proj.bit_depth, sync_all_comps=True)
        comp_manager.switch_composition(context, primary_scene)

    notes = []
    if report["missing_footage"]:
        notes.append(f"{len(report['missing_footage'])} missing footage")
    if report["unmapped_effects"]:
        notes.append(f"{len(report['unmapped_effects'])} unmapped FX")
    if report["expressions_found"]:
        notes.append(f"{report['expressions_found']} expression(s) skipped")
    note_str = f" ({', '.join(notes)})" if notes else ""
    msg = (
        f"Imported '{report['file']}': {report['comps_imported']} comp(s), "
        f"{report['layers_imported']} layer(s), {report['keyframes_imported']} keyframe(s), "
        f"{report['effects_mapped']} effect(s){note_str}"
    )
    return True, msg, report


# ---------------------------------------------------------------------------
# RIFX Binary .aep Chunk Builder Helper (for tests & clean-room verification)
# ---------------------------------------------------------------------------

def _pack_chunk(tag: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) % 2 == 1) else b""
    return tag[:4] + struct.pack(">I", len(payload)) + payload + pad


def _pack_list(list_type: bytes, children_bytes: bytes) -> bytes:
    return _pack_chunk(b"LIST", list_type[:4] + children_bytes)


def build_aep_bytes(
    comps: list[dict],
    footage: list[dict] | None = None,
    bit_depth: str = "8",
) -> bytes:
    """Build a valid big-endian RIFX/Egg! binary .aep file from a Python project spec."""
    bpc_byte = {"8": 0, "16": 1, "32": 2}.get(str(bit_depth), 0)
    nhed_data = bytearray(24)
    nhed_data[15] = bpc_byte
    body = bytearray()
    body += _pack_chunk(b"nhed", bytes(nhed_data))

    fold_children = bytearray()

    # 1. Footage items (Solids & Files)
    for ft in (footage or []):
        item_body = bytearray()
        idta = bytearray(60)
        struct.pack_into(">H", idta, 0, 7)  # Footage
        struct.pack_into(">I", idta, 16, int(ft["id"]))
        item_body += _pack_chunk(b"idta", bytes(idta))
        item_body += _pack_chunk(b"Utf8", str(ft.get("name", "Footage")).encode("utf-8"))

        pin_body = bytearray()
        sspc = bytearray(42)
        struct.pack_into(">H", sspc, 30, int(ft.get("width", 1920)))
        struct.pack_into(">H", sspc, 32, int(ft.get("height", 1080)))
        pin_body += _pack_chunk(b"sspc", bytes(sspc))

        if ft.get("kind") == "SOLID":
            r, g, b, a = ft.get("color", (0.2, 0.5, 0.9, 1.0))
            opti = bytearray(24)
            opti[0:4] = b"Soli"
            struct.pack_into(">ffff", opti, 6, a, r, g, b)
            pin_body += _pack_chunk(b"opti", bytes(opti))
        elif ft.get("kind") == "FILE":
            opti = b"Ei  " + b"\x00" * 12
            pin_body += _pack_chunk(b"opti", opti)
            alas_json = json.dumps({"fullpath": ft.get("path", "")}).encode("utf-8")
            pin_body += _pack_list(b"Als2", _pack_chunk(b"alas", alas_json))

        item_body += _pack_list(b"Pin ", bytes(pin_body))
        fold_children += _pack_list(b"Item", bytes(item_body))

    # 2. Composition items
    for comp in comps:
        item_body = bytearray()
        idta = bytearray(60)
        struct.pack_into(">H", idta, 0, 4)  # Comp
        struct.pack_into(">I", idta, 16, int(comp["id"]))
        item_body += _pack_chunk(b"idta", bytes(idta))
        item_body += _pack_chunk(b"Utf8", str(comp.get("name", "Comp 1")).encode("utf-8"))

        ts = int(comp.get("time_scale", 600))
        fps = int(round(comp.get("fps", 30)))
        dur_sec = float(comp.get("duration_sec", 5.0))
        cdta = bytearray(176)
        struct.pack_into(">I", cdta, 4, ts)
        struct.pack_into(">iI", cdta, 32, int(round(dur_sec * ts)), ts)
        bg = comp.get("bg_rgb", (0.0, 0.0, 0.0))
        cdta[136] = int(max(0, min(255, round(bg[0] * 255))))
        cdta[137] = int(max(0, min(255, round(bg[1] * 255))))
        cdta[138] = int(max(0, min(255, round(bg[2] * 255))))
        struct.pack_into(">H", cdta, 140, int(comp.get("width", 1920)))
        struct.pack_into(">H", cdta, 142, int(comp.get("height", 1080)))
        struct.pack_into(">H", cdta, 156, fps)
        item_body += _pack_chunk(b"cdta", bytes(cdta))

        for lyr in comp.get("layers", []):
            lbody = bytearray()
            ldta = bytearray(136)
            struct.pack_into(">I", ldta, 0, int(lyr.get("id", 1)))
            struct.pack_into(">iI", ldta, 24, int(round(float(lyr.get("in_sec", 0.0)) * ts)), ts)
            struct.pack_into(">iI", ldta, 32, int(round(float(lyr.get("out_sec", dur_sec)) * ts)), ts)
            flags = 0
            if lyr.get("visible", True):
                flags |= 0x01
            if lyr.get("effects_active", True):
                flags |= 0x04
            if lyr.get("locked", False):
                flags |= 0x20
            if lyr.get("is_adjustment", False):
                flags |= 0x200
            if lyr.get("is_3d", False):
                flags |= 0x800
            if lyr.get("solo", False):
                flags |= 0x1000
            if lyr.get("is_null", False):
                flags |= 0x2000
            struct.pack_into(">H", ldta, 40, flags)
            struct.pack_into(">I", ldta, 44, int(lyr.get("source_id", 0)))
            struct.pack_into(">H", ldta, 52, int(lyr.get("blend_code", 1)))
            ldta[56] = int(lyr.get("matte_code", 0))
            struct.pack_into(">I", ldta, 108, int(lyr.get("parent_id", 0)))
            ldta[120] = int(lyr.get("label_code", 3))
            struct.pack_into(">I", ldta, 124, int(lyr.get("matte_layer_id", 0)))
            ldta[131] = int(lyr.get("layer_kind", 0))
            lbody += _pack_chunk(b"ldta", bytes(ldta))
            lbody += _pack_chunk(b"Utf8", str(lyr.get("name", "Layer")).encode("utf-8"))

            root_tdgp = bytearray()

            # Transform Group
            tr_spec = lyr.get("transforms", {})
            if tr_spec:
                tr_body = bytearray()
                for mname, st_spec in tr_spec.items():
                    tr_body += _pack_chunk(b"tdmn", mname.encode("utf-8"))
                    tdbs_body = bytearray()
                    vals = st_spec.get("value", [])
                    kfs = st_spec.get("keyframes", [])
                    dims = max(1, len(vals) or (len(kfs[0]["values"]) if kfs else 1))
                    tdb4 = bytearray(20)
                    struct.pack_into(">H", tdb4, 14, dims)
                    tdbs_body += _pack_chunk(b"tdb4", bytes(tdb4))
                    if vals:
                        tdbs_body += _pack_chunk(b"cdat", struct.pack(f">{len(vals)}d", *vals))
                    if kfs:
                        entry_size = 8 + dims * 8
                        lhd3 = bytearray(24)
                        struct.pack_into(">H", lhd3, 10, len(kfs))
                        struct.pack_into(">H", lhd3, 18, entry_size)
                        ldat = bytearray()
                        for kf in kfs:
                            ticks = int(round(float(kf["time_sec"]) * ts))
                            ic = {"LINEAR": 1, "BEZIER": 2, "HOLD": 3}.get(kf.get("interp", "LINEAR"), 1)
                            ldat += struct.pack(">IB3x", ticks, ic)
                            ldat += struct.pack(f">{dims}d", *kf["values"])
                        tdbs_body += _pack_list(b"list", _pack_chunk(b"lhd3", bytes(lhd3)) + _pack_chunk(b"ldat", bytes(ldat)))
                    if st_spec.get("expression"):
                        tdbs_body += _pack_chunk(b"Utf8", st_spec["expression"].encode("utf-8"))
                    tr_body += _pack_list(b"tdbs", bytes(tdbs_body))
                root_tdgp += _pack_chunk(b"tdmn", b"ADBE Transform Group")
                root_tdgp += _pack_list(b"tdgp", bytes(tr_body))

            # Text Document (btdk)
            if lyr.get("text_doc"):
                td = lyr["text_doc"]
                txt_u16 = b"\xfe\xff" + str(td.get("text", "Hello")).encode("utf-16-be")
                col = td.get("fill_rgba", (1.0, 1.0, 1.0, 1.0))
                just = {"LEFT": 0, "RIGHT": 1, "CENTER": 2}.get(td.get("align", "CENTER"), 2)
                btdk_raw = (
                    b"<< /Text (" + txt_u16 + b") "
                    + f"/FontSize {float(td.get('font_size', 72.0))} ".encode("ascii")
                    + f"/Justification {just} ".encode("ascii")
                    + f"/FillColor << /Values [ {col[3]} {col[0]} {col[1]} {col[2]} ] >> >>".encode("ascii")
                )
                root_tdgp += _pack_chunk(b"tdmn", b"ADBE Text Properties")
                root_tdgp += _pack_list(b"tdgp", _pack_list(b"btdk", btdk_raw))

            # Effects
            if lyr.get("effects"):
                fx_parade = bytearray()
                for fx in lyr["effects"]:
                    fx_parade += _pack_chunk(b"tdmn", fx["match_name"].encode("utf-8"))
                    fx_body = bytearray()
                    fx_body += _pack_chunk(b"tdsn", str(fx.get("name", fx["match_name"])).encode("utf-8"))
                    for pval in fx.get("params", []):
                        fx_body += _pack_chunk(b"tdmn", b"param")
                        vals = pval if isinstance(pval, (list, tuple)) else [float(pval)]
                        tdb4 = bytearray(20)
                        struct.pack_into(">H", tdb4, 14, len(vals))
                        fx_body += _pack_list(
                            b"tdbs",
                            _pack_chunk(b"tdb4", bytes(tdb4)) + _pack_chunk(b"cdat", struct.pack(f">{len(vals)}d", *vals)),
                        )
                    fx_parade += _pack_list(b"tdgp", bytes(fx_body))
                root_tdgp += _pack_chunk(b"tdmn", b"ADBE Effect Parade")
                root_tdgp += _pack_list(b"tdgp", bytes(fx_parade))

            # Shape Vectors (ADBE Root Vectors Group)
            if lyr.get("shape_info"):
                si = lyr["shape_info"]
                vec_body = bytearray()
                sk = si.get("shape_kind", "RECT")
                prim_mn = {
                    "ELLIPSE": b"ADBE Vector Shape - Ellipse",
                    "RING": b"ADBE Vector Shape - Ellipse",
                    "STAR": b"ADBE Vector Shape - Star",
                    "POLYGON": b"ADBE Vector Shape - Star",
                }.get(sk, b"ADBE Vector Shape - Rect")
                vec_body += _pack_chunk(b"tdmn", prim_mn)
                vec_body += _pack_list(b"tdgp", b"")
                if si.get("has_fill", True):
                    fc = si.get("fill_rgba", (0.2, 0.55, 0.98, 1.0))
                    tdb4 = bytearray(20)
                    struct.pack_into(">H", tdb4, 14, 4)
                    fill_body = _pack_chunk(b"tdmn", b"ADBE Vector Fill Color") + _pack_list(
                        b"tdbs",
                        _pack_chunk(b"tdb4", bytes(tdb4)) + _pack_chunk(b"cdat", struct.pack(">4d", fc[0], fc[1], fc[2], fc[3])),
                    )
                    vec_body += _pack_chunk(b"tdmn", b"ADBE Vector Graphic - Fill")
                    vec_body += _pack_list(b"tdgp", bytes(fill_body))
                if si.get("has_stroke", False):
                    sc_col = si.get("stroke_rgba", (1.0, 1.0, 1.0, 1.0))
                    sw_px = float(si.get("stroke_width", 0.03)) * 200.0
                    tdb4_c = bytearray(20)
                    struct.pack_into(">H", tdb4_c, 14, 4)
                    tdb4_w = bytearray(20)
                    struct.pack_into(">H", tdb4_w, 14, 1)
                    st_body = (
                        _pack_chunk(b"tdmn", b"ADBE Vector Stroke Color")
                        + _pack_list(b"tdbs", _pack_chunk(b"tdb4", bytes(tdb4_c)) + _pack_chunk(b"cdat", struct.pack(">4d", sc_col[0], sc_col[1], sc_col[2], sc_col[3])))
                        + _pack_chunk(b"tdmn", b"ADBE Vector Stroke Width")
                        + _pack_list(b"tdbs", _pack_chunk(b"tdb4", bytes(tdb4_w)) + _pack_chunk(b"cdat", struct.pack(">d", sw_px)))
                    )
                    vec_body += _pack_chunk(b"tdmn", b"ADBE Vector Graphic - Stroke")
                    vec_body += _pack_list(b"tdgp", bytes(st_body))
                root_tdgp += _pack_chunk(b"tdmn", b"ADBE Root Vectors Group")
                root_tdgp += _pack_list(b"tdgp", bytes(vec_body))

            # Masks
            if lyr.get("masks"):
                mk_parade = bytearray()
                for mk in lyr["masks"]:
                    mk_parade += _pack_chunk(b"tdmn", b"ADBE Mask Atom")
                    mk_body = bytearray()
                    mk_body += _pack_chunk(b"tdsn", str(mk.get("name", "Mask 1")).encode("utf-8"))
                    mcode = {"NONE": 0, "ADD": 1, "SUBTRACT": 2, "INTERSECT": 3}.get(mk.get("mode", "ADD"), 1)
                    mk_body += _pack_chunk(b"mkif", bytes([1 if mk.get("inverted") else 0, mcode]))
                    mk_parade += _pack_list(b"tdgp", bytes(mk_body))
                root_tdgp += _pack_chunk(b"tdmn", b"ADBE Mask Parade")
                root_tdgp += _pack_list(b"tdgp", bytes(mk_parade))

            lbody += _pack_list(b"tdgp", bytes(root_tdgp))
            item_body += _pack_list(b"Layr", bytes(lbody))

        fold_children += _pack_list(b"Item", bytes(item_body))

    body += _pack_list(b"Fold", bytes(fold_children))
    return b"RIFX" + struct.pack(">I", 4 + len(body)) + b"Egg!" + bytes(body)


# ---------------------------------------------------------------------------
# MotionLayers -> After Effects Exporter (.aep, .aepx XML, and .jsx Script)
# ---------------------------------------------------------------------------

_ML_BLEND_TO_AE = {
    "NORMAL": 1,
    "DARKEN": 4,
    "MULTIPLY": 5,
    "COLOR_BURN": 6,
    "ADD": 9,
    "LIGHTEN": 10,
    "SCREEN": 11,
    "COLOR_DODGE": 12,
    "OVERLAY": 15,
    "SOFT_LIGHT": 16,
    "HARD_LIGHT": 17,
    "DIFFERENCE": 23,
    "EXCLUSION": 25,
    "COLOR": 29,
}

_ML_BLEND_TO_JSX = {
    "NORMAL": "BlendingMode.NORMAL",
    "DARKEN": "BlendingMode.DARKEN",
    "MULTIPLY": "BlendingMode.MULTIPLY",
    "COLOR_BURN": "BlendingMode.COLOR_BURN",
    "ADD": "BlendingMode.ADD",
    "LIGHTEN": "BlendingMode.LIGHTEN",
    "SCREEN": "BlendingMode.SCREEN",
    "COLOR_DODGE": "BlendingMode.COLOR_DODGE",
    "OVERLAY": "BlendingMode.OVERLAY",
    "SOFT_LIGHT": "BlendingMode.SOFT_LIGHT",
    "HARD_LIGHT": "BlendingMode.HARD_LIGHT",
    "DIFFERENCE": "BlendingMode.DIFFERENCE",
    "EXCLUSION": "BlendingMode.EXCLUSION",
    "COLOR": "BlendingMode.COLOR",
}

_ML_MATTE_TO_AE = {
    "NONE": 0,
    "ALPHA": 1,
    "ALPHA_INV": 2,
    "LUMA": 3,
    "LUMA_INV": 4,
}

_ML_MATTE_TO_JSX = {
    "NONE": "TrackMatteType.NO_TRACK_MATTE",
    "ALPHA": "TrackMatteType.ALPHA",
    "ALPHA_INV": "TrackMatteType.ALPHA_INVERTED",
    "LUMA": "TrackMatteType.LUMA",
    "LUMA_INV": "TrackMatteType.LUMA_INVERTED",
}

_ML_LABEL_TO_AE = {
    "GRAY": 0,
    "RED": 1,
    "YELLOW": 2,
    "CYAN": 3,
    "PINK": 4,
    "PURPLE": 5,
    "ORANGE": 6,
    "MINT": 7,
    "BLUE": 8,
    "GREEN": 9,
}

_ML_EFFECT_TO_AE = {
    "GAUSSIAN_BLUR": ("ADBE Gaussian Blur 2", "Gaussian Blur"),
    "DIRECTIONAL_BLUR": ("ADBE Motion Blur", "Directional Blur"),
    "RADIAL_BLUR": ("ADBE Radial Blur", "Radial Blur"),
    "SHARPEN": ("ADBE Sharpen", "Sharpen"),
    "GLOW": ("ADBE Glo2", "Glow"),
    "NEON_GLOW": ("ADBE Glo2", "Neon Glow"),
    "DROP_SHADOW": ("ADBE Drop Shadow", "Drop Shadow"),
    "STROKE_OUTLINE": ("ADBE Simple Choker", "Stroke Outline"),
    "POSTERIZE": ("ADBE Posterize", "Posterize"),
    "THRESHOLD": ("ADBE Threshold2", "Threshold"),
    "MOSAIC": ("ADBE Mosaic", "Mosaic"),
    "GRADIENT_RAMP": ("ADBE Ramp", "Gradient Ramp"),
    "FOUR_COLOR_GRADIENT": ("ADBE 4ColorGradient", "4-Color Gradient"),
    "FILL_COLOR": ("ADBE Fill", "Fill"),
    "CHECKER_GRID": ("ADBE Checkerboard", "Checkerboard"),
    "NOISE_PLASMA": ("ADBE Fractal Noise", "Fractal Noise"),
    "BRIGHT_CONTRAST": ("ADBE Brightness & Contrast 2", "Brightness & Contrast"),
    "HUE_SATURATION": ("ADBE HUE SATURATION", "Hue/Saturation"),
    "EXPOSURE": ("ADBE Exposure2", "Exposure"),
    "LEVELS": ("ADBE Easy Levels2", "Levels"),
    "TINT": ("ADBE Tint", "Tint"),
    "TRITONE": ("ADBE Tritone", "Tritone"),
    "INVERT": ("ADBE Invert", "Invert"),
    "TURBULENT_DISPLACE": ("ADBE Turbulent Displace", "Turbulent Displace"),
    "WAVE_WARP": ("ADBE Wave Warp", "Wave Warp"),
    "FILM_GRAIN": ("ADBE Add Grain", "Add Grain"),
    "VIGNETTE": ("CC Vignette", "Vignette"),
    "SCANLINES": ("ADBE Venetian Blinds", "Venetian Blinds"),
}


def _ml_pos_to_ae(mx: float, my: float, mz: float, comp_w: int, comp_h: int, fw: float, fh: float) -> list[float]:
    cw = max(1.0, float(comp_w))
    ch = max(1.0, float(comp_h))
    fw_s = max(1e-5, float(fw))
    fh_s = max(1e-5, float(fh))
    ax = cw * 0.5 + (float(mx) / fw_s) * cw
    ay = ch * 0.5 - (float(my) / fh_s) * ch
    az = -(float(mz) / fw_s) * cw
    return [ax, ay, az]


def _ml_anchor_to_ae(ax: float, ay: float, az: float, src_w: int, src_h: int, comp_w: int, comp_h: int, fw: float, fh: float, is_text: bool = False) -> list[float]:
    cw = max(1.0, float(comp_w))
    ch = max(1.0, float(comp_h))
    fw_s = max(1e-5, float(fw))
    fh_s = max(1e-5, float(fh))
    dx = (float(ax) / fw_s) * cw
    dy = -(float(ay) / fh_s) * ch
    dz = -(float(az) / fw_s) * cw
    if is_text:
        return [dx, dy, dz]
    return [float(src_w) * 0.5 + dx, float(src_h) * 0.5 + dy, dz]


def _extract_layer_keyframes(scene, layer_index: int, prop_name: str, dims: int, fps: float) -> list[dict]:
    """Read real Blender F-Curve keyframes for a MotionLayers layer property."""
    from . import compat

    dp = f"motion_layers.layers[{layer_index}].{prop_name}"
    curves = {}
    for fc in compat.get_action_fcurves(scene):
        if fc.data_path == dp:
            idx = int(getattr(fc, "array_index", 0))
            curves[idx] = fc
    if not curves:
        return []

    frames = set()
    interp_by_frame = {}
    for fc in curves.values():
        for kp in fc.keyframe_points:
            f = int(round(kp.co.x))
            frames.add(f)
            raw_interp = str(getattr(kp, "interpolation", "LINEAR"))
            interp_by_frame[f] = {"CONSTANT": "HOLD", "BEZIER": "BEZIER"}.get(raw_interp, "LINEAR")

    out = []
    for f in sorted(frames):
        vals = []
        for d in range(dims):
            fc = curves.get(d)
            if fc is not None and hasattr(fc, "evaluate"):
                try:
                    vals.append(float(fc.evaluate(f)))
                    continue
                except Exception:
                    pass
            # Fallback: find matching keyframe point
            v = 0.0
            if fc is not None:
                for kp in fc.keyframe_points:
                    if int(round(kp.co.x)) == f:
                        v = float(kp.co.y)
                        break
            vals.append(v)
        out.append({
            "time_sec": max(0.0, (f - 1) / max(1.0, float(fps))),
            "values": vals,
            "interp": interp_by_frame.get(f, "LINEAR"),
        })
    return out


def _ml_effect_to_ae_params(eff, comp_h: int) -> list:
    ch = max(1.0, float(comp_h))
    et = eff.effect_type
    if et in ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR"):
        return [float(eff.radius) * ch]
    if et == "SHARPEN":
        return [float(eff.amount) * 50.0]
    if et in ("GLOW", "NEON_GLOW"):
        return [float(eff.threshold) * 100.0]
    if et == "POSTERIZE":
        return [float(eff.scale)]
    if et == "THRESHOLD":
        return [float(eff.threshold) * 255.0]
    if et == "MOSAIC":
        return [float(eff.scale) * 10.0]
    if et == "BRIGHT_CONTRAST":
        return [float(eff.offset_x) * 100.0]
    if et == "EXPOSURE":
        return [float(eff.amount)]
    if et == "FILM_GRAIN":
        return [float(eff.amount) * 100.0]
    if et == "TURBULENT_DISPLACE":
        return [float(eff.amount) * 100.0]
    if et == "WAVE_WARP":
        return [float(eff.amount) * 50.0]
    if et == "FILL_COLOR":
        c = eff.color_a
        return [[float(c[0]), float(c[1]), float(c[2]), float(c[3])]]
    return [float(eff.amount)]


def collect_project_export_spec(context, all_comps: bool = True) -> dict:
    """Collect MotionLayers compositions, layers, keyframes, masks, and effects into an AE export spec."""
    from . import comp_manager, exporter, layer_manager

    active_sc = context.scene if (context and getattr(context, "scene", None)) else getattr(bpy.context, "scene", None)
    if active_sc is None:
        return {"bit_depth": "8", "footage": [], "comps": []}

    raw_scenes = comp_manager.list_compositions(active_sc) if all_comps else [active_sc]
    if not raw_scenes:
        raw_scenes = [active_sc]

    # Topological order: leaf pre-comps first, parent comps last
    sc_by_name = {s.name: s for s in raw_scenes}
    visited = set()
    visiting = set()
    ordered_scenes = []

    def _visit_scene(sname: str):
        if sname in visited or sname in visiting:
            return
        visiting.add(sname)
        sc = sc_by_name.get(sname)
        if sc is not None and hasattr(sc, "motion_layers"):
            for lyr in sc.motion_layers.layers:
                if lyr.layer_type == "PRECOMP":
                    ref = getattr(lyr, "source_scene", None)
                    if ref is not None and ref.name in sc_by_name and ref.name != sname:
                        _visit_scene(ref.name)
            ordered_scenes.append(sc)
        visiting.discard(sname)
        visited.add(sname)

    for s in raw_scenes:
        _visit_scene(s.name)

    next_item_id = 10
    footage_list = []
    comp_id_by_name = {}
    for sc in ordered_scenes:
        comp_id_by_name[sc.name] = next_item_id
        next_item_id += 1

    comps_out = []
    for sc in ordered_scenes:
        ml = sc.motion_layers
        comp_w = max(16, int(sc.render.resolution_x))
        comp_h = max(16, int(sc.render.resolution_y))
        fps = max(1, int(sc.render.fps))
        dur_frames = max(1, int(sc.frame_end) - int(sc.frame_start) + 1)
        dur_sec = dur_frames / float(fps)
        bg_rgb = comp_manager.get_comp_background_color(sc)

        cam = layer_manager.get_comp_camera(sc)
        fw, fh = layer_manager.compute_frustum_dimensions(cam, ml.comp_plane_distance, comp_w, comp_h)

        # Assign stable layer IDs (1..N) and map object_ref / uid -> AE layer ID
        layer_id_by_uid = {}
        layer_id_by_obj = {}
        for idx, lyr in enumerate(ml.layers):
            lid = idx + 1
            layer_id_by_uid[lyr.uid] = lid
            if lyr.object_ref is not None:
                layer_id_by_obj[lyr.object_ref] = lid

        layers_out = []
        for idx, lyr in enumerate(ml.layers):
            lid = idx + 1
            ltype = lyr.layer_type
            source_id = 0
            layer_kind = 0
            is_adj = (ltype == "ADJUSTMENT")
            is_null = (ltype == "NULL")
            text_doc = None
            shape_info = None

            if ltype == "TEXT":
                layer_kind = 3
                c = getattr(lyr, "text_color", (1.0, 1.0, 1.0, 1.0))
                text_doc = {
                    "text": lyr.text_body or lyr.name,
                    "font_size": max(8.0, float(getattr(lyr, "font_size", 0.85)) * comp_h * 0.14),
                    "align": str(getattr(lyr, "text_align_x", "CENTER")),
                    "fill_rgba": (float(c[0]), float(c[1]), float(c[2]), float(c[3])),
                }
            elif ltype == "SHAPE":
                layer_kind = 4
                fc = getattr(lyr, "fill_color", (0.2, 0.52, 0.96, 1.0))
                sc_col = getattr(lyr, "stroke_color", (1.0, 1.0, 1.0, 1.0))
                shape_info = {
                    "shape_kind": str(getattr(lyr, "shape_kind", "RECT")),
                    "has_fill": bool(getattr(lyr, "fill_enabled", True)),
                    "fill_rgba": (float(fc[0]), float(fc[1]), float(fc[2]), float(fc[3])),
                    "has_stroke": bool(getattr(lyr, "stroke_enabled", True)),
                    "stroke_rgba": (float(sc_col[0]), float(sc_col[1]), float(sc_col[2]), float(sc_col[3])),
                    "stroke_width": float(getattr(lyr, "stroke_width", 0.04)),
                }
            elif ltype == "PRECOMP":
                ref_sc = getattr(lyr, "source_scene", None)
                if ref_sc is not None and ref_sc.name in comp_id_by_name:
                    source_id = comp_id_by_name[ref_sc.name]
            elif ltype in ("IMAGE", "VIDEO"):
                fid = next_item_id
                next_item_id += 1
                raw_fp = str(getattr(lyr, "media_path", "") or "")
                abs_fp = bpy.path.abspath(raw_fp) if (raw_fp and hasattr(bpy, "path")) else raw_fp
                footage_list.append({
                    "id": fid,
                    "name": lyr.name,
                    "kind": "FILE",
                    "width": comp_w,
                    "height": comp_h,
                    "path": abs_fp,
                })
                source_id = fid
            elif ltype in ("SOLID", "REFLECTIVE_FLOOR"):
                fid = next_item_id
                next_item_id += 1
                c = getattr(lyr, "solid_color" if ltype == "SOLID" else "floor_color", (0.2, 0.5, 0.9, 1.0))
                footage_list.append({
                    "id": fid,
                    "name": lyr.name,
                    "kind": "SOLID",
                    "width": comp_w,
                    "height": comp_h,
                    "color": (float(c[0]), float(c[1]), float(c[2]), float(c[3])),
                })
                source_id = fid

            # Static + keyframed transforms
            is_text = (ltype == "TEXT")
            ae_pos = _ml_pos_to_ae(lyr.position[0], lyr.position[1], lyr.position[2], comp_w, comp_h, fw, fh)
            ae_anc = _ml_anchor_to_ae(
                lyr.anchor_point[0], lyr.anchor_point[1], lyr.anchor_point[2],
                comp_w, comp_h, comp_w, comp_h, fw, fh, is_text=is_text,
            )
            ae_scl = [float(lyr.scale[0]), float(lyr.scale[1]), float(lyr.scale[2])]
            ae_rz = -float(lyr.rotation[2])

            pos_kfs = []
            for kf in _extract_layer_keyframes(sc, idx, "position", 3, fps):
                v = kf["values"]
                pos_kfs.append({
                    "time_sec": kf["time_sec"],
                    "values": _ml_pos_to_ae(v[0], v[1], v[2], comp_w, comp_h, fw, fh),
                    "interp": kf["interp"],
                })
            scl_kfs = _extract_layer_keyframes(sc, idx, "scale", 3, fps)
            rot_kfs = []
            for kf in _extract_layer_keyframes(sc, idx, "rotation", 3, fps):
                rot_kfs.append({
                    "time_sec": kf["time_sec"],
                    "values": [-kf["values"][2]],
                    "interp": kf["interp"],
                })
            opa_kfs = _extract_layer_keyframes(sc, idx, "opacity", 1, fps)

            transforms = {
                "ADBE Anchor Point": {"value": ae_anc},
                "ADBE Position": {"value": ae_pos, "keyframes": pos_kfs},
                "ADBE Scale": {"value": ae_scl, "keyframes": scl_kfs},
                "ADBE Rotate Z": {"value": [ae_rz], "keyframes": rot_kfs},
                "ADBE Opacity": {"value": [float(lyr.opacity)], "keyframes": opa_kfs},
            }
            if abs(float(lyr.rotation[0])) > 1e-4:
                transforms["ADBE Rotate X"] = {"value": [float(lyr.rotation[0])]}
            if abs(float(lyr.rotation[1])) > 1e-4:
                transforms["ADBE Rotate Y"] = {"value": [float(lyr.rotation[1])]}

            # Parenting & Track Matte
            parent_id = layer_id_by_obj.get(lyr.parent_object, 0) if lyr.parent_object is not None else 0
            matte_code = _ML_MATTE_TO_AE.get(lyr.track_matte_type, 0)
            matte_layer_id = 0
            if matte_code > 0:
                muid = str(getattr(lyr, "track_matte_layer_uid", "ABOVE") or "ABOVE")
                if muid == "ABOVE" and idx > 0:
                    matte_layer_id = idx  # 1-based ID of layer directly above
                else:
                    matte_layer_id = layer_id_by_uid.get(muid, 0)

            # Effects
            fx_out = []
            for eff in lyr.effects:
                if not eff.enabled:
                    continue
                mapped = _ML_EFFECT_TO_AE.get(eff.effect_type)
                if mapped is None:
                    continue
                ae_mn, ae_nm = mapped
                fx_out.append({
                    "match_name": ae_mn,
                    "name": ae_nm,
                    "params": _ml_effect_to_ae_params(eff, comp_h),
                })

            # Masks
            mk_out = []
            for mk in lyr.masks:
                mk_out.append({
                    "name": mk.name,
                    "mode": str(mk.mode),
                    "inverted": bool(mk.inverted),
                })

            layers_out.append({
                "id": lid,
                "name": lyr.name,
                "layer_type": ltype,
                "layer_kind": layer_kind,
                "source_id": source_id,
                "in_sec": max(0.0, (int(lyr.in_frame) - 1) / float(fps)),
                "out_sec": max(1.0 / float(fps), (int(lyr.out_frame) - 1) / float(fps)),
                "visible": bool(lyr.visible),
                "locked": bool(lyr.locked),
                "solo": bool(lyr.solo),
                "is_3d": bool(lyr.is_3d),
                "is_adjustment": is_adj,
                "is_null": is_null,
                "blend_mode": str(lyr.blend_mode),
                "blend_code": _ML_BLEND_TO_AE.get(lyr.blend_mode, 1),
                "matte_mode": str(lyr.track_matte_type),
                "matte_code": matte_code,
                "matte_layer_id": matte_layer_id,
                "parent_id": parent_id,
                "label_code": _ML_LABEL_TO_AE.get(lyr.label_color, 3),
                "transforms": transforms,
                "text_doc": text_doc,
                "shape_info": shape_info,
                "effects": fx_out,
                "masks": mk_out,
            })

        comps_out.append({
            "id": comp_id_by_name[sc.name],
            "name": sc.name,
            "width": comp_w,
            "height": comp_h,
            "fps": fps,
            "duration_sec": dur_sec,
            "bg_rgb": bg_rgb,
            "layers": layers_out,
        })

    return {
        "bit_depth": exporter.get_project_bpc(active_sc),
        "footage": footage_list,
        "comps": comps_out,
    }


def _chunk_to_xml_element(chunk: AepChunk) -> ET.Element:
    """Convert an AepChunk tree into an After Effects .aepx XML element."""
    if chunk.tag == "LIST":
        ltag = "Pin" if chunk.list_type == "Pin " else chunk.list_type
        el = ET.Element(ltag or "List")
        if chunk.data:
            el.set("bdata", chunk.data.hex())
        for ch in chunk.children:
            el.append(_chunk_to_xml_element(ch))
        return el
    if chunk.tag == "Utf8":
        el = ET.Element("string")
        el.text = chunk.text_value()
        return el
    if chunk.tag in ("tdmn", "tdsn", "alas"):
        el = ET.Element(chunk.tag)
        el.text = chunk.text_value()
        return el
    el = ET.Element(chunk.tag)
    if chunk.data:
        el.set("bdata", chunk.data.hex())
    for ch in chunk.children:
        el.append(_chunk_to_xml_element(ch))
    return el


def build_aepx_bytes(comps: list[dict], footage: list[dict] | None = None, bit_depth: str = "8") -> bytes:
    """Build an After Effects XML (.aepx) file sharing the exact same chunk hierarchy as .aep."""
    rifx_bytes = build_aep_bytes(comps=comps, footage=footage, bit_depth=bit_depth)
    root_chunk = parse_rifx_bytes(rifx_bytes)
    xml_root = ET.Element("AfterEffectsProject", {"xmlns": "http://www.adobe.com/products/aftereffects"})
    for ch in root_chunk.children:
        xml_root.append(_chunk_to_xml_element(ch))
    try:
        ET.indent(xml_root, space="  ")
    except Exception:
        pass
    xml_body = ET.tostring(xml_root, encoding="utf-8", xml_declaration=True)
    return xml_body


def build_ae_jsx_script(spec: dict) -> str:
    """Build a self-contained After Effects ExtendScript (.jsx) that natively recreates the project in any AE version."""
    lines = [
        "// Generated by MotionLayers — Run in After Effects via File > Scripts > Run Script File...",
        "(function() {",
        "  app.beginUndoGroup('Import MotionLayers Project');",
        "  var proj = app.project || app.newProject();",
        f"  proj.bitsPerChannel = {int(spec.get('bit_depth', '8'))};",
        "  var itemsById = {};",
    ]

    # Footage items
    for ft in spec.get("footage", []):
        fid = int(ft["id"])
        if ft.get("kind") == "FILE" and ft.get("path"):
            fp_js = json.dumps(ft["path"])
            lines.append(f"  try {{ var f{fid} = new File({fp_js}); if (f{fid}.exists) itemsById[{fid}] = proj.importFile(new ImportOptions(f{fid})); }} catch(e) {{}}")

    # Compositions (topological order: pre-comps first)
    for comp in spec.get("comps", []):
        cid = int(comp["id"])
        cname = json.dumps(comp["name"])
        cw, ch = int(comp["width"]), int(comp["height"])
        fps = float(comp["fps"])
        dur = float(comp["duration_sec"])
        bg = comp.get("bg_rgb", (0.0, 0.0, 0.0))
        lines.append(f"  var comp{cid} = proj.items.addComp({cname}, {cw}, {ch}, 1.0, {dur:.4f}, {fps:.3f});")
        lines.append(f"  comp{cid}.bgColor = [{bg[0]:.4f}, {bg[1]:.4f}, {bg[2]:.4f}];")
        lines.append(f"  itemsById[{cid}] = comp{cid};")
        lines.append(f"  var layers_{cid} = {{}};")

        # Create in reverse so AE's top-insertion preserves stack order
        ft_by_id = {int(f["id"]): f for f in spec.get("footage", [])}
        for lyr in reversed(comp.get("layers", [])):
            lid = int(lyr["id"])
            lname = json.dumps(lyr["name"])
            ltype = lyr.get("layer_type", "SOLID")
            v = f"l_{cid}_{lid}"
            if ltype == "NULL":
                lines.append(f"  var {v} = comp{cid}.layers.addNull({dur:.4f}); {v}.name = {lname};")
            elif ltype == "ADJUSTMENT":
                lines.append(f"  var {v} = comp{cid}.layers.addSolid([1,1,1], {lname}, {cw}, {ch}, 1.0, {dur:.4f}); {v}.adjustmentLayer = true;")
            elif ltype == "TEXT":
                td = lyr.get("text_doc") or {}
                txt_js = json.dumps(td.get("text", lyr["name"]))
                col = td.get("fill_rgba", (1.0, 1.0, 1.0, 1.0))
                fsz = float(td.get("font_size", 72.0))
                lines.append(f"  var {v} = comp{cid}.layers.addText({txt_js}); {v}.name = {lname};")
                lines.append(f"  try {{ var td = {v}.property('Source Text').value; td.fontSize = {fsz:.2f}; td.fillColor = [{col[0]:.4f}, {col[1]:.4f}, {col[2]:.4f}]; {v}.property('Source Text').setValue(td); }} catch(e) {{}}")
            elif ltype == "SHAPE":
                lines.append(f"  var {v} = comp{cid}.layers.addShape(); {v}.name = {lname};")
            elif ltype in ("PRECOMP", "IMAGE", "VIDEO") and int(lyr.get("source_id", 0)) > 0:
                sid = int(lyr["source_id"])
                lines.append(f"  var {v} = itemsById[{sid}] ? comp{cid}.layers.add(itemsById[{sid}], {dur:.4f}) : comp{cid}.layers.addSolid([0.4,0.1,0.4], {lname}, {cw}, {ch}, 1.0, {dur:.4f}); {v}.name = {lname};")
            else:
                ft = ft_by_id.get(int(lyr.get("source_id", 0)), {})
                col = ft.get("color", (0.2, 0.5, 0.9, 1.0))
                lines.append(f"  var {v} = comp{cid}.layers.addSolid([{col[0]:.4f}, {col[1]:.4f}, {col[2]:.4f}], {lname}, {cw}, {ch}, 1.0, {dur:.4f});")

            lines.append(f"  layers_{cid}[{lid}] = {v};")
            lines.append(f"  {v}.enabled = {'true' if lyr.get('visible', True) else 'false'};")
            lines.append(f"  {v}.locked = {'true' if lyr.get('locked', False) else 'false'};")
            lines.append(f"  {v}.solo = {'true' if lyr.get('solo', False) else 'false'};")
            lines.append(f"  {v}.threeDLayer = {'true' if lyr.get('is_3d', False) else 'false'};")
            lines.append(f"  {v}.inPoint = {float(lyr.get('in_sec', 0.0)):.4f}; {v}.outPoint = {float(lyr.get('out_sec', dur)):.4f};")
            bm_js = _ML_BLEND_TO_JSX.get(lyr.get("blend_mode", "NORMAL"), "BlendingMode.NORMAL")
            lines.append(f"  {v}.blendingMode = {bm_js};")

            tr = lyr.get("transforms", {})
            for ae_mn, prop_label in (
                ("ADBE Anchor Point", "Anchor Point"),
                ("ADBE Position", "Position"),
                ("ADBE Scale", "Scale"),
                ("ADBE Rotate Z", "Rotation"),
                ("ADBE Opacity", "Opacity"),
            ):
                st = tr.get(ae_mn)
                if not st:
                    continue
                kfs = st.get("keyframes", [])
                if kfs:
                    for kf in kfs:
                        val_js = f"{kf['values'][0]:.4f}" if len(kf["values"]) == 1 else json.dumps([round(x, 4) for x in kf["values"]])
                        lines.append(f"  {v}.property('Transform').property('{prop_label}').setValueAtTime({kf['time_sec']:.4f}, {val_js});")
                elif st.get("value"):
                    vals = st["value"]
                    val_js = f"{vals[0]:.4f}" if len(vals) == 1 else json.dumps([round(x, 4) for x in vals])
                    lines.append(f"  {v}.property('Transform').property('{prop_label}').setValue({val_js});")

            for fx in lyr.get("effects", []):
                mn_js = json.dumps(fx["match_name"])
                lines.append(f"  try {{ {v}.property('Effects').addProperty({mn_js}); }} catch(e) {{}}")

        # Pass 2: Parenting & Track Mattes
        for lyr in comp.get("layers", []):
            lid = int(lyr["id"])
            pid = int(lyr.get("parent_id", 0))
            if pid > 0:
                lines.append(f"  if (layers_{cid}[{lid}] && layers_{cid}[{pid}]) layers_{cid}[{lid}].parent = layers_{cid}[{pid}];")
            mm = lyr.get("matte_mode", "NONE")
            if mm != "NONE":
                mm_js = _ML_MATTE_TO_JSX.get(mm, "TrackMatteType.NO_TRACK_MATTE")
                mid = int(lyr.get("matte_layer_id", 0))
                if mid > 0:
                    lines.append(f"  try {{ layers_{cid}[{lid}].setTrackMatte(layers_{cid}[{mid}], {mm_js}); }} catch(e) {{ layers_{cid}[{lid}].trackMatteType = {mm_js}; }}")
                else:
                    lines.append(f"  layers_{cid}[{lid}].trackMatteType = {mm_js};")

    lines.append("  app.endUndoGroup();")
    lines.append("})();")
    return "\n".join(lines) + "\n"


def export_blender_to_aep(
    context,
    filepath: str,
    export_format: str = "AUTO",
    all_comps: bool = True,
) -> tuple[bool, str, dict]:
    """Export MotionLayers compositions to After Effects (.aep binary, .aepx XML, or .jsx ExtendScript)."""
    if not filepath:
        return False, "No export filepath provided", {}

    ext = os.path.splitext(filepath)[1].lower()
    fmt = export_format.upper()
    if fmt == "AUTO":
        if ext == ".aepx":
            fmt = "AEPX"
        elif ext == ".jsx":
            fmt = "JSX"
        else:
            fmt = "AEP"

    desired_ext = {"AEP": ".aep", "AEPX": ".aepx", "JSX": ".jsx"}.get(fmt, ".aep")
    out_path = filepath if ext == desired_ext else (filepath + desired_ext if not ext else os.path.splitext(filepath)[0] + desired_ext)

    spec = collect_project_export_spec(context, all_comps=all_comps)
    if not spec["comps"]:
        return False, "No compositions available to export", {}

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    try:
        if fmt == "AEPX":
            raw = build_aepx_bytes(spec["comps"], footage=spec["footage"], bit_depth=spec["bit_depth"])
            with open(out_path, "wb") as fh:
                fh.write(raw)
        elif fmt == "JSX":
            script = build_ae_jsx_script(spec)
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(script)
        else:
            raw = build_aep_bytes(spec["comps"], footage=spec["footage"], bit_depth=spec["bit_depth"])
            with open(out_path, "wb") as fh:
                fh.write(raw)
    except Exception as exc:
        return False, f"Export failed: {exc}", {}

    n_comps = len(spec["comps"])
    n_layers = sum(len(c["layers"]) for c in spec["comps"])
    rep = {"filepath": out_path, "format": fmt, "comps_exported": n_comps, "layers_exported": n_layers}
    return True, f"Exported {fmt} '{os.path.basename(out_path)}' ({n_comps} comp(s), {n_layers} layer(s))", rep

