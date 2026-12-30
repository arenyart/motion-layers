# SPDX-License-Identifier: GPL-3.0-or-later
"""Full After Effects-style GPU Interface Chrome (Top Toolbar, Left Effect Controls/Properties Dock,
Right Searchable Effects & Presets Dock, Viewer Status Bar, Draggable Scrub Values, and Floating Menus).

100% OpenGL & Vulkan safe via Blender's `gpu` + `blf` modules (zero legacy `bgl`).
"""

import ast
from contextlib import contextmanager
import math
import time
import uuid
import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader

from . import animation, comp_manager, compat, effects_engine, exporter, layer_manager, panel_layout, project_folders, templates
from .properties import (
    BLEND_MODE_ITEMS,
    EASE_TYPE_ITEMS,
    EFFECT_TYPE_ITEMS,
    LABEL_COLOR_RGBA,
    SHAPE_KIND_ITEMS,
    TEXT_ANIMATOR_PRESET_ITEMS,
    TRACK_MATTE_ITEMS,
)


# ---------------------------------------------------------------------------
# Authentic Adobe After Effects / EffectCraft Pro Dark Slate-Charcoal Palette
# ---------------------------------------------------------------------------

AE_BG_DARK = (0.078, 0.080, 0.088, 1.0)        # #141416 deep tab strip / canvas backdrop
AE_BG_PANEL = (0.112, 0.115, 0.125, 1.0)       # #1C1D20 neutral dark slate panel body
AE_BG_HEADER = (0.138, 0.142, 0.156, 1.0)      # #232428 active tab / toolbar / column header
AE_BG_CARD = (0.128, 0.132, 0.145, 1.0)        # #212225 effect card / subtle section strip
AE_BG_BTN = (0.162, 0.168, 0.186, 1.0)         # #292B2F raised button fill
AE_BG_INPUT = (0.068, 0.072, 0.082, 1.0)       # #111215 recessed search / edit input
AE_BG_HOVER = (0.210, 0.218, 0.242, 1.0)       # #36383E crisp hover highlight
AE_BG_SELECT = (0.275, 0.295, 0.330, 1.0)      # #464B54 active list row
AE_BORDER = (0.045, 0.048, 0.055, 1.0)         # #0B0C0E crisp 1px outer panel divider
AE_BORDER_SUB = (0.225, 0.232, 0.258, 0.95)    # #393B42 subtle inner hairline
AE_TOP_SHEEN = (1.0, 1.0, 1.0, 0.055)          # delicate 1px top surface specular highlight
AE_BLUE = (0.180, 0.555, 0.940, 1.0)           # #2E8EF0 After Effects electric blue
AE_BLUE_BRIGHT = (0.340, 0.695, 1.000, 1.0)    # #57B1FF bright hover/focus blue
AE_BLUE_DIM = (0.140, 0.355, 0.610, 0.95)
AE_BLUE_TEXT = (0.345, 0.680, 1.000, 1.0)      # #58ADFF crisp scrubbable blue readout
AE_CYAN_3D = (0.165, 0.855, 0.895, 1.0)
AE_PURPLE_FX = (0.735, 0.455, 0.990, 1.0)
AE_AMBER_MASK = (1.000, 0.820, 0.260, 1.0)
AE_TEXT = (0.875, 0.882, 0.898, 1.0)           # #DFE1E5 crisp high-contrast off-white
AE_TEXT_DIM = (0.560, 0.575, 0.605, 1.0)       # #8F939A clean muted secondary label
AE_RED_PLAY = (0.945, 0.270, 0.295, 1.0)
AE_GREEN_OK = (0.220, 0.745, 0.385, 1.0)       # #38BE62 AE RAM-preview green

MENUBAR_H = 0
TOOLBAR_H = 34
TOP_CHROME_H = MENUBAR_H + TOOLBAR_H
VIEWER_BAR_H = 26
TAB_H = 25
SPLITTER_W = 5


def get_ui_scale() -> float:
    """Return Blender's live HiDPI UI scale factor (1.0 on 1080p, 1.5 on 150% Win, 2.0 on 4K/Retina)."""
    try:
        prefs = bpy.context.preferences
        sys_p = prefs.system
        s = float(getattr(sys_p, "ui_scale", 0.0))
        if s > 0.1:
            return max(1.0, min(3.5, s))
        dpi = float(getattr(sys_p, "dpi", 72.0))
        if dpi > 10.0:
            return max(1.0, min(3.5, dpi / 72.0))
        return max(1.0, min(3.5, float(getattr(sys_p, "pixel_size", 1.0)) * float(getattr(prefs.view, "ui_scale", 1.0))))
    except Exception:
        return 1.0


# ---------------------------------------------------------------------------
# GPU Drawing Helpers (Automatically Scaled by Blender HiDPI ui_scale!)
# ---------------------------------------------------------------------------

_DRAW_ORIGIN = [0.0, 0.0]


@contextmanager
def push_draw_origin(ox: float, oy: float):
    """Temporarily offset all 2D GPU drawing calls by (ox, oy) in logical pixels."""
    prev_x, prev_y = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    _DRAW_ORIGIN[0] = prev_x + float(ox)
    _DRAW_ORIGIN[1] = prev_y + float(oy)
    try:
        yield
    finally:
        _DRAW_ORIGIN[0] = prev_x
        _DRAW_ORIGIN[1] = prev_y


_SCISSOR_STACK: list[tuple[int, int, int, int]] = []


@contextmanager
def push_scissor(x: float, y: float, w: float, h: float):
    """Clip GPU rendering strictly to a panel/body rect (supports nested scissor clipping cleanly)."""
    if hasattr(gpu.state, "scissor_test_set") and hasattr(gpu.state, "scissor_set"):
        s = get_ui_scale()
        sx = max(0, int(round((x + _DRAW_ORIGIN[0]) * s)))
        sy = max(0, int(round((y + _DRAW_ORIGIN[1]) * s)))
        sw = max(1, int(round(w * s)))
        sh = max(1, int(round(h * s)))
        if _SCISSOR_STACK:
            px, py, pw, ph = _SCISSOR_STACK[-1]
            x0 = max(px, sx)
            y0 = max(py, sy)
            x1 = min(px + pw, sx + sw)
            y1 = min(py + ph, sy + sh)
            sx, sy = x0, y0
            sw, sh = max(0, x1 - x0), max(0, y1 - y0)
        flush_ui_batch()
        _SCISSOR_STACK.append((sx, sy, sw, sh))
        try:
            gpu.state.scissor_test_set(True)
            gpu.state.scissor_set(sx, sy, max(1, sw), max(1, sh))
        except Exception:
            _SCISSOR_STACK.pop()
            yield
            return
        try:
            yield
        finally:
            flush_ui_batch()
            _SCISSOR_STACK.pop()
            try:
                if _SCISSOR_STACK:
                    px, py, pw, ph = _SCISSOR_STACK[-1]
                    gpu.state.scissor_test_set(True)
                    gpu.state.scissor_set(px, py, max(1, pw), max(1, ph))
                else:
                    gpu.state.scissor_test_set(False)
            except Exception:
                pass
    else:
        yield


# ---------------------------------------------------------------------------
# High-Performance Painter-Order GPU 2D Draw Batcher (SMOOTH_COLOR)
# ---------------------------------------------------------------------------

_UI_BATCH_DEPTH = 0
_TRI_POS: list[tuple[float, float]] = []
_TRI_COL: list[tuple[float, float, float, float]] = []
_LINE_POS: list[tuple[float, float]] = []
_LINE_COL: list[tuple[float, float, float, float]] = []
_TEXT_WIDTH_CACHE: dict[tuple[str, int, float], float] = {}


def _rgba4(color) -> tuple[float, float, float, float]:
    if len(color) >= 4:
        return (float(color[0]), float(color[1]), float(color[2]), float(color[3]))
    return (float(color[0]), float(color[1]), float(color[2]), 1.0)


def begin_ui_batch() -> None:
    """Begin batching 2D UI triangles & lines into minimal GPU draw calls."""
    global _UI_BATCH_DEPTH
    _UI_BATCH_DEPTH += 1


def flush_ui_batch() -> None:
    """Flush accumulated 2D triangles then lines in exact painter's order."""
    if not _TRI_POS and not _LINE_POS:
        return
    try:
        shader = compat.get_builtin_shader("SMOOTH_COLOR")
        if _TRI_POS:
            batch = batch_for_shader(shader, "TRIS", {"pos": _TRI_POS, "color": _TRI_COL})
            shader.bind()
            batch.draw(shader)
            _TRI_POS.clear()
            _TRI_COL.clear()
        if _LINE_POS:
            batch = batch_for_shader(shader, "LINES", {"pos": _LINE_POS, "color": _LINE_COL})
            shader.bind()
            batch.draw(shader)
            _LINE_POS.clear()
            _LINE_COL.clear()
    except Exception:
        _TRI_POS.clear()
        _TRI_COL.clear()
        _LINE_POS.clear()
        _LINE_COL.clear()


def end_ui_batch() -> None:
    """End a UI draw batch scope and flush remaining geometry."""
    global _UI_BATCH_DEPTH
    flush_ui_batch()
    _UI_BATCH_DEPTH = max(0, _UI_BATCH_DEPTH - 1)


def _emit_tris(verts, indices, color) -> None:
    if _UI_BATCH_DEPTH > 0:
        if _LINE_POS:
            flush_ui_batch()
        c = _rgba4(color)
        tp = _TRI_POS
        tc = _TRI_COL
        for i0, i1, i2 in indices:
            tp.append(verts[i0])
            tp.append(verts[i1])
            tp.append(verts[i2])
            tc.append(c)
            tc.append(c)
            tc.append(c)
        if len(tp) >= 12000:
            flush_ui_batch()
        return
    shader = compat.get_builtin_shader("UNIFORM_COLOR")
    batch = batch_for_shader(shader, "TRIS", {"pos": verts}, indices=indices)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def _emit_lines(seg_verts, color) -> None:
    if _UI_BATCH_DEPTH > 0:
        c = _rgba4(color)
        lp = _LINE_POS
        lc = _LINE_COL
        for v in seg_verts:
            lp.append(v)
            lc.append(c)
        if len(lp) >= 12000:
            flush_ui_batch()
        return
    shader = compat.get_builtin_shader("UNIFORM_COLOR")
    batch = batch_for_shader(shader, "LINES", {"pos": tuple(seg_verts)})
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def draw_rect(x: float, y: float, w: float, h: float, color) -> None:
    if w <= 0 or h <= 0:
        return
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    x0, y0, x1, y1 = (x + ox) * s, (y + oy) * s, (x + ox + w) * s, (y + oy + h) * s
    verts = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    _emit_tris(verts, ((0, 1, 2), (0, 2, 3)), color)


def draw_rect_outline(x: float, y: float, w: float, h: float, color) -> None:
    if w <= 0 or h <= 0:
        return
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    x0, y0, x1, y1 = (x + ox) * s, (y + oy) * s, (x + ox + w) * s, (y + oy + h) * s
    p0, p1, p2, p3 = (x0, y0), (x1, y0), (x1, y1), (x0, y1)
    _emit_lines((p0, p1, p1, p2, p2, p3, p3, p0), color)


def draw_line(x0: float, y0: float, x1: float, y1: float, color) -> None:
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    _emit_lines((((x0 + ox) * s, (y0 + oy) * s), ((x1 + ox) * s, (y1 + oy) * s)), color)


def draw_diamond(cx: float, cy: float, r: float, color) -> None:
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    x, y, rad = (cx + ox) * s, (cy + oy) * s, r * s
    verts = ((x, y + rad), (x + rad, y), (x, y - rad), (x - rad, y))
    _emit_tris(verts, ((0, 1, 2), (0, 2, 3)), color)


def draw_diamond_outline(cx: float, cy: float, r: float, color) -> None:
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    x, y, rad = (cx + ox) * s, (cy + oy) * s, r * s
    p0, p1, p2, p3 = (x, y + rad), (x + rad, y), (x, y - rad), (x - rad, y)
    _emit_lines((p0, p1, p1, p2, p2, p3, p3, p0), color)


def draw_poly(pts, color) -> None:
    """Fill a convex/star-shaped 2D polygon using triangle fan."""
    if len(pts) < 3:
        return
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    verts = tuple(((px + ox) * s, (py + oy) * s) for px, py in pts)
    indices = tuple((0, i, i + 1) for i in range(1, len(verts) - 1))
    _emit_tris(verts, indices, color)


def draw_polyline(pts, color, closed: bool = False) -> None:
    if len(pts) < 2:
        return
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    verts = [((px + ox) * s, (py + oy) * s) for px, py in pts]
    if closed:
        verts.append(verts[0])
    segs = []
    for i in range(len(verts) - 1):
        segs.append(verts[i])
        segs.append(verts[i + 1])
    _emit_lines(segs, color)


def draw_triangle(p0, p1, p2, color) -> None:
    draw_poly((p0, p1, p2), color)


def _rounded_rect_pts(x: float, y: float, w: float, h: float, r: float, segments: int = 3) -> list[tuple[float, float]]:
    rad = max(0.0, min(float(r), w * 0.5, h * 0.5))
    if rad < 0.75:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    pts = []
    corners = (
        (x + w - rad, y + rad, -math.pi * 0.5, 0.0),
        (x + w - rad, y + h - rad, 0.0, math.pi * 0.5),
        (x + rad, y + h - rad, math.pi * 0.5, math.pi),
        (x + rad, y + rad, math.pi, math.pi * 1.5),
    )
    for ccx, ccy, a0, a1 in corners:
        for i in range(segments + 1):
            a = a0 + (a1 - a0) * (i / float(segments))
            pts.append((ccx + math.cos(a) * rad, ccy + math.sin(a) * rad))
    return pts


def draw_rounded_rect(x: float, y: float, w: float, h: float, r: float, color, segments: int = 3) -> None:
    if w <= 0 or h <= 0:
        return
    if r < 0.75:
        draw_rect(x, y, w, h, color)
        return
    draw_poly(_rounded_rect_pts(x, y, w, h, r, segments=segments), color)


def draw_rounded_rect_outline(x: float, y: float, w: float, h: float, r: float, color, segments: int = 3) -> None:
    if w <= 0 or h <= 0:
        return
    if r < 0.75:
        draw_rect_outline(x, y, w, h, color)
        return
    draw_polyline(_rounded_rect_pts(x, y, w, h, r, segments=segments), color, closed=True)


def draw_circle(cx: float, cy: float, r: float, color, segments: int = 16) -> None:
    if r <= 0:
        return
    pts = [(cx + math.cos(2.0 * math.pi * i / segments) * r, cy + math.sin(2.0 * math.pi * i / segments) * r) for i in range(segments)]
    draw_poly(pts, color)


def draw_circle_outline(cx: float, cy: float, r: float, color, segments: int = 16) -> None:
    if r <= 0:
        return
    pts = [(cx + math.cos(2.0 * math.pi * i / segments) * r, cy + math.sin(2.0 * math.pi * i / segments) * r) for i in range(segments)]
    draw_polyline(pts, color, closed=True)


def draw_arc(cx: float, cy: float, r: float, a0: float, a1: float, color, segments: int = 12) -> None:
    if r <= 0 or segments < 2:
        return
    pts = [
        (cx + math.cos(a0 + (a1 - a0) * i / segments) * r, cy + math.sin(a0 + (a1 - a0) * i / segments) * r)
        for i in range(segments + 1)
    ]
    draw_polyline(pts, color, closed=False)


def draw_text(x: float, y: float, text: str, size: int = 12, color=AE_TEXT) -> None:
    if _UI_BATCH_DEPTH > 0 and (_TRI_POS or _LINE_POS):
        flush_ui_batch()
    s = get_ui_scale()
    ox, oy = _DRAW_ORIGIN[0], _DRAW_ORIGIN[1]
    font_id = 0
    # Boost base readability slightly (+2pt) and scale cleanly by HiDPI factor
    px_size = max(10, int(round((size + 2) * s)))
    blf.size(font_id, px_size)
    blf.color(font_id, *color)
    blf.position(font_id, (x + ox) * s, (y + oy) * s, 0)
    blf.draw(font_id, text)


def _measure_text_width(text: str, size: int = 12) -> float:
    s = get_ui_scale()
    key = (text, int(size), round(s, 3))
    cached = _TEXT_WIDTH_CACHE.get(key)
    if cached is not None:
        return cached
    font_id = 0
    px_size = max(10, int(round((size + 2) * s)))
    blf.size(font_id, px_size)
    try:
        w, _h = blf.dimensions(font_id, text)
        res = w / s
    except Exception:
        res = len(text) * (size + 2) * 0.56
    if len(_TEXT_WIDTH_CACHE) > 2048:
        _TEXT_WIDTH_CACHE.clear()
    _TEXT_WIDTH_CACHE[key] = res
    return res


# ---------------------------------------------------------------------------
# Pro After Effects / EffectCraft Vector Icon Library (HiDPI-Scaled GPU)
# ---------------------------------------------------------------------------

def draw_stopwatch_icon(cx: float, cy: float, active: bool) -> None:
    """Draw a crisp circular After Effects stopwatch glyph with crown & glow."""
    col = AE_BLUE_BRIGHT if active else AE_TEXT_DIM
    if active:
        draw_circle(cx, cy - 0.5, 5.4, (0.18, 0.55, 0.94, 0.24), segments=16)
    draw_circle_outline(cx, cy - 0.5, 5.2, col, segments=16)
    # Top crown + neck + angled pusher
    draw_line(cx, cy + 4.7, cx, cy + 6.4, col)
    draw_line(cx - 2.2, cy + 6.5, cx + 2.2, cy + 6.5, col)
    draw_line(cx + 3.6, cy + 3.4, cx + 5.0, cy + 4.8, col)
    # Clock hands
    draw_line(cx, cy - 0.5, cx, cy + 2.8, col)
    draw_line(cx, cy - 0.5, cx + 2.8, cy - 0.5, col)
    draw_circle(cx, cy - 0.5, 1.0, col, segments=8)


def draw_cube_icon(cx: float, cy: float, active: bool) -> None:
    """Draw a crisp isometric 3D cube icon."""
    col = AE_CYAN_3D if active else AE_TEXT_DIM
    r = 5.6
    dx = r * 0.866
    dy = r * 0.5
    top = (cx, cy + r)
    tr = (cx + dx, cy + dy)
    br = (cx + dx, cy - dy)
    bot = (cx, cy - r)
    bl = (cx - dx, cy - dy)
    tl = (cx - dx, cy + dy)
    mid = (cx, cy)
    if active:
        draw_poly((top, tr, mid, tl), (0.16, 0.85, 0.90, 0.30))
        draw_poly((mid, tr, br, bot), (0.12, 0.65, 0.72, 0.22))
    draw_polyline((top, tr, br, bot, bl, tl), col, closed=True)
    draw_line(tl[0], tl[1], mid[0], mid[1], col)
    draw_line(tr[0], tr[1], mid[0], mid[1], col)
    draw_line(mid[0], mid[1], bot[0], bot[1], col)


def draw_eye_icon(cx: float, cy: float, visible: bool) -> None:
    """Draw a sleek almond-shaped layer visibility eye icon."""
    col = AE_TEXT if visible else (0.34, 0.36, 0.42, 0.85)
    top_pts = [
        (cx - 6.0, cy),
        (cx - 3.4, cy + 3.0),
        (cx, cy + 4.0),
        (cx + 3.4, cy + 3.0),
        (cx + 6.0, cy),
    ]
    bot_pts = [
        (cx - 6.0, cy),
        (cx - 3.4, cy - 3.0),
        (cx, cy - 4.0),
        (cx + 3.4, cy - 3.0),
        (cx + 6.0, cy),
    ]
    draw_polyline(top_pts, col, closed=False)
    draw_polyline(bot_pts, col, closed=False)
    if visible:
        draw_circle(cx, cy, 2.5, AE_BLUE_BRIGHT, segments=12)
        draw_circle(cx, cy, 1.1, (0.06, 0.10, 0.16, 1.0), segments=8)
    else:
        draw_line(cx - 4.8, cy - 4.2, cx + 4.8, cy + 4.2, (0.45, 0.47, 0.53, 0.85))


def draw_solo_icon(cx: float, cy: float, active: bool) -> None:
    """Draw an AE Solo target ring & dot."""
    col = (0.98, 0.78, 0.24, 1.0) if active else (0.38, 0.40, 0.46, 0.90)
    draw_circle_outline(cx, cy, 4.4, col, segments=14)
    if active:
        draw_circle(cx, cy, 2.4, col, segments=10)


def draw_lock_icon(cx: float, cy: float, locked: bool) -> None:
    """Draw a rounded padlock icon with arched shackle."""
    col = (0.96, 0.40, 0.36, 1.0) if locked else (0.38, 0.40, 0.46, 0.88)
    # Padlock shackle arch
    if locked:
        draw_arc(cx, cy + 1.2, 3.0, 0.0, math.pi, col, segments=10)
        draw_line(cx - 3.0, cy + 1.2, cx - 3.0, cy - 0.5, col)
        draw_line(cx + 3.0, cy + 1.2, cx + 3.0, cy - 0.5, col)
    else:
        draw_arc(cx + 1.4, cy + 1.8, 2.8, 0.0, math.pi * 0.85, col, segments=8)
        draw_line(cx - 1.4, cy + 1.8, cx - 1.4, cy - 0.5, col)
    # Rounded body
    if locked:
        draw_rounded_rect(cx - 4.4, cy - 5.0, 8.8, 5.8, 1.5, col)
        draw_circle(cx, cy - 2.1, 1.0, (0.14, 0.08, 0.08, 1.0), segments=8)
    else:
        draw_rounded_rect_outline(cx - 4.4, cy - 5.0, 8.8, 5.8, 1.5, col)


def draw_chevron_icon(cx: float, cy: float, expanded: bool, col=AE_TEXT_DIM, size: float = 3.5) -> None:
    """Draw a crisp filled vector disclosure triangle (down when expanded, right when collapsed)."""
    if expanded:
        draw_triangle(
            (cx - size, cy + size * 0.55),
            (cx + size, cy + size * 0.55),
            (cx, cy - size * 0.75),
            col,
        )
    else:
        draw_triangle(
            (cx - size * 0.55, cy + size),
            (cx + size * 0.80, cy),
            (cx - size * 0.55, cy - size),
            col,
        )


def draw_caret_down(cx: float, cy: float, col=AE_TEXT_DIM, size: float = 3.0) -> None:
    draw_triangle(
        (cx - size, cy + size * 0.45),
        (cx + size, cy + size * 0.45),
        (cx, cy - size * 0.65),
        col,
    )


def draw_link_icon(cx: float, cy: float, linked: bool) -> None:
    """Draw an interlocking chain-link icon for uniform scale lock."""
    col = (1.0, 1.0, 1.0, 1.0) if linked else AE_TEXT_DIM
    if linked:
        draw_rounded_rect_outline(cx - 5.2, cy - 2.3, 6.2, 4.6, 2.0, col)
        draw_rounded_rect_outline(cx - 1.0, cy - 2.3, 6.2, 4.6, 2.0, col)
        draw_line(cx - 2.2, cy, cx + 2.2, cy, col)
    else:
        draw_rounded_rect_outline(cx - 5.8, cy - 2.2, 5.0, 4.4, 1.8, col)
        draw_rounded_rect_outline(cx + 0.8, cy - 2.2, 5.0, 4.4, 1.8, col)


def draw_checkmark_icon(cx: float, cy: float, col=(1.0, 1.0, 1.0, 1.0)) -> None:
    draw_polyline(((cx - 3.6, cy + 0.2), (cx - 1.0, cy - 2.6), (cx + 4.0, cy + 3.0)), col)


def draw_close_icon(cx: float, cy: float, col=AE_TEXT_DIM, r: float = 3.2) -> None:
    draw_line(cx - r, cy - r, cx + r, cy + r, col)
    draw_line(cx - r, cy + r, cx + r, cy - r, col)


def draw_search_icon(cx: float, cy: float, col=AE_TEXT_DIM) -> None:
    draw_circle_outline(cx - 1.2, cy + 1.2, 3.8, col, segments=14)
    draw_line(cx + 1.5, cy - 1.5, cx + 4.8, cy - 4.8, col)


def draw_checker_icon(cx: float, cy: float, active: bool) -> None:
    """Draw a 3x3 transparency checkerboard icon."""
    c1 = (0.95, 0.97, 1.0, 1.0) if active else (0.72, 0.74, 0.78, 0.90)
    c2 = (0.35, 0.55, 0.82, 0.85) if active else (0.28, 0.30, 0.34, 0.85)
    cell = 3.2
    x0, y0 = cx - cell * 1.5, cy - cell * 1.5
    for r in range(3):
        for c in range(3):
            draw_rect(x0 + c * cell, y0 + r * cell, cell, cell, c1 if (r + c) % 2 == 0 else c2)


def draw_dock_pane_icon(cx: float, cy: float, side: str, active: bool) -> None:
    """Draw a sleek sidebar/bottom-pane layout toggle icon ('LEFT', 'BOTTOM', 'RIGHT')."""
    col = (1.0, 1.0, 1.0, 1.0) if active else AE_TEXT_DIM
    fill = (0.55, 0.82, 1.0, 0.95) if active else (0.42, 0.44, 0.48, 0.8)
    draw_rounded_rect_outline(cx - 5.5, cy - 4.2, 11.0, 8.4, 1.2, col)
    if side == "LEFT":
        draw_rect(cx - 5.0, cy - 3.6, 3.6, 7.2, fill)
    elif side == "RIGHT":
        draw_rect(cx + 1.4, cy - 3.6, 3.6, 7.2, fill)
    else:
        draw_rect(cx - 5.0, cy - 3.6, 10.0, 3.0, fill)


def draw_trash_icon(cx: float, cy: float, col=AE_TEXT_DIM) -> None:
    """Draw a minimalist trash/bin icon."""
    draw_line(cx - 4.5, cy + 3.2, cx + 4.5, cy + 3.2, col)
    draw_line(cx - 1.8, cy + 4.8, cx + 1.8, cy + 4.8, col)
    draw_polyline(((cx - 3.4, cy + 3.0), (cx - 2.8, cy - 4.5), (cx + 2.8, cy - 4.5), (cx + 3.4, cy + 3.0)), col)
    draw_line(cx - 1.0, cy + 1.4, cx - 0.8, cy - 2.8, col)
    draw_line(cx + 1.0, cy + 1.4, cx + 0.8, cy - 2.8, col)


def draw_gear_icon(cx: float, cy: float, col=AE_TEXT_DIM) -> None:
    """Draw a crisp sliders/settings icon."""
    for dy, kx in ((3.2, -1.8), (0.0, 2.0), (-3.2, -0.5)):
        draw_line(cx - 5.0, cy + dy, cx + 5.0, cy + dy, col)
        draw_circle(cx + kx, cy + dy, 1.6, col, segments=8)


def draw_render_icon(cx: float, cy: float, col=(1.0, 1.0, 1.0, 1.0)) -> None:
    """Draw a compact film-clapper / render play icon."""
    draw_rounded_rect_outline(cx - 4.8, cy - 4.0, 9.6, 8.0, 1.4, col)
    draw_triangle((cx - 1.8, cy + 2.4), (cx - 1.8, cy - 2.4), (cx + 2.8, cy), col)


def draw_back_icon(cx: float, cy: float, col=AE_TEXT) -> None:
    draw_polyline(((cx + 0.5, cy + 3.4), (cx - 3.4, cy), (cx + 0.5, cy - 3.4)), col)
    draw_line(cx - 3.0, cy, cx + 4.0, cy, col)


def draw_hamburger_icon(x: float, y: float, col=AE_TEXT_DIM) -> None:
    """Draw the classic 3-bar AE/EffectCraft panel menu glyph."""
    for dy in (0.0, 3.0, 6.0):
        draw_line(x, y + dy, x + 8.0, y + dy, col)


def draw_folder_icon(x: float, y: float, col=(0.66, 0.70, 0.78, 1.0), opened: bool = False) -> None:
    """Draw a crisp filled AE folder icon (distinguishes open vs closed)."""
    tab_col = (col[0] * 0.88, col[1] * 0.88, col[2] * 0.88, col[3])
    body_col = (col[0], col[1], col[2], col[3] * (0.95 if opened else 0.72))
    draw_rounded_rect(x, y + 5.5, 5.2, 2.8, 0.9, tab_col)
    if opened:
        draw_poly(((x + 0.4, y), (x + 10.6, y), (x + 12.0, y + 5.8), (x + 1.8, y + 5.8)), body_col)
        draw_polyline(((x, y + 5.8), (x, y + 7.4), (x + 4.8, y + 7.4), (x + 5.6, y + 6.0), (x + 10.2, y + 6.0)), col)
    else:
        draw_rounded_rect(x, y, 10.8, 6.4, 1.2, body_col)
        draw_rounded_rect_outline(x, y, 10.8, 6.4, 1.2, col)


def draw_comp_icon(cx: float, cy: float, col=AE_BLUE_TEXT) -> None:
    """Draw an authentic miniature After Effects Composition frame icon."""
    draw_rounded_rect_outline(cx - 5.4, cy - 4.0, 10.8, 8.0, 1.0, col)
    # Mini geometric triad inside the frame (circle + triangle + square)
    draw_circle(cx - 2.2, cy + 0.8, 1.5, col, segments=8)
    draw_triangle((cx + 0.2, cy - 1.8), (cx + 3.4, cy - 1.8), (cx + 1.8, cy + 1.8), col)


def draw_layer_type_icon(ltype: str, cx: float, cy: float, col) -> None:
    """Draw an authentic vector After Effects layer-type icon (Text, Shape, Solid, Adj, Image, Video, Null, PreComp, Floor)."""
    if ltype == "TEXT":
        # Crisp serif 'T'
        draw_rect(cx - 4.2, cy + 3.0, 8.4, 1.7, col)
        draw_rect(cx - 0.9, cy - 4.2, 1.8, 7.6, col)
        draw_rect(cx - 2.4, cy - 4.4, 4.8, 1.2, col)
    elif ltype == "SHAPE":
        # 5-point vector star
        pts = []
        for i in range(10):
            a = math.pi * 0.5 + i * math.pi / 5.0
            rad = 4.9 if i % 2 == 0 else 2.2
            pts.append((cx + math.cos(a) * rad, cy + math.sin(a) * rad))
        draw_polyline(pts, col, closed=True)
        draw_circle(cx, cy, 1.5, col, segments=8)
    elif ltype == "SOLID":
        # Crisp filled color swatch square
        draw_rounded_rect(cx - 4.2, cy - 4.0, 8.4, 8.0, 1.4, (col[0], col[1], col[2], 0.82))
        draw_rounded_rect_outline(cx - 4.2, cy - 4.0, 8.4, 8.0, 1.4, (1.0, 1.0, 1.0, 0.55))
    elif ltype == "ADJUSTMENT":
        # Classic AE half-filled contrast circle!
        draw_circle_outline(cx, cy, 4.4, col, segments=14)
        half = [(cx, cy + 4.2)] + [
            (cx + math.cos(math.pi * 0.5 - i * math.pi / 8.0) * 4.2, cy + math.sin(math.pi * 0.5 - i * math.pi / 8.0) * 4.2)
            for i in range(9)
        ]
        draw_poly(half, col)
    elif ltype == "IMAGE":
        # Mountain landscape frame
        draw_rounded_rect_outline(cx - 4.8, cy - 3.8, 9.6, 7.6, 1.0, col)
        draw_triangle((cx - 3.6, cy - 2.8), (cx - 0.5, cy + 1.5), (cx + 1.6, cy - 2.8), col)
        draw_triangle((cx + 0.4, cy - 2.8), (cx + 2.4, cy + 0.2), (cx + 3.8, cy - 2.8), col)
        draw_circle(cx + 2.2, cy + 1.8, 1.0, col, segments=8)
    elif ltype == "VIDEO":
        # Filmstrip frame with sprockets
        draw_rounded_rect_outline(cx - 4.8, cy - 3.8, 9.6, 7.6, 1.0, col)
        draw_triangle((cx - 1.4, cy + 2.2), (cx - 1.4, cy - 2.2), (cx + 2.4, cy), col)
        for dy in (-2.2, 0.0, 2.2):
            draw_rect(cx - 4.2, cy + dy - 0.5, 1.2, 1.0, col)
            draw_rect(cx + 3.0, cy + dy - 0.5, 1.2, 1.0, col)
    elif ltype == "NULL":
        # Red-style corner brackets + center crosshair
        r = 4.2
        c = 2.2
        for sx in (-1, 1):
            for sy in (-1, 1):
                draw_line(cx + sx * r, cy + sy * r, cx + sx * (r - c), cy + sy * r, col)
                draw_line(cx + sx * r, cy + sy * r, cx + sx * r, cy + sy * (r - c), col)
        draw_circle(cx, cy, 1.1, col, segments=8)
    elif ltype == "PRECOMP":
        draw_comp_icon(cx, cy, col)
    elif ltype == "REFLECTIVE_FLOOR":
        # Perspective floor plane trapezoid
        draw_polyline(((cx - 5.2, cy - 3.2), (cx + 5.2, cy - 3.2), (cx + 3.2, cy + 2.6), (cx - 3.2, cy + 2.6)), col, closed=True)
        draw_line(cx - 4.2, cy - 0.4, cx + 4.2, cy - 0.4, col)
        draw_line(cx, cy - 3.2, cx, cy + 2.6, col)
    elif ltype == "GREASE_PENCIL":
        # Paint brush diagonal stroke + nib tip
        draw_line(cx - 4.2, cy - 3.8, cx + 3.8, cy + 4.2, col)
        draw_line(cx - 3.2, cy - 4.4, cx + 4.4, cy + 3.2, col)
        draw_circle(cx - 3.8, cy - 3.8, 1.8, col, segments=10)
    else:
        draw_rounded_rect_outline(cx - 4.0, cy - 4.0, 8.0, 8.0, 1.4, col)


def draw_transport_icon(cmd: str, cx: float, cy: float, col, is_playing: bool = False) -> None:
    """Draw crisp filled media-player transport icons for the Preview panel."""
    if cmd == "START":
        draw_rect(cx - 4.6, cy - 4.2, 1.8, 8.4, col)
        draw_triangle((cx + 4.2, cy + 4.2), (cx + 4.2, cy - 4.2), (cx - 2.0, cy), col)
    elif cmd == "PREV":
        draw_triangle((cx + 2.0, cy + 4.0), (cx + 2.0, cy - 4.0), (cx - 4.0, cy), col)
        draw_rect(cx + 2.8, cy - 3.8, 1.6, 7.6, col)
    elif cmd == "PLAY":
        if is_playing:
            draw_rounded_rect(cx - 4.4, cy - 4.8, 3.2, 9.6, 0.9, col)
            draw_rounded_rect(cx + 1.2, cy - 4.8, 3.2, 9.6, 0.9, col)
        else:
            draw_triangle((cx - 3.8, cy + 5.0), (cx - 3.8, cy - 5.0), (cx + 5.2, cy), col)
    elif cmd == "NEXT":
        draw_rect(cx - 4.4, cy - 3.8, 1.6, 7.6, col)
        draw_triangle((cx - 2.0, cy + 4.0), (cx - 2.0, cy - 4.0), (cx + 4.0, cy), col)
    elif cmd == "END":
        draw_triangle((cx - 4.2, cy + 4.2), (cx - 4.2, cy - 4.2), (cx + 2.0, cy), col)
        draw_rect(cx + 2.8, cy - 4.2, 1.8, 8.4, col)


def draw_align_icon(mode: str, cx: float, cy: float, col) -> None:
    """Draw authentic Adobe After Effects layer alignment icons (axis line + 2 proportional bars)."""
    dim = (col[0], col[1], col[2], col[3] * 0.55)
    if mode == "LEFT":
        draw_line(cx - 5.5, cy - 5.2, cx - 5.5, cy + 5.2, dim)
        draw_rect(cx - 4.0, cy + 1.0, 9.0, 2.8, col)
        draw_rect(cx - 4.0, cy - 3.6, 5.8, 2.8, col)
    elif mode == "HCENTER":
        draw_line(cx, cy - 5.4, cx, cy + 5.4, dim)
        draw_rect(cx - 5.2, cy + 1.0, 10.4, 2.8, col)
        draw_rect(cx - 3.2, cy - 3.6, 6.4, 2.8, col)
    elif mode == "RIGHT":
        draw_line(cx + 5.5, cy - 5.2, cx + 5.5, cy + 5.2, dim)
        draw_rect(cx - 5.0, cy + 1.0, 9.0, 2.8, col)
        draw_rect(cx - 1.8, cy - 3.6, 5.8, 2.8, col)
    elif mode == "TOP":
        draw_line(cx - 5.4, cy + 5.2, cx + 5.4, cy + 5.2, dim)
        draw_rect(cx - 3.8, cy - 4.4, 2.8, 8.2, col)
        draw_rect(cx + 1.0, cy - 1.6, 2.8, 5.4, col)
    elif mode == "VCENTER":
        draw_line(cx - 5.6, cy, cx + 5.6, cy, dim)
        draw_rect(cx - 3.8, cy - 4.6, 2.8, 9.2, col)
        draw_rect(cx + 1.0, cy - 2.8, 2.8, 5.6, col)
    elif mode == "BOTTOM":
        draw_line(cx - 5.4, cy - 5.2, cx + 5.4, cy - 5.2, dim)
        draw_rect(cx - 3.8, cy - 3.8, 2.8, 8.2, col)
        draw_rect(cx + 1.0, cy - 3.8, 2.8, 5.4, col)


def draw_keyframe_diamond(cx: float, cy: float, r: float, active: bool, eased: bool = False) -> None:
    """Draw a polished beveled After Effects keyframe diamond (or hourglass feel when eased)."""
    if active:
        draw_diamond(cx, cy, r + 1.0, (0.04, 0.08, 0.14, 0.85))
        draw_diamond(cx, cy, r, AE_BLUE_BRIGHT)
        draw_diamond_outline(cx, cy, r, (0.85, 0.96, 1.0, 0.95))
    elif eased:
        draw_diamond(cx, cy, r + 0.8, (0.05, 0.06, 0.08, 0.85))
        draw_diamond(cx, cy, r, (0.82, 0.88, 0.96, 0.95))
        draw_diamond_outline(cx, cy, r, (0.28, 0.62, 0.98, 0.95))
    else:
        draw_diamond_outline(cx, cy, r, (0.48, 0.52, 0.60, 0.90))


def _draw_tool_icon(tid: str, cx: float, cy: float, col) -> None:
    """Draw crisp, authentic After Effects filled/vector toolbar icons."""
    if tid == "SELECT":
        # Filled classic cursor pointer arrow + angled stem
        draw_poly((
            (cx - 4.2, cy + 6.4),
            (cx - 4.2, cy - 4.6),
            (cx - 1.0, cy - 1.8),
            (cx + 4.4, cy - 1.6),
        ), col)
        draw_line(cx - 0.8, cy - 1.8, cx + 1.8, cy - 6.2, col)
        draw_line(cx + 0.2, cy - 1.8, cx + 2.8, cy - 6.2, col)
    elif tid == "HAND":
        # Rounded palm + 4 fingers + thumb
        draw_rounded_rect_outline(cx - 4.0, cy - 5.6, 8.0, 6.2, 2.0, col)
        draw_line(cx - 3.6, cy + 0.4, cx - 3.6, cy + 4.8, col)
        draw_line(cx - 1.2, cy + 0.6, cx - 1.2, cy + 6.2, col)
        draw_line(cx + 1.2, cy + 0.6, cx + 1.2, cy + 5.8, col)
        draw_line(cx + 3.6, cy + 0.4, cx + 3.6, cy + 4.2, col)
        draw_line(cx - 4.0, cy - 2.6, cx - 6.2, cy - 0.4, col)
    elif tid == "ZOOM":
        # Circular magnifying glass + thick angled handle + plus glint
        draw_circle_outline(cx - 1.4, cy + 1.4, 4.6, col, segments=16)
        draw_line(cx + 1.8, cy - 1.8, cx + 5.8, cy - 5.8, col)
        draw_line(cx + 2.4, cy - 1.2, cx + 6.4, cy - 5.2, col)
        draw_line(cx - 3.2, cy + 1.4, cx + 0.4, cy + 1.4, col)
        draw_line(cx - 1.4, cy - 0.4, cx - 1.4, cy + 3.2, col)
    elif tid == "ROTATE":
        # 270-degree circular arrow + filled triangular arrowhead
        draw_arc(cx, cy, 5.2, math.radians(-40), math.radians(235), col, segments=16)
        ax = cx + math.cos(math.radians(235)) * 5.2
        ay = cy + math.sin(math.radians(235)) * 5.2
        draw_triangle((ax + 3.4, ay - 0.8), (ax - 0.6, ay - 3.2), (ax - 0.4, ay + 1.8), col)
        draw_circle(cx, cy, 1.3, col, segments=8)
    elif tid == "ANCHOR":
        # Pan Behind / Anchor Point target ring + segmented cardinal crosshair
        draw_circle_outline(cx, cy, 3.6, col, segments=14)
        draw_line(cx - 7.0, cy, cx - 3.6, cy, col)
        draw_line(cx + 3.6, cy, cx + 7.0, cy, col)
        draw_line(cx, cy - 7.0, cx, cy - 3.6, col)
        draw_line(cx, cy + 3.6, cx, cy + 7.0, col)
        draw_circle(cx, cy, 1.0, col, segments=8)
    elif tid == "SHAPE":
        # Rounded rectangle tool with subtle fill tint
        draw_rounded_rect(cx - 6.0, cy - 4.4, 12.0, 8.8, 2.0, (col[0], col[1], col[2], 0.22))
        draw_rounded_rect_outline(cx - 6.0, cy - 4.4, 12.0, 8.8, 2.0, col)
    elif tid == "MASK":
        # Classic Adobe Bezier Pen Nib + center ink slit & collar
        draw_poly(((cx, cy + 6.8), (cx - 4.8, cy - 1.2), (cx - 2.8, cy - 4.4), (cx + 2.8, cy - 4.4), (cx + 4.8, cy - 1.2)), (col[0], col[1], col[2], 0.22))
        draw_polyline(((cx, cy + 6.8), (cx - 4.8, cy - 1.2), (cx - 2.8, cy - 4.4), (cx + 2.8, cy - 4.4), (cx + 4.8, cy - 1.2)), col, closed=True)
        draw_line(cx, cy + 6.6, cx, cy + 0.6, col)
        draw_circle(cx, cy - 0.4, 1.5, col, segments=10)
        draw_rect(cx - 3.2, cy - 6.4, 6.4, 1.6, col)
    elif tid == "TEXT":
        # Sculpted serif Type 'T'
        draw_rect(cx - 5.4, cy + 4.4, 10.8, 1.8, col)
        draw_rect(cx - 5.4, cy + 2.8, 1.4, 2.0, col)
        draw_rect(cx + 4.0, cy + 2.8, 1.4, 2.0, col)
        draw_rect(cx - 1.0, cy - 5.8, 2.0, 10.6, col)
        draw_rect(cx - 3.0, cy - 6.0, 6.0, 1.4, col)
    elif tid == "BRUSH":
        # After Effects-style Paintbrush handle + teardrop bristles
        draw_poly(((cx - 1.0, cy - 1.2), (cx + 5.2, cy + 5.6), (cx + 6.4, cy + 4.2), (cx + 0.6, cy - 2.4)), col)
        draw_poly(((cx - 1.2, cy - 1.4), (cx - 4.8, cy - 2.4), (cx - 5.6, cy - 5.8), (cx - 2.2, cy - 5.2), (cx + 0.4, cy - 2.6)), (col[0], col[1], col[2], 0.85))
    elif tid == "ERASER":
        # Angled two-tone block eraser
        draw_poly(((cx - 5.2, cy - 2.2), (cx - 0.6, cy + 4.8), (cx + 5.2, cy + 1.8), (cx + 0.6, cy - 5.0)), (col[0], col[1], col[2], 0.25))
        draw_polyline(((cx - 5.2, cy - 2.2), (cx - 0.6, cy + 4.8), (cx + 5.2, cy + 1.8), (cx + 0.6, cy - 5.0)), col, closed=True)
        draw_line(cx - 2.8, cy + 1.4, cx + 2.8, cy - 1.6, col)
        draw_line(cx - 5.4, cy - 5.4, cx + 5.4, cy - 5.4, col)


def format_timecode(frame: int, fps: int = 30) -> str:
    fps = max(1, int(fps))
    f_zero = max(0, int(frame) - 1)
    ff = f_zero % fps
    total_sec = f_zero // fps
    ss = total_sec % 60
    mm = (total_sec // 60) % 60
    hh = total_sec // 3600
    return f"{hh:01d}:{mm:02d}:{ss:02d}:{ff:02d}"


def format_time_display(scene, frame: int | None = None) -> str:
    """Format current time in AE SMPTE Timecode or 5-digit Frame Counter (toggled via Ctrl+Click)."""
    if frame is None:
        from . import ram_cache
        cur = int(ram_cache.get_display_frame(scene))
    else:
        cur = int(frame)
    ml = getattr(scene, "motion_layers", None)
    if ml is not None and getattr(ml, "time_display_frames", False):
        return f"{cur:05d}"
    return format_timecode(cur, getattr(getattr(scene, "render", None), "fps", 30))


def format_ruler_tick(frame: int, fps: int = 30, show_frames: bool = False) -> str:
    """Format a timeline ruler tick label matching Timecode or Frames display mode."""
    if show_frames:
        return f"{int(frame)}"
    fps = max(1, int(fps))
    f_zero = max(0, int(frame) - 1)
    ff = f_zero % fps
    total_sec = f_zero // fps
    ss = total_sec % 60
    mm = total_sec // 60
    if ff == 0:
        return f"{mm:02d}:{ss:02d}"
    if total_sec == 0:
        return f"{ff:02d}f"
    return f"{ss:02d}:{ff:02d}"


def get_timeline_height(logical_h: float, ml) -> float:
    """Shared timeline dock height used by both StudioRects and TimelineLayout so panels never separate."""
    if not getattr(ml, "show_timeline_overlay", True):
        return 0.0
    h = max(320.0, float(logical_h))
    ratio = float(getattr(ml, "timeline_height_ratio", 0.36))
    return float(int(max(165.0, min(h * 0.62, h * ratio))))


# ---------------------------------------------------------------------------
# Studio Workspace Rectangles Calculator (Operates in Logical Pixels!)
# ---------------------------------------------------------------------------

class StudioRects:
    """Computes exact non-overlapping After Effects panel rects from the dynamic split-tree layout."""

    def __init__(self, logical_w: float, logical_h: float, scene: bpy.types.Scene):
        ml = scene.motion_layers
        self.w = max(480.0, float(logical_w))
        self.h = max(320.0, float(logical_h))
        self.layout = panel_layout.load_layout(scene)

        # Top After Effects Menu Bar + Tools Bar
        self.menubar = (0.0, self.h - MENUBAR_H, self.w, float(MENUBAR_H))
        self.toolbar = (0.0, self.h - TOP_CHROME_H, self.w, float(TOOLBAR_H))

        has_right = bool(ml.show_right_dock) and (self.layout.get("right") is not None)
        has_left = bool(ml.show_left_dock) and (self.layout.get("left") is not None)
        has_bottom = bool(ml.show_timeline_overlay) and (self.layout.get("bottom") is not None)

        # Right Dock spans FULL height from bottom to toolbar (exact EffectCraft / AE layout!)
        right_w = min(float(ml.right_dock_width), self.w * 0.34) if has_right else 0.0
        self.right_dock = (self.w - right_w, 0.0, right_w, max(80.0, self.h - TOP_CHROME_H))

        # Bottom Dock sits cleanly to the LEFT of the Right Dock
        tl_h = get_timeline_height(self.h, ml) if has_bottom else 0.0
        tl_w = max(240.0, self.w - right_w) if has_bottom else 0.0
        self.timeline = (0.0, 0.0, tl_w, tl_h)
        self.bottom_dock = self.timeline

        mid_y = tl_h
        mid_h = max(80.0, self.h - TOP_CHROME_H - tl_h)

        # Left Dock
        if has_left:
            left_node = self.layout.get("left")
            is_h_split = isinstance(left_node, dict) and left_node.get("type") == "split" and left_node.get("axis") == "H"
            if is_h_split and self.w >= 1120.0:
                left_w = min(max(370.0, float(ml.left_dock_width)), self.w * 0.42)
            else:
                left_w = min(float(ml.left_dock_width), self.w * 0.38)
            self.left_dock = (0.0, mid_y, left_w, mid_h)
        else:
            self.left_dock = (0.0, mid_y, 0.0, mid_h)

        # Center Viewer + top AE Composition Tab Header + bottom Viewer Status Bar
        vw = max(120.0, self.w - self.left_dock[2] - right_w)
        vx = self.left_dock[2]
        self.viewer_header = (vx, mid_y + mid_h - TAB_H, vw, float(TAB_H))
        self.viewer_bar = (vx, mid_y, vw, float(VIEWER_BAR_H))
        self.viewer = (vx, mid_y + VIEWER_BAR_H, vw, max(40.0, mid_h - VIEWER_BAR_H - TAB_H))

        # Recursively solve every panel frame & internal splitter across Left, Right, Bottom!
        self.frames: list[dict] = []
        self.splitters: list[dict] = []
        if has_left and self.left_dock[2] > 0:
            panel_layout.compute_region_geometry(self.layout.get("left"), self.left_dock, "left", self.frames, self.splitters)
        if has_right and self.right_dock[2] > 0:
            panel_layout.compute_region_geometry(self.layout.get("right"), self.right_dock, "right", self.frames, self.splitters)
        if has_bottom and self.bottom_dock[3] > 0:
            # Reserve top 4px of bottom dock for the outer horizontal resize splitter
            bot_inner = (self.bottom_dock[0], self.bottom_dock[1], self.bottom_dock[2], max(40.0, self.bottom_dock[3] - 4.0))
            panel_layout.compute_region_geometry(self.layout.get("bottom"), bot_inner, "bottom", self.frames, self.splitters)

        # Backwards-compatible convenience rects
        proj_fr = self.find_frame_for_panel("PROJECT")
        ec_fr = self.find_frame_for_panel("EFFECT_CONTROLS")
        self.project_dock = proj_fr["rect"] if proj_fr is not None else (0.0, mid_y, 0.0, 0.0)
        self.effects_dock = ec_fr["rect"] if ec_fr is not None else (0.0, mid_y, 0.0, 0.0)
        self.split_left = bool(proj_fr and ec_fr and proj_fr["id"] != ec_fr["id"] and proj_fr["region"] == "left" and ec_fr["region"] == "left")

    def find_frame_for_panel(self, panel_id: str, active_only: bool = False) -> dict | None:
        for fr in self.frames:
            if active_only:
                if fr["active"] == panel_id:
                    return fr
            elif panel_id in fr["tabs"]:
                return fr
        return None


def _in_rect(x: float, y: float, r: tuple[float, float, float, float]) -> bool:
    rx, ry, rw, rh = r
    return rw > 0 and rh > 0 and rx <= x <= rx + rw and ry <= y <= ry + rh


# ---------------------------------------------------------------------------
# Immediate-Mode Widget Collector (Guaranteed 1:1 Draw & Hit-Test Match!)
# ---------------------------------------------------------------------------

class StudioUIState:
    """Persistent runtime interaction state for the After Effects Studio interface."""

    def __init__(self):
        self.widgets: list[dict] = []
        self.hover_x: float = -1
        self.hover_y: float = -1
        self.left_scroll: float = 0.0
        self.mid_scroll: float = 0.0
        self.right_scroll: float = 0.0
        self.frame_scrolls: dict[str, float] = {}
        self.drag: dict = {}
        self.search_focused: bool = False
        self.num_edit: dict | None = None
        self.text_edit: dict | None = None
        self.floating_menu: dict | None = None
        self.collapsed_cats: set[str] = set()
        self.selected_project_folder: str = ""
        self._last_proj_click: dict = {"time": 0.0, "id": ""}
        self.status_message: str = ""
        self.status_time: float = 0.0

    def get_frame_scroll(self, frame_id: str) -> float:
        return float(self.frame_scrolls.get(frame_id, 0.0))

    def set_frame_scroll(self, frame_id: str, val: float) -> None:
        self.frame_scrolls[frame_id] = max(0.0, float(val))

    def reset_widgets(self):
        self.widgets.clear()

    def register_widget(self, rect, kind: str, **payload):
        self.widgets.append({"rect": rect, "kind": kind, **payload})

    def set_status(self, msg: str):
        self.status_message = msg
        self.status_time = time.monotonic()


AXIS_COLORS = {
    0: (0.90, 0.34, 0.34, 0.92),  # X - red
    1: (0.34, 0.82, 0.48, 0.92),  # Y - green
    2: (0.32, 0.62, 0.98, 0.95),  # Z - blue
}


def get_prop_axes(prop_name: str, is_3d: bool) -> list[int]:
    """Return ordered vector component indices exposed for a layer property."""
    if prop_name == "rotation":
        return [0, 1, 2] if is_3d else [2]
    if prop_name in ("position", "scale", "anchor_point"):
        return [0, 1, 2] if is_3d else [0, 1]
    return []


def is_num_edit_target(
    state: StudioUIState | None,
    target_kind: str,
    layer_index: int,
    effect_index: int,
    prop_name: str,
    vec_index: int,
) -> bool:
    if state is None or state.num_edit is None:
        return False
    ne = state.num_edit
    return (
        ne.get("target_kind") == target_kind
        and ne.get("layer_index") == layer_index
        and ne.get("effect_index", -1) == effect_index
        and ne.get("prop_name") == prop_name
        and ne.get("vec_index", -1) == vec_index
    )


def _draw_button(
    state: StudioUIState,
    x, y, w, h,
    label,
    active=False,
    accent=None,
    size=10,
    action_id="",
    icon_fn=None,
    caret: bool = False,
    radius: float = 3.0,
    **payload,
):
    hovered = _in_rect(state.hover_x, state.hover_y, (x, y, w, h)) and state.floating_menu is None
    if active:
        bg = accent or AE_BLUE
        if hovered:
            bg = (min(1.0, bg[0] + 0.06), min(1.0, bg[1] + 0.06), min(1.0, bg[2] + 0.06), bg[3])
        fg = (0.04, 0.06, 0.09, 1.0) if accent == AE_CYAN_3D else (1.0, 1.0, 1.0, 1.0)
        border = (min(1.0, bg[0] + 0.16), min(1.0, bg[1] + 0.16), min(1.0, bg[2] + 0.16), 0.95)
    elif hovered:
        bg = AE_BG_HOVER
        fg = (0.96, 0.97, 0.99, 1.0)
        border = (0.32, 0.34, 0.39, 0.95)
    else:
        bg = AE_BG_BTN
        fg = AE_TEXT
        border = AE_BORDER_SUB

    draw_rounded_rect(x, y, w, h, radius, bg)
    draw_rounded_rect_outline(x, y, w, h, radius, border)

    mid_y = y + h * 0.5
    if icon_fn is not None and not label:
        icon_fn(x + w * 0.5, mid_y, fg)
    elif icon_fn is not None and label:
        tw = _measure_text_width(label, size=size)
        caret_w = 10.0 if caret else 0.0
        tot = 14.0 + tw + caret_w
        sx = x + max(4.0, (w - tot) * 0.5)
        icon_fn(sx + 5.5, mid_y, fg)
        ty = y + (h - (size + 2)) * 0.5 + 1.5
        draw_text(sx + 14.0, ty, label, size=size, color=fg)
        if caret:
            draw_caret_down(x + w - 7.5, mid_y - 0.5, fg, size=2.6)
    elif label:
        tw = _measure_text_width(label, size=size)
        if caret:
            tx = x + max(4.0, (w - tw - 9.0) * 0.5)
            draw_caret_down(x + w - 7.5, mid_y - 0.5, AE_TEXT_DIM if not (active or hovered) else fg, size=2.6)
        else:
            tx = x + max(4.0, (w - tw) * 0.5)
        ty = y + (h - (size + 2)) * 0.5 + 1.5
        draw_text(tx, ty, label, size=size, color=fg)

    state.register_widget((x, y, w, h), "BUTTON", action_id=action_id, **payload)


def draw_scrub_field_visual(
    state: StudioUIState | None,
    x, y, w, h,
    value: float,
    fmt: str = "{:.2f}",
    target_kind: str = "LAYER",
    prop_name: str = "",
    vec_index: int = -1,
    effect_index: int = -1,
    layer_index: int = -1,
) -> None:
    """Render an authentic After Effects / EffectCraft flat blue scrubbable & click-to-type numeric field."""
    editing = is_num_edit_target(state, target_kind, layer_index, effect_index, prop_name, vec_index)
    hovered = (
        state is not None
        and _in_rect(state.hover_x, state.hover_y, (x, y, w, h))
        and state.floating_menu is None
    )

    pad_left = 4.0
    if editing:
        draw_rounded_rect(x, y, w, h, 2.5, (0.06, 0.11, 0.19, 1.0))
        draw_rounded_rect_outline(x, y, w, h, 2.5, AE_BLUE_BRIGHT)
    elif hovered:
        draw_rounded_rect(x, y, w, h, 2.5, (0.16, 0.18, 0.22, 1.0))
        draw_line(x + 2, y + 1, x + w - 2, y + 1, AE_BLUE)
        if vec_index in AXIS_COLORS:
            draw_rect(x + 1, y + 2, 2.0, max(2.0, h - 4), AXIS_COLORS[vec_index])
            pad_left = 5.5

    ty = y + (h - 12) * 0.5 + 1.5
    if editing and state is not None and state.num_edit is not None:
        ne = state.num_edit
        buf = ne["text"]
        if ne.get("select_all"):
            sel_w = min(w - pad_left - 3, max(12.0, _measure_text_width(buf, size=10) + 4))
            draw_rect(x + pad_left - 1, y + 2, sel_w, max(2.0, h - 4), AE_BLUE)
            draw_text(x + pad_left, ty, buf, size=10, color=(1.0, 1.0, 1.0, 1.0))
        else:
            cursor = "|" if int(time.monotonic() * 2) % 2 == 0 else ""
            draw_text(x + pad_left, ty, buf + cursor, size=10, color=(1.0, 1.0, 1.0, 1.0))
    else:
        text = fmt.format(value)
        draw_text(x + pad_left, ty, text, size=10, color=(0.52, 0.82, 1.0, 1.0) if hovered else AE_BLUE_TEXT)


def _draw_scrub_field(
    state: StudioUIState,
    x, y, w, h,
    value: float,
    fmt: str = "{:.2f}",
    step: float = 0.02,
    min_val: float | None = None,
    max_val: float | None = None,
    target_kind: str = "LAYER",
    prop_name: str = "",
    vec_index: int = -1,
    vec_axes: list[int] | None = None,
    effect_index: int = -1,
    layer_index: int = -1,
):
    """Draw a classic After Effects blue scrubbable & click-to-type numeric field."""
    draw_scrub_field_visual(
        state, x, y, w, h, value, fmt=fmt,
        target_kind=target_kind, prop_name=prop_name,
        vec_index=vec_index, effect_index=effect_index, layer_index=layer_index,
    )
    state.register_widget(
        (x, y, w, h),
        "SCRUB",
        step=step,
        min_val=min_val,
        max_val=max_val,
        target_kind=target_kind,
        prop_name=prop_name,
        vec_index=vec_index,
        vec_axes=list(vec_axes) if vec_axes else [],
        effect_index=effect_index,
        layer_index=layer_index,
        orig_val=float(value),
    )


# ---------------------------------------------------------------------------
# Main Draw Entry Point (Toolbar + Left Dock + Right Dock + Viewer Bar + Popups)
# ---------------------------------------------------------------------------

def draw_studio_chrome(
    context,
    region,
    state: StudioUIState,
    timeline_drag_state: dict | None = None,
) -> StudioRects:
    scene = context.scene
    s = get_ui_scale()
    rects = StudioRects(region.width / s, region.height / s, scene)
    state.reset_widgets()

    gpu.state.blend_set("ALPHA")

    # 1. Top After Effects Menu Bar & Tools Bar
    _draw_top_toolbar(context, scene, rects, state)

    # 2. All Dynamic AE Dockable Panel Frames (Left, Right, Bottom + Splitters)
    _draw_all_dock_frames(context, scene, rects, state, timeline_drag_state=timeline_drag_state)

    # 3. Center Viewer Frame Outline & Bottom Viewer Status Bar
    _draw_viewer_chrome(context, scene, rects, state)

    # 4. Transient status toast inside viewer top-left (pill with shadow)
    if state.status_message and (time.monotonic() - state.status_time) < 3.0:
        vx, vy, vw, vh = rects.viewer
        tw = min(vw - 20, _measure_text_width(state.status_message, size=9) + 28.0)
        tx_t, ty_t = vx + 10, vy + vh - 32
        draw_rounded_rect(tx_t + 2, ty_t - 2, tw, 23, 5.0, (0.0, 0.0, 0.0, 0.45))
        draw_rounded_rect(tx_t, ty_t, tw, 23, 5.0, (0.07, 0.13, 0.22, 0.94))
        draw_rounded_rect_outline(tx_t, ty_t, tw, 23, 5.0, (0.30, 0.65, 1.0, 0.92))
        draw_circle(tx_t + 10, ty_t + 11.5, 3.0, AE_BLUE_BRIGHT, segments=10)
        draw_text(tx_t + 18, ty_t + 6.5, state.status_message, size=9, color=(0.94, 0.97, 1.0, 1.0))

    gpu.state.blend_set("NONE")
    return rects


def draw_dock_drag_overlay(rects: StudioRects, state: StudioUIState) -> None:
    """Draw AE-style live drop zone highlight & floating ghost pill for panel tab or Project item drags."""
    drag = state.drag
    if not drag or not drag.get("moved"):
        return
    dmode = drag.get("mode")
    if dmode == "PROJECT_ITEM":
        gpu.state.blend_set("ALPHA")
        lbl = str(drag.get("label") or "Move Item")[:22]
        gw = max(84.0, _measure_text_width(lbl, size=9) + 22.0)
        gx = state.hover_x + 8.0
        gy = state.hover_y - 10.0
        draw_rect(gx + 3, gy - 3, gw, 20.0, (0.0, 0.0, 0.0, 0.45))
        draw_rect(gx, gy, gw, 20.0, (0.14, 0.24, 0.38, 0.95))
        draw_rect_outline(gx, gy, gw, 20.0, (0.48, 0.80, 1.0, 0.98))
        draw_text(gx + 8.0, gy + 5.0, lbl, size=9, color=(1.0, 1.0, 1.0, 1.0))
        gpu.state.blend_set("NONE")
        return
    if dmode != "DOCK_PANEL":
        return
    panel_id = drag.get("panel_id", "")
    if not panel_id:
        return
    gpu.state.blend_set("ALPHA")

    target = panel_layout.compute_drop_target(
        state.hover_x, state.hover_y, rects.frames, rects.viewer, panel_id, tab_h=float(TAB_H)
    )
    drag["drop_target"] = target
    if target is not None:
        hx, hy, hw, hh = target["highlight_rect"]
        draw_rect(hx, hy, hw, hh, (0.20, 0.54, 0.96, 0.30))
        draw_rect_outline(hx + 1, hy + 1, max(1.0, hw - 2), max(1.0, hh - 2), (0.45, 0.80, 1.0, 0.98))
        lbl = target.get("label", "Drop Panel")
        pw = min(max(96.0, _measure_text_width(lbl, size=9) + 18.0), max(80.0, hw - 8.0))
        px = hx + (hw - pw) * 0.5
        py = hy + (hh - 20.0) * 0.5
        draw_rect(px, py, pw, 20.0, (0.07, 0.16, 0.30, 0.96))
        draw_rect_outline(px, py, pw, 20.0, (0.45, 0.80, 1.0, 0.98))
        draw_text(px + 9.0, py + 5.0, lbl, size=9, color=(1.0, 1.0, 1.0, 1.0))

    # Floating ghost tab attached to cursor
    p_lbl = panel_layout.PANEL_SPECS.get(panel_id, {}).get("label", panel_id)
    gw = max(86.0, _measure_text_width(p_lbl, size=9) + 28.0)
    gx = state.hover_x - gw * 0.5
    gy = state.hover_y - TAB_H * 0.5
    draw_rect(gx + 3, gy - 3, gw, TAB_H, (0.0, 0.0, 0.0, 0.45))
    draw_rect(gx, gy, gw, TAB_H, (0.14, 0.24, 0.38, 0.95))
    draw_rect(gx, gy + TAB_H - 2, gw, 2, AE_BLUE)
    draw_rect_outline(gx, gy, gw, TAB_H, (0.50, 0.80, 1.0, 0.95))
    draw_hamburger_icon(gx + 7, gy + 9, (0.85, 0.92, 1.0, 1.0))
    draw_text(gx + 20, gy + 7, p_lbl, size=9, color=(1.0, 1.0, 1.0, 1.0))
    gpu.state.blend_set("NONE")


def draw_floating_menu(state: StudioUIState) -> None:
    """Draw any active floating dropdown menu ON TOP of timeline and studio docks."""
    menu = state.floating_menu
    if not menu:
        return
    gpu.state.blend_set("ALPHA")
    mx, my, mw = menu["x"], menu["y"], menu["w"]
    items = menu["items"]
    row_h = 23
    mh = len(items) * row_h + 8
    y_bot = max(8, my - mh)

    # Soft layered drop shadow + rounded elevated menu surface
    draw_rounded_rect(mx + 4, y_bot - 4, mw, mh, 5.0, (0.0, 0.0, 0.0, 0.42))
    draw_rounded_rect(mx + 2, y_bot - 2, mw, mh, 5.0, (0.0, 0.0, 0.0, 0.35))
    draw_rounded_rect(mx, y_bot, mw, mh, 5.0, (0.115, 0.120, 0.138, 0.99))
    draw_rounded_rect_outline(mx, y_bot, mw, mh, 5.0, (0.28, 0.34, 0.44, 0.95))

    for i, (label, is_cur, _cb) in enumerate(items):
        ry = y_bot + mh - 4 - (i + 1) * row_h
        r = (mx + 3, ry + 1, mw - 6, row_h - 2)
        hovered = _in_rect(state.hover_x, state.hover_y, r)
        if hovered:
            draw_rounded_rect(*r, 3.0, AE_BLUE)
            fg = (1.0, 1.0, 1.0, 1.0)
            sc_col = (0.85, 0.94, 1.0, 0.90)
        elif is_cur:
            draw_rounded_rect(*r, 3.0, (0.16, 0.22, 0.32, 1.0))
            fg = AE_BLUE_BRIGHT
            sc_col = AE_TEXT_DIM
        else:
            fg = AE_TEXT
            sc_col = AE_TEXT_DIM
        if is_cur:
            draw_checkmark_icon(mx + 12, ry + row_h * 0.5, fg)
        # Split trailing shortcut hint e.g. "New Solid (Ctrl+Y)" so shortcuts align right like real AE!
        main_lbl = label
        shortcut_lbl = ""
        if label.endswith(")") and " (" in label:
            idx_p = label.rfind(" (")
            cand_sc = label[idx_p + 2:-1]
            if any(k in cand_sc for k in ("Ctrl", "Shift", "Alt", "Del", "F9", "F12")) or len(cand_sc) <= 3:
                main_lbl = label[:idx_p]
                shortcut_lbl = cand_sc
        draw_text(mx + 21, ry + 6.5, main_lbl, size=9, color=fg)
        if shortcut_lbl:
            sw = _measure_text_width(shortcut_lbl, size=8)
            draw_text(mx + mw - sw - 10, ry + 7.0, shortcut_lbl, size=8, color=sc_col)

    menu["_computed_rect"] = (mx, y_bot, mw, mh, row_h)
    gpu.state.blend_set("NONE")


# ---------------------------------------------------------------------------
# 1. Vector Tools Bar + Quick Layer Strip + Workspace Switcher
#    (Main File/Edit/Render/Window/Help + Composition/Layer/Effect/Animation/Studio
#     menus and the single Blender | Motion Studio switcher live natively in Blender's Top Bar!)
# ---------------------------------------------------------------------------

def _is_realtime_compositor_enabled(context) -> bool:
    """Return True if Blender's Real-Time Viewport Compositor is active in the current 3D Viewport."""
    sp = getattr(context, "space_data", None)
    if sp is not None and getattr(sp, "type", "") == "VIEW_3D" and hasattr(sp, "shading"):
        return getattr(sp.shading, "use_compositor", "DISABLED") in ("ALWAYS", "CAMERA")
    wm = getattr(context, "window_manager", None)
    if wm is not None:
        for win in getattr(wm, "windows", ()):
            scr = getattr(win, "screen", None)
            if scr is None:
                continue
            for area in getattr(scr, "areas", ()):
                if getattr(area, "type", "") == "VIEW_3D":
                    spaces = getattr(area, "spaces", None)
                    act_sp = getattr(spaces, "active", None)
                    if act_sp is not None and getattr(act_sp, "type", "") == "VIEW_3D" and hasattr(act_sp, "shading"):
                        if getattr(act_sp.shading, "use_compositor", "DISABLED") in ("ALWAYS", "CAMERA"):
                            return True
                    try:
                        for s in spaces or ():
                            if getattr(s, "type", "") == "VIEW_3D" and hasattr(s, "shading"):
                                if getattr(s.shading, "use_compositor", "DISABLED") in ("ALWAYS", "CAMERA"):
                                    return True
                    except TypeError:
                        pass
    return False


def _draw_top_toolbar(context, scene, rects: StudioRects, state: StudioUIState):
    ml = scene.motion_layers

    # --- Authentic After Effects CC Tools Bar (flat dark chrome, grouped borderless icons, crisp workspace tabs) ---
    tx, ty, tw, th = rects.toolbar
    draw_rect(tx, ty, tw, th, AE_BG_DARK)
    draw_line(tx, ty, tx + tw, ty, AE_BORDER)

    cx = tx + 10.0
    bh = 26.0
    by = ty + (th - bh) * 0.5
    hovered_tip = None

    tool_groups = (
        (
            ("SELECT", "Selection Tool (V)"),
            ("HAND", "Hand Tool (H)"),
            ("ZOOM", "Zoom Tool (Z)"),
        ),
        (
            ("ROTATE", "Rotation Tool (W)"),
            ("ANCHOR", "Pan Behind / Anchor Tool (Y)"),
        ),
        (
            ("SHAPE", "Shape Tool (Q)"),
            ("MASK", "Pen / Mask Tool (G)"),
            ("TEXT", "Type Tool (T)"),
        ),
        (
            ("BRUSH", "Brush / Paint Tool (B)"),
            ("ERASER", "Eraser Tool (Ctrl+B)"),
        ),
    )

    for g_idx, group in enumerate(tool_groups):
        if g_idx > 0:
            draw_line(cx + 3.0, ty + 8.0, cx + 3.0, ty + th - 8.0, AE_BORDER_SUB)
            cx += 9.0
        for tid, tip in group:
            bw = 28.0
            is_act = (ml.active_tool == tid)
            r = (cx, by, bw, bh)
            hov = _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None
            if is_act:
                draw_rounded_rect(*r, 4.0, AE_BLUE)
                fg = (1.0, 1.0, 1.0, 1.0)
            elif hov:
                draw_rounded_rect(*r, 4.0, (0.20, 0.215, 0.25, 0.95))
                fg = (0.96, 0.97, 0.99, 1.0)
            else:
                fg = (0.76, 0.78, 0.82, 1.0)
            _draw_tool_icon(tid, cx + bw * 0.5, by + bh * 0.5, fg)
            state.register_widget(r, "BUTTON", action_id="SET_TOOL", tool=tid)
            if hov:
                hovered_tip = (cx + bw * 0.5, ty - 2.0, tip)
            cx += bw + 2.0

    # Hairline separator before Quick Layer Create strip
    draw_line(cx + 6.0, ty + 8.0, cx + 6.0, ty + th - 8.0, AE_BORDER_SUB)
    cx += 14.0

    # Compact '+ New ▾' dropdown pill
    new_r = (cx, by + 1.0, 58.0, bh - 2.0)
    new_hov = _in_rect(state.hover_x, state.hover_y, new_r) and state.floating_menu is None
    draw_rounded_rect(*new_r, 4.0, (0.20, 0.22, 0.26, 1.0) if new_hov else (0.145, 0.152, 0.172, 1.0))
    draw_rounded_rect_outline(*new_r, 4.0, (0.34, 0.36, 0.42, 0.95) if new_hov else AE_BORDER_SUB)
    draw_text(cx + 8.0, by + 7.5, "+ New", size=9, color=(1.0, 1.0, 1.0, 1.0) if new_hov else AE_TEXT)
    draw_caret_down(cx + 47.0, by + bh * 0.5, AE_TEXT_DIM, size=3.0)
    state.register_widget(new_r, "BUTTON", action_id="OPEN_TOP_MENU", menu_id="LAYER", mx=cx, my=by)
    cx += 64.0

    # Hairline separator before Context-Sensitive Tool Options Bar (AE-style)
    draw_line(cx + 2.0, ty + 8.0, cx + 2.0, ty + th - 8.0, AE_BORDER_SUB)
    cx += 10.0

    max_opt_x = tx + tw - 306.0
    act_layer = layer_manager.get_active_layer(scene)
    act_idx = int(ml.active_layer_index) if act_layer is not None else -1
    tool_id = str(getattr(ml, "active_tool", "SELECT"))

    def _opt_scrub(lbl_txt, val_v, fmt_s, step_v, mn_v, mx_v, tk_s, prop_s, fw_v=46.0, li_v=-1, ei_v=-1, vi_v=-1):
        nonlocal cx
        lw_v = _measure_text_width(lbl_txt, size=8) + 4.0
        need = lw_v + fw_v + 6.0
        if cx + need > max_opt_x:
            return False
        draw_text(cx, by + 7.5, lbl_txt, size=8, color=AE_TEXT_DIM)
        cx += lw_v
        _draw_scrub_field(
            state, cx, by + 3.0, fw_v, bh - 6.0,
            val_v, fmt_s, step=step_v, min_val=mn_v, max_val=mx_v,
            target_kind=tk_s, prop_name=prop_s, layer_index=li_v, effect_index=ei_v, vec_index=vi_v,
        )
        cx += fw_v + 6.0
        return True

    if tool_id == "BRUSH":
        # Brush Color swatch
        if cx + 24.0 <= max_opt_x:
            sw = (cx, by + 3.0, 22.0, bh - 6.0)
            bc = getattr(ml, "gp_brush_color", (1.0, 0.35, 0.20, 1.0))
            draw_rounded_rect(*sw, 3.0, (bc[0], bc[1], bc[2], 1.0))
            draw_rounded_rect_outline(*sw, 3.0, AE_TEXT_DIM)
            state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=act_idx, effect_index=-1, prop_name="gp_brush_color")
            cx += 28.0
        # Compact Brush Presets (Marker / Airbrush / Calligraphy / Chalk)
        for pid, plbl, pw_p in (("MARKER", "Mkr", 28.0), ("AIRBRUSH", "Air", 24.0), ("CALLIGRAPHY", "Cal", 24.0), ("CHALK", "Chk", 28.0)):
            if cx + pw_p + 2.0 > max_opt_x:
                break
            _draw_button(
                state, cx, by + 3.0, pw_p, bh - 6.0, plbl,
                active=False, accent=(0.30, 0.36, 0.46, 1.0), size=8,
                action_id="GP_BRUSH_PRESET", preset_id=pid,
            )
            cx += pw_p + 3.0
        cx += 4.0
        _opt_scrub("Size", getattr(ml, "gp_brush_size", 0.10), "{:.2f}", 0.005, 0.01, 2.0, "SCENE", "gp_brush_size", fw_v=42.0)
        _opt_scrub("Soft", getattr(ml, "gp_brush_softness", 0.0), "{:.0f}%", 1.0, 0.0, 100.0, "SCENE", "gp_brush_softness", fw_v=40.0)
        _opt_scrub("Opac", getattr(ml, "gp_brush_opacity", 100.0), "{:.0f}%", 1.0, 1.0, 100.0, "SCENE", "gp_brush_opacity", fw_v=40.0)
        _opt_scrub("Taper", getattr(ml, "gp_brush_taper", 0.0), "{:.0f}%", 1.0, 0.0, 100.0, "SCENE", "gp_brush_taper", fw_v=40.0)
        _opt_scrub("Smth", getattr(ml, "gp_brush_smoothing", 2), "{:.0f}", 0.08, 0.0, 6.0, "SCENE", "gp_brush_smoothing", fw_v=28.0)

    elif tool_id == "ERASER":
        _opt_scrub("Eraser Size", getattr(ml, "gp_eraser_size", 0.28), "{:.2f}", 0.01, 0.02, 3.0, "SCENE", "gp_eraser_size", fw_v=46.0)
        if act_layer is not None and act_layer.layer_type == "GREASE_PENCIL":
            if cx + 74.0 <= max_opt_x:
                _draw_button(state, cx, by + 3.0, 70.0, bh - 6.0, "Undo Stroke", size=8, action_id="GP_UNDO_STROKE", layer_index=act_idx)
                cx += 74.0
            if cx + 50.0 <= max_opt_x:
                _draw_button(state, cx, by + 3.0, 46.0, bh - 6.0, "Clear", size=8, action_id="GP_CLEAR_STROKES", layer_index=act_idx)
                cx += 50.0

    elif tool_id == "TEXT":
        if act_layer is not None and act_layer.layer_type == "TEXT":
            if cx + 26.0 <= max_opt_x:
                sw = (cx, by + 3.0, 22.0, bh - 6.0)
                tc = getattr(act_layer, "text_color", (1.0, 1.0, 1.0, 1.0))
                draw_rounded_rect(*sw, 3.0, (tc[0], tc[1], tc[2], 1.0))
                draw_rounded_rect_outline(*sw, 3.0, AE_TEXT_DIM)
                state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=act_idx, effect_index=-1, prop_name="text_color")
                cx += 28.0
            _opt_scrub("Size", getattr(act_layer, "text_size", 1.0), "{:.2f}", 0.02, 0.05, 20.0, "LAYER", "text_size", fw_v=44.0, li_v=act_idx)
            _opt_scrub("Track", getattr(act_layer, "text_tracking", 1.0), "{:.2f}", 0.01, 0.5, 5.0, "LAYER", "text_tracking", fw_v=42.0, li_v=act_idx)
            for slbl, sattr, sw_b in (("B", "text_bold", 22.0), ("I", "text_italic", 22.0), ("TT", "text_all_caps", 26.0)):
                if cx + sw_b + 3.0 > max_opt_x:
                    break
                is_on = bool(getattr(act_layer, sattr, False))
                _draw_button(state, cx, by + 3.0, sw_b, bh - 6.0, slbl, active=is_on, accent=AE_BLUE, size=8, action_id="TOGGLE_TEXT_STYLE", layer_index=act_idx, style_attr=sattr)
                cx += sw_b + 3.0
        elif cx + 180.0 <= max_opt_x:
            draw_text(cx, by + 7.5, "Type Tool: Click in Viewer to create Text", size=8, color=AE_TEXT_DIM)

    elif tool_id == "SHAPE":
        if act_layer is not None and act_layer.layer_type == "SHAPE":
            if cx + 48.0 <= max_opt_x:
                draw_text(cx, by + 7.5, "Fill", size=8, color=AE_TEXT_DIM)
                cx += 20.0
                sw1 = (cx, by + 3.0, 22.0, bh - 6.0)
                fc = getattr(act_layer, "fill_color", (0.24, 0.60, 0.96, 1.0))
                draw_rounded_rect(*sw1, 3.0, (fc[0], fc[1], fc[2], 1.0))
                draw_rounded_rect_outline(*sw1, 3.0, AE_TEXT_DIM)
                state.register_widget(sw1, "BUTTON", action_id="PICK_COLOR", layer_index=act_idx, effect_index=-1, prop_name="fill_color")
                cx += 28.0
            if cx + 60.0 <= max_opt_x:
                draw_text(cx, by + 7.5, "Stroke", size=8, color=AE_TEXT_DIM)
                cx += 34.0
                sw2 = (cx, by + 3.0, 22.0, bh - 6.0)
                sc = getattr(act_layer, "stroke_color", (1.0, 1.0, 1.0, 1.0))
                draw_rounded_rect(*sw2, 3.0, (sc[0], sc[1], sc[2], 1.0))
                draw_rounded_rect_outline(*sw2, 3.0, AE_TEXT_DIM)
                state.register_widget(sw2, "BUTTON", action_id="PICK_COLOR", layer_index=act_idx, effect_index=-1, prop_name="stroke_color")
                cx += 28.0
            _opt_scrub("W", getattr(act_layer, "stroke_width", 0.05), "{:.3f}", 0.004, 0.0, 2.0, "LAYER", "stroke_width", fw_v=44.0, li_v=act_idx)
            if getattr(act_layer, "shape_kind", "") == "ROUNDED_RECT":
                _opt_scrub("Rad", getattr(act_layer, "shape_corner_radius", 0.25), "{:.2f}", 0.01, 0.0, 1.0, "LAYER", "shape_corner_radius", fw_v=40.0, li_v=act_idx)
        elif cx + 190.0 <= max_opt_x:
            draw_text(cx, by + 7.5, "Shape Tool: Drag in Viewer to draw a Shape", size=8, color=AE_TEXT_DIM)

    elif tool_id == "MASK":
        if act_layer is not None and getattr(act_layer, "masks", None) and len(act_layer.masks) > 0:
            from . import masks_engine
            mi = max(0, min(len(act_layer.masks) - 1, int(getattr(act_layer, "active_mask_index", 0))))
            m = act_layer.masks[mi]
            mlbl = masks_engine.MASK_MODE_SHORT.get(m.mode, "Add")
            if cx + 44.0 <= max_opt_x:
                _draw_button(state, cx, by + 3.0, 40.0, bh - 6.0, mlbl, size=8, action_id="CYCLE_MASK_MODE", layer_index=act_idx, mask_index=mi)
                cx += 44.0
            _opt_scrub("Feather", getattr(m, "feather", 0.0), "{:.3f}", 0.003, 0.0, 0.5, "MASK", "feather", fw_v=44.0, li_v=act_idx, ei_v=mi)
            _opt_scrub("Opac", getattr(m, "opacity", 100.0), "{:.0f}%", 1.0, 0.0, 100.0, "MASK", "opacity", fw_v=40.0, li_v=act_idx, ei_v=mi)
            if cx + 34.0 <= max_opt_x:
                _draw_button(state, cx, by + 3.0, 30.0, bh - 6.0, "Inv", active=m.inverted, accent=AE_BLUE, size=8, action_id="TOGGLE_MASK_INVERT", layer_index=act_idx, mask_index=mi)
                cx += 34.0
        elif cx + 240.0 <= max_opt_x:
            draw_text(cx, by + 7.5, "Pen Tool: Click to draw Mask (Shift=Ellipse, Ctrl=Rect)", size=8, color=AE_TEXT_DIM)

    elif tool_id == "ZOOM":
        if cx + 40.0 <= max_opt_x:
            _draw_button(state, cx, by + 3.0, 36.0, bh - 6.0, "Fit", size=8, action_id="FIT_VIEWER")
            cx += 40.0
        if cx + 160.0 <= max_opt_x:
            draw_text(cx + 4.0, by + 7.5, "Drag Left/Right in Viewer to Scrub Zoom", size=8, color=AE_TEXT_DIM)

    else:
        # SELECT / PAN / ROTATE / ANCHOR / CAMERA: show active layer quick controls
        if act_layer is not None:
            lcol = LABEL_COLOR_RGBA.get(act_layer.label_color, AE_BLUE)
            lname = act_layer.name[:16] + (".." if len(act_layer.name) > 16 else "")
            nw = _measure_text_width(lname, size=8) + 18.0
            if cx + nw <= max_opt_x:
                draw_circle(cx + 5.0, by + bh * 0.5, 2.8, lcol, segments=10)
                draw_text(cx + 12.0, by + 7.5, lname, size=8, color=AE_TEXT)
                cx += nw + 4.0
            _opt_scrub("Opac", getattr(act_layer, "opacity", 100.0), "{:.0f}%", 1.0, 0.0, 100.0, "LAYER", "opacity", fw_v=40.0, li_v=act_idx)
            _opt_scrub("Rot", getattr(act_layer, "rotation_z", 0.0), "{:.1f}°", 0.5, -3600.0, 3600.0, "LAYER", "rotation_z", fw_v=44.0, li_v=act_idx)
        elif cx + 190.0 <= max_opt_x:
            draw_text(cx, by + 7.5, "Right-click Timeline or use + New to add layers", size=8, color=AE_TEXT_DIM)

    # --- Right side of Tools Bar: AE Workspace Tabs + Real-Time GPU Compositor Toggle ---
    rx = tx + tw - 10.0

    workspaces = (
        ("TEXT", "Text", 42.0),
        ("ANIMATION", "Animation", 66.0),
        ("EFFECTS", "Effects", 50.0),
        ("DEFAULT", "Default", 52.0),
    )
    for wsid, wslbl, wbw in workspaces:
        if rx - wbw < cx + 82.0:
            break
        is_ws = (ml.active_workspace == wsid)
        rx -= wbw
        r = (rx, ty + 1.0, wbw, th - 2.0)
        hov = _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None
        if hov and not is_ws:
            draw_rounded_rect(rx + 2.0, by + 1.0, wbw - 4.0, bh - 2.0, 3.0, (0.17, 0.185, 0.215, 0.9))
        if is_ws:
            draw_rect(rx + 6.0, ty + 1.0, wbw - 12.0, 2.2, AE_BLUE_BRIGHT)
        tw_w = _measure_text_width(wslbl, size=9)
        draw_text(
            rx + (wbw - tw_w) * 0.5,
            by + 7.5,
            wslbl,
            size=9,
            color=(1.0, 1.0, 1.0, 1.0) if is_ws else (AE_TEXT if hov else AE_TEXT_DIM),
        )
        state.register_widget(r, "BUTTON", action_id="SET_WORKSPACE", workspace=wsid)
        rx -= 2.0

    # Vertical hairline + sleek 'GPU FX' Real-Time Viewport Compositor toggle pill
    if rx - 76.0 > cx + 8.0:
        rx -= 8.0
        draw_line(rx, ty + 8.0, rx, ty + th - 8.0, AE_BORDER_SUB)
        rx -= 68.0
        comp_on = _is_realtime_compositor_enabled(context)
        cr = (rx, by + 2.0, 62.0, bh - 4.0)
        chov = _in_rect(state.hover_x, state.hover_y, cr) and state.floating_menu is None
        cbg = (0.12, 0.20, 0.16, 1.0) if comp_on else ((0.18, 0.19, 0.22, 1.0) if chov else (0.13, 0.138, 0.155, 1.0))
        cbd = (0.24, 0.72, 0.44, 0.85) if comp_on else (AE_BORDER_SUB)
        draw_rounded_rect(*cr, 4.0, cbg)
        draw_rounded_rect_outline(*cr, 4.0, cbd)
        draw_circle(rx + 9.0, by + bh * 0.5, 2.8, AE_GREEN_OK if comp_on else AE_TEXT_DIM, segments=10)
        draw_text(rx + 16.0, by + 7.5, "GPU FX", size=8, color=(0.86, 0.98, 0.90, 1.0) if comp_on else AE_TEXT_DIM)
        state.register_widget(cr, "BUTTON", action_id="TOGGLE_REALTIME_COMP")
        if chov:
            hovered_tip = (rx + 31.0, ty - 2.0, f"Blender Real-Time GPU Compositor: {'ON' if comp_on else 'OFF'} (click to toggle)")

    # Crisp AE-style floating hover tooltip below toolbar
    if hovered_tip is not None:
        hcx, htop, htxt = hovered_tip
        tip_w = _measure_text_width(htxt, size=8) + 14.0
        tip_h = 20.0
        tip_x = max(tx + 6.0, min(tx + tw - tip_w - 6.0, hcx - tip_w * 0.5))
        tip_y = htop - tip_h
        draw_rounded_rect(tip_x, tip_y, tip_w, tip_h, 3.0, (0.06, 0.065, 0.08, 0.96))
        draw_rounded_rect_outline(tip_x, tip_y, tip_w, tip_h, 3.0, AE_BORDER_SUB)
        draw_text(tip_x + 7.0, tip_y + 5.5, htxt, size=8, color=AE_TEXT)


# ---------------------------------------------------------------------------
# 2. Left Dock: Project | Effect Controls | Properties (Authentic AE Layout)
# ---------------------------------------------------------------------------

def _panel_tab_title(scene, panel_id: str, compact: bool = False) -> tuple[str, tuple | None]:
    """Return dynamic (display_title, optional_swatch_rgba) for an AE panel tab."""
    ml = scene.motion_layers
    layer = layer_manager.get_active_layer(scene)
    sw_col = LABEL_COLOR_RGBA.get(layer.label_color, AE_BLUE) if layer is not None else None
    if panel_id == "EFFECT_CONTROLS":
        if layer is not None and not compact:
            return f"Effect Controls {layer.name[:10]}", sw_col
        return "Effect Controls", sw_col
    if panel_id == "PROPERTIES":
        if layer is not None and not compact:
            return f"Properties: {layer.name[:8]}", sw_col
        return "Properties", sw_col
    if panel_id == "RENDER_QUEUE":
        rq = getattr(ml, "render_queue", ())
        cnt = len(rq) if rq is not None else 0
        lbl = f"Render Queue ({cnt})" if cnt > 0 else "Render Queue"
        return lbl, AE_GREEN_OK
    if panel_id == "CHAR" and compact:
        return "Char", None
    return panel_layout.PANEL_SPECS.get(panel_id, {}).get("label", panel_id), None


def _draw_all_dock_frames(
    context,
    scene,
    rects: StudioRects,
    state: StudioUIState,
    timeline_drag_state: dict | None = None,
) -> None:
    """Draw all dynamic AE panel frames across Left, Right, and Bottom regions plus draggable splitters."""
    # Bottom dock top outer divider strip
    bx, by, bw, bh = rects.bottom_dock
    if bw > 0 and bh > 0:
        draw_rect(bx, by + bh - 4.0, bw, 4.0, AE_BG_DARK)
        draw_line(bx, by + bh - 1.0, bx + bw, by + bh - 1.0, AE_BORDER)

    # Render every concrete panel frame in the solved split tree
    for fr in rects.frames:
        _draw_panel_frame(context, scene, fr, state, timeline_drag_state=timeline_drag_state)

    # Outer dock edge resizers (registered AFTER frames so edge grabs win cleanly!)
    lx, ly, lw, lh = rects.left_dock
    if lw > 0:
        r_left = (lx + lw - SPLITTER_W, ly, SPLITTER_W + 3, lh)
        if _in_rect(state.hover_x, state.hover_y, r_left) and not state.drag:
            draw_rect(lx + lw - 2, ly, 2, lh, AE_BLUE)
        state.register_widget(r_left, "RESIZE_LEFT")

    rx, ry, rw, rh = rects.right_dock
    if rw > 0:
        r_right = (rx - 3, ry, SPLITTER_W + 3, rh)
        if _in_rect(state.hover_x, state.hover_y, r_right) and not state.drag:
            draw_rect(rx, ry, 2, rh, AE_BLUE)
        state.register_widget(r_right, "RESIZE_RIGHT")

    if bw > 0 and bh > 0:
        r_bot = (bx, by + bh - 5.0, bw, 8.0)
        if _in_rect(state.hover_x, state.hover_y, r_bot) and not state.drag:
            draw_rect(bx, by + bh - 2.0, bw, 2.0, AE_BLUE)
        state.register_widget(r_bot, "RESIZE_BOTTOM")

    # Internal split-tree dividers (draggable H/V splitters between any split frames!)
    for sp in rects.splitters:
        sr = sp["rect"]
        hovered = _in_rect(state.hover_x, state.hover_y, sr) and state.floating_menu is None and not state.drag
        is_drag = state.drag.get("mode") == "RESIZE_SPLIT" and state.drag.get("split_id") == sp["id"]
        if hovered or is_drag:
            if sp["axis"] == "H":
                draw_rect(sr[0] + 2.0, sr[1], 2.0, sr[3], AE_BLUE)
            else:
                draw_rect(sr[0], sr[1] + 2.0, sr[2], 2.0, AE_BLUE)
        state.register_widget(
            sr,
            "RESIZE_SPLIT",
            split_id=sp["id"],
            axis=sp["axis"],
            parent_rect=sp["parent_rect"],
        )


def _draw_panel_frame(
    context,
    scene,
    fr: dict,
    state: StudioUIState,
    timeline_drag_state: dict | None = None,
) -> None:
    """Draw a single AE panel group frame with draggable tabs, hamburger menu, and active panel body."""
    x, y, w, h = fr["rect"]
    fid = fr["id"]
    tabs = fr["tabs"]
    active_pid = fr["active"]
    if w <= 4 or h <= TAB_H + 2 or not tabs:
        return

    draw_rect(x, y, w, h, AE_BG_PANEL)
    draw_rect_outline(x, y, w, h, AE_BORDER)

    # Top draggable Tab Bar
    tab_y = y + h - TAB_H
    draw_rect(x, tab_y, w, TAB_H, AE_BG_DARK)
    draw_line(x, tab_y, x + w, tab_y, AE_BORDER)

    n_tabs = len(tabs)
    compact = (n_tabs >= 3) or (w < 210.0)
    # Compute tab widths nicely (auto-fit if multiple tabs share the frame)
    desired_ws = []
    tab_meta = []
    for pid in tabs:
        lbl, sw = _panel_tab_title(scene, pid, compact=compact)
        extra = (36.0 if pid == active_pid else 18.0) + (11.0 if sw is not None else 0.0)
        dw = max(56.0, _measure_text_width(lbl, size=8 if compact else 9) + extra)
        desired_ws.append(dw)
        tab_meta.append((pid, lbl, sw))

    max_tabs_w = w - 4.0
    if active_pid == "TIMELINE" and w > 340.0:
        # Leave room on right of tab bar for clickable Comp switcher tabs!
        max_tabs_w = min(w * 0.55, sum(desired_ws) + 8.0)
    tot_w = sum(desired_ws)
    scale_w = min(1.0, max_tabs_w / max(1.0, tot_w))

    tx = x
    for (pid, lbl, sw), dw in zip(tab_meta, desired_ws):
        tw = max(40.0, dw * scale_w)
        if tx + tw > x + w:
            tw = max(24.0, (x + w) - tx)
        is_act = (pid == active_pid)
        tab_rect = (tx, tab_y, tw, float(TAB_H))
        hov = _in_rect(state.hover_x, state.hover_y, tab_rect) and state.floating_menu is None and not state.drag
        if is_act:
            draw_rect(*tab_rect, AE_BG_PANEL)
            draw_rect(tx, tab_y + TAB_H - 2, tw, 2, AE_BLUE)
        elif hov:
            draw_rect(*tab_rect, AE_BG_HOVER)
        draw_line(tx + tw, tab_y, tx + tw, tab_y + TAB_H, AE_BORDER)

        cx = tx + 6.0
        menu_rect = None
        if is_act and tw >= 52.0:
            menu_rect = (tx + 2.0, tab_y + 2.0, 17.0, float(TAB_H - 4))
            mhov = _in_rect(state.hover_x, state.hover_y, menu_rect) and state.floating_menu is None
            draw_hamburger_icon(tx + 6.0, tab_y + 9.0, AE_TEXT if mhov else AE_TEXT_DIM)
            cx = tx + 19.0
        if sw is not None and tw >= 64.0:
            draw_rect(cx, tab_y + 7.5, 7.0, 8.5, sw)
            cx += 10.0

        avail_px = max(12.0, (tx + tw) - cx - 4.0)
        max_ch = max(3, int(avail_px / (5.3 if compact else 5.8)))
        disp = lbl[:max_ch]
        draw_text(cx, tab_y + 7.0, disp, size=8 if compact else 9, color=AE_TEXT if is_act else AE_TEXT_DIM)

        state.register_widget(
            tab_rect,
            "PANEL_TAB",
            frame_id=fid,
            panel_id=pid,
            menu_rect=menu_rect,
        )
        tx += tw

    # When TIMELINE is active in a wide frame, show clickable Comp switcher pills on the right of its tab bar!
    if active_pid == "TIMELINE" and (x + w - tx) > 84.0:
        comps = comp_manager.list_compositions(scene)
        cx_tab = tx + 6.0
        for sc in comps:
            clbl = sc.name[:13]
            cw = max(62.0, min(124.0, _measure_text_width(clbl, size=8) + 22.0))
            if cx_tab + cw > x + w - 4.0:
                break
            is_c = (sc == scene)
            cr = (cx_tab, tab_y + 2.5, cw, float(TAB_H - 5))
            if is_c:
                draw_rounded_rect(*cr, 3.0, (0.16, 0.24, 0.34, 1.0))
                draw_rounded_rect_outline(*cr, 3.0, AE_BLUE_DIM)
            elif _in_rect(state.hover_x, state.hover_y, cr) and state.floating_menu is None:
                draw_rounded_rect(*cr, 3.0, AE_BG_HOVER)
            draw_comp_icon(cx_tab + 9.0, tab_y + TAB_H * 0.5, AE_BLUE_BRIGHT if is_c else AE_TEXT_DIM)
            draw_text(cx_tab + 18.0, tab_y + 7.5, clbl, size=8, color=AE_TEXT if is_c else AE_TEXT_DIM)
            state.register_widget(cr, "BUTTON", action_id="SWITCH_COMP", scene_name=sc.name)
            cx_tab += cw + 3.0

    # Body content clipped cleanly inside frame body
    body_h = max(1.0, h - TAB_H)
    with push_scissor(x, y, w, body_h):
        _draw_panel_body(context, scene, active_pid, fid, x, y, w, body_h, state, timeline_drag_state=timeline_drag_state)


def _draw_panel_body(
    context,
    scene,
    panel_id: str,
    frame_id: str,
    x: float,
    y: float,
    w: float,
    body_h: float,
    state: StudioUIState,
    timeline_drag_state: dict | None = None,
) -> None:
    tab_y = y + body_h
    scroll = state.get_frame_scroll(frame_id)
    cy = tab_y - 6.0 + scroll
    min_y = y + 6.0

    if panel_id == "PROJECT":
        _draw_left_projects_tab(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "EFFECT_CONTROLS":
        _draw_left_effects_tab(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "PROPERTIES":
        _draw_left_properties_tab(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "PREVIEW":
        _draw_preview_panel(context, scene, x, y, w, body_h, state)
    elif panel_id == "ALIGN":
        _draw_align_panel(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "CHAR":
        _draw_char_panel(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "INFO":
        _draw_info_panel(scene, x, y, w, cy, min_y, tab_y, state)
    elif panel_id == "EFFECTS_PRESETS":
        _draw_effects_presets_panel(scene, x, y, w, body_h, scroll, state)
    elif panel_id == "TIMELINE":
        from . import gpu_timeline
        gpu_timeline.draw_timeline_panel(context, scene, (x, y, w, body_h), timeline_drag_state or {}, state)
    elif panel_id == "RENDER_QUEUE":
        from . import gpu_timeline
        gpu_timeline.draw_render_queue_panel(context, scene, (x, y, w, body_h), state)


def _draw_left_effects_tab(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    ml = scene.motion_layers
    layer = layer_manager.get_active_layer(scene)
    pad = 8
    iw = w - pad * 2

    if layer is None:
        draw_text(x + pad, cy - 18, "No active layer selected.", size=10, color=AE_TEXT_DIM)
        draw_text(x + pad, cy - 36, "Add a layer above or select one", size=9, color=AE_TEXT_DIM)
        draw_text(x + pad, cy - 50, "in the Timeline to apply effects.", size=9, color=AE_TEXT_DIM)
        return

    idx = ml.active_layer_index

    # Clean EffectCraft sub-header strip: 'Comp 1 • Solid 1'
    cy -= 22
    if min_y <= cy <= clip_top - 6:
        draw_rect(x, cy, w, 22, (0.102, 0.102, 0.102, 1.0))
        draw_line(x, cy, x + w, cy, AE_BORDER)
        draw_text(x + pad, cy + 6, f"{scene.name[:10]}  •  {layer.name[:16]}", size=9, color=AE_TEXT_DIM)
        _draw_button(state, x + w - pad - 32, cy + 2, 32, 18, "3D", active=layer.is_3d, accent=AE_CYAN_3D, size=8, action_id="TOGGLE_LAYER_3D", layer_index=idx)

    # Compact Blend Mode / Track Matte / Parent strip
    cy -= 23
    if min_y <= cy <= clip_top - 6:
        half = (iw - 4) * 0.5
        bm_lbl = dict((k, l) for k, l, _ in BLEND_MODE_ITEMS).get(layer.blend_mode, "Normal")
        tm_lbl = dict((k, l) for k, l, _ in TRACK_MATTE_ITEMS).get(layer.track_matte_type, "None")
        _draw_button(state, x + pad, cy, half, 19, f"{bm_lbl[:10]} v", size=8, action_id="OPEN_BLEND_MENU", layer_index=idx, mx=x + pad, my=cy)
        _draw_button(state, x + pad + half + 4, cy, half, 19, f"{tm_lbl[:10]} v", size=8, action_id="OPEN_MATTE_MENU", layer_index=idx, mx=x + pad + half + 4, my=cy)

    cy -= 6
    if min_y <= cy <= clip_top - 6:
        draw_line(x, cy + 2, x + w, cy + 2, AE_BORDER)

    if len(layer.effects) == 0:
        cy -= 22
        if min_y <= cy <= clip_top - 6:
            draw_text(x + pad, cy, "No effects on this layer.", size=9, color=AE_TEXT_DIM)
        cy -= 16
        if min_y <= cy <= clip_top - 6:
            draw_text(x + pad, cy, "Click an effect in Effects & Presets ->", size=9, color=AE_BLUE_TEXT)
        return

    # EffectCraft-style flat effect stack: 'fx v  EffectName   Reset  ^ v x' + keyframeable stopwatch rows!
    for e_idx, eff in enumerate(layer.effects):
        cy -= 23
        if min_y <= cy <= clip_top - 6:
            draw_rect(x, cy, w, 22, AE_BG_HEADER)
            draw_line(x, cy, x + w, cy, AE_BORDER)
            _draw_button(state, x + 5, cy + 2, 20, 18, "fx", active=eff.enabled, accent=AE_BLUE, size=8, action_id="TOGGLE_EFFECT", layer_index=idx, effect_index=e_idx)
            tri = "v" if eff.expanded else ">"
            draw_text(x + 29, cy + 6, f"{tri}  {eff.name[:16]}", size=9, color=AE_TEXT if eff.enabled else AE_TEXT_DIM)
            state.register_widget((x + 27, cy + 2, max(40.0, w - 124), 18), "BUTTON", action_id="TOGGLE_EFFECT_EXPAND", layer_index=idx, effect_index=e_idx)
            _draw_button(state, x + w - 21, cy + 2, 16, 18, "x", size=8, action_id="REMOVE_EFFECT", layer_index=idx, effect_index=e_idx)
            _draw_button(state, x + w - 39, cy + 2, 16, 18, "v", size=8, action_id="MOVE_EFFECT", layer_index=idx, effect_index=e_idx, direction="DOWN")
            _draw_button(state, x + w - 57, cy + 2, 16, 18, "^", size=8, action_id="MOVE_EFFECT", layer_index=idx, effect_index=e_idx, direction="UP")
            # Flat EffectCraft 'Reset' text button
            rst_r = (x + w - 94, cy + 2, 34, 18)
            rst_hov = _in_rect(state.hover_x, state.hover_y, rst_r) and state.floating_menu is None
            if rst_hov:
                draw_rect(*rst_r, AE_BG_HOVER)
            draw_text(x + w - 91, cy + 6, "Reset", size=8, color=AE_TEXT if rst_hov else AE_TEXT_DIM)
            state.register_widget(rst_r, "BUTTON", action_id="RESET_EFFECT", layer_index=idx, effect_index=e_idx)

        if not eff.expanded:
            continue

        params = _get_effect_param_specs(eff.effect_type)
        val_col_x = x + max(116.0, w * 0.56)
        val_col_w = max(58.0, (x + w - pad) - val_col_x)
        for p_label, p_attr, p_kind, p_step, p_min, p_max in params:
            cy -= 21
            if not (min_y <= cy <= clip_top - 6):
                continue
            subpath = animation.effect_prop_subpath(e_idx, p_attr)
            is_anim = animation.has_property_keyframes(scene, idx, subpath)
            is_at = is_anim and animation.has_keyframe_at_frame(scene, idx, subpath, scene.frame_current)
            # Optional keyframe diamond when animated (click to insert/delete key at current frame)
            if is_anim:
                draw_diamond(x + 7, cy + 9, 3.4, AE_BLUE_TEXT if is_at else AE_TEXT_DIM)
                state.register_widget((x + 1, cy, 11, 20), "BUTTON", action_id="TOGGLE_KEYFRAME_AT_PLAYHEAD", layer_index=idx, prop_name=subpath)
            # Interactive EffectCraft stopwatch + muted label + flat blue scrub value!
            draw_stopwatch_icon(x + 18, cy + 9, is_anim)
            state.register_widget((x + 12, cy, 15, 20), "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name=subpath)
            draw_text(x + 29, cy + 5, p_label[:16], size=9, color=AE_TEXT if is_anim else AE_TEXT_DIM)
            if p_kind == "FLOAT":
                val = float(getattr(eff, p_attr))
                _draw_scrub_field(
                    state, val_col_x, cy + 1, val_col_w, 18,
                    val, "{:.2f}", step=p_step, min_val=p_min, max_val=p_max,
                    target_kind="EFFECT", prop_name=p_attr, effect_index=e_idx, layer_index=idx,
                )
            elif p_kind == "COLOR":
                col = tuple(getattr(eff, p_attr))
                sw_rect = (val_col_x + 4, cy + 3, min(42.0, val_col_w - 6), 14)
                draw_rect(*sw_rect, (col[0], col[1], col[2], 1.0))
                draw_rect_outline(*sw_rect, AE_BORDER_SUB)
                state.register_widget(sw_rect, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=e_idx, prop_name=p_attr)
            elif p_kind == "MODE_TOGGLE":
                cur_m = str(getattr(eff, p_attr, "LINEAR"))
                is_rad = (cur_m == "RADIAL")
                lbl_m = "Radial Ramp" if is_rad else "Linear Ramp"
                _draw_button(
                    state, val_col_x, cy + 1, val_col_w, 18, lbl_m,
                    active=is_rad, accent=AE_BLUE, size=8,
                    action_id="TOGGLE_EFFECT_MODE", layer_index=idx, effect_index=e_idx, prop_name=p_attr,
                )
        cy -= 4


TEXT_ANIM_PARAM_SPECS = [
    ("Start Frame", "start_frame", "INT", 1.0, -10000.0, 10000.0, "{:.0f}"),
    ("Duration", "duration_frames", "INT", 1.0, 1.0, 2000.0, "{:.0f}f"),
    ("Stagger", "stagger", "FLOAT", 0.01, 0.0, 0.98, "{:.2f}"),
    ("Strength", "amplitude", "FLOAT", 0.02, 0.0, 5.0, "{:.2f}"),
    ("Range Start", "range_start", "FLOAT", 0.5, 0.0, 100.0, "{:.0f}%"),
    ("Range End", "range_end", "FLOAT", 0.5, 0.0, 100.0, "{:.0f}%"),
    ("Range Offset", "range_offset", "FLOAT", 0.5, -100.0, 100.0, "{:.0f}%"),
    ("Wave Speed", "wave_frequency", "FLOAT", 0.01, 0.01, 5.0, "{:.2f}"),
    ("Tracking", "tracking", "FLOAT", 0.02, -1.0, 3.0, "{:.2f}"),
]


def _get_effect_param_specs(etype: str) -> list[tuple]:
    """Return list of (label, attr, kind, step, min, max) for an effect card."""
    if etype in ("GAUSSIAN_BLUR", "DIRECTIONAL_BLUR", "RADIAL_BLUR", "SHARPEN"):
        specs = [("Radius", "radius", "FLOAT", 0.005, 0.0, 1.0)]
        if etype == "DIRECTIONAL_BLUR":
            specs.append(("Angle", "angle", "FLOAT", 1.0, -360.0, 360.0))
        if etype == "SHARPEN":
            specs.append(("Amount", "amount", "FLOAT", 0.05, 0.0, 5.0))
        specs.append(("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0))
        return specs
    if etype in ("GLOW", "NEON_GLOW"):
        specs = [
            ("Intensity", "intensity", "FLOAT", 0.05, 0.0, 15.0),
            ("Threshold", "threshold", "FLOAT", 0.02, 0.05, 2.0),
            ("Glow Color", "color_a", "COLOR", 0, 0, 1),
        ]
        if etype == "NEON_GLOW":
            specs.append(("Core Color", "color_b", "COLOR", 0, 0, 1))
            specs.append(("Flicker Speed", "speed", "FLOAT", 0.1, 0.0, 20.0))
            specs.append(("Flicker Amt", "amount", "FLOAT", 0.02, 0.0, 2.0))
        else:
            specs.append(("Tint Boost", "amount", "FLOAT", 0.02, 0.0, 1.0))
        specs.append(("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0))
        return specs
    if etype == "GRADIENT_RAMP":
        return [
            ("Ramp Shape", "mode", "MODE_TOGGLE", 0, 0, 1),
            ("Start X", "offset_x", "FLOAT", 0.01, -2.0, 2.0),
            ("Start Y", "offset_y", "FLOAT", 0.01, -2.0, 2.0),
            ("Start Color", "color_a", "COLOR", 0, 0, 1),
            ("End X", "end_x", "FLOAT", 0.01, -2.0, 2.0),
            ("End Y", "end_y", "FLOAT", 0.01, -2.0, 2.0),
            ("End Color", "color_b", "COLOR", 0, 0, 1),
            ("Blend", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "FOUR_COLOR_GRADIENT":
        return [
            ("Color 1", "color_a", "COLOR", 0, 0, 1),
            ("Color 2", "color_b", "COLOR", 0, 0, 1),
            ("Color 3", "color_c", "COLOR", 0, 0, 1),
            ("Color 4", "color_d", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "NOISE_PLASMA":
        return [
            ("Scale", "scale", "FLOAT", 0.1, 0.2, 50.0),
            ("Evolution", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("Swirl", "amount", "FLOAT", 0.05, 0.0, 5.0),
            ("Color A", "color_a", "COLOR", 0, 0, 1),
            ("Color B", "color_b", "COLOR", 0, 0, 1),
            ("Color C", "color_c", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "RGB_SPLIT":
        return [
            ("Split X", "offset_x", "FLOAT", 0.002, -0.5, 0.5),
            ("Split Y", "offset_y", "FLOAT", 0.002, -0.5, 0.5),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "DROP_SHADOW":
        return [
            ("Shadow Color", "color_a", "COLOR", 0, 0, 1),
            ("Offset X", "offset_x", "FLOAT", 0.002, -0.5, 0.5),
            ("Offset Y", "offset_y", "FLOAT", 0.002, -0.5, 0.5),
            ("Opacity", "intensity", "FLOAT", 0.04, 0.0, 2.0),
            ("Softness", "softness", "FLOAT", 0.03, 0.0, 2.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "STROKE_OUTLINE":
        return [
            ("Color", "color_a", "COLOR", 0, 0, 1),
            ("Width", "radius", "FLOAT", 0.001, 0.0, 0.15),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "FILL_COLOR":
        return [
            ("Color", "color_a", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("GLITCH_DISPLACE", "TURBULENT_DISPLACE", "WAVE_WARP"):
        return [
            ("Amount", "amount", "FLOAT", 0.04, 0.0, 5.0),
            ("Scale", "scale", "FLOAT", 0.2, 0.2, 80.0),
            ("Speed", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("FILM_GRAIN", "SCANLINES"):
        return [
            ("Strength", "amount", "FLOAT", 0.03, 0.0, 2.0),
            ("Size / Spacing", "scale", "FLOAT", 0.15, 0.5, 40.0),
            ("Speed", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "SCANIMATE":
        return [
            ("H-Beam Wave", "amount", "FLOAT", 0.03, 0.0, 3.0),
            ("V-Beam Fold", "intensity", "FLOAT", 0.03, 0.0, 3.0),
            ("H-Frequency", "scale", "FLOAT", 0.1, 0.2, 20.0),
            ("V-Frequency", "scale_y", "FLOAT", 0.1, 0.2, 20.0),
            ("Beam Twist", "angle", "FLOAT", 1.0, -60.0, 60.0),
            ("Osc Speed", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("CRT Scanlines", "softness", "FLOAT", 0.02, 0.0, 1.0),
            ("Phosphor Bloom", "radius", "FLOAT", 0.02, 0.0, 2.0),
            ("Colorizer", "threshold", "FLOAT", 0.02, 0.0, 1.0),
            ("Phosphor Tint", "color_a", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "VIGNETTE":
        return [
            ("Darkness", "intensity", "FLOAT", 0.04, 0.0, 2.0),
            ("Feather", "softness", "FLOAT", 0.03, 0.0, 1.0),
            ("Size", "amount", "FLOAT", 0.03, 0.0, 1.5),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_GLARE":
        return [
            ("Strength", "intensity", "FLOAT", 0.05, 0.0, 5.0),
            ("Threshold", "threshold", "FLOAT", 0.03, 0.01, 4.0),
            ("Streaks", "scale", "FLOAT", 1.0, 1.0, 16.0),
            ("Angle", "angle", "FLOAT", 2.0, -180.0, 180.0),
            ("Fade", "softness", "FLOAT", 0.02, 0.5, 0.99),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_LENS_DISTORT":
        return [
            ("Distortion", "amount", "FLOAT", 0.02, -1.0, 1.0),
            ("Dispersion", "intensity", "FLOAT", 0.01, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_SUN_BEAMS":
        return [
            ("Ray Length", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Source X", "offset_x", "FLOAT", 0.02, 0.0, 1.0),
            ("Source Y", "offset_y", "FLOAT", 0.02, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_KUWAHARA":
        return [
            ("Brush Size", "scale", "FLOAT", 0.5, 1.0, 32.0),
            ("Uniformity", "amount", "FLOAT", 0.04, 0.0, 2.5),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_BOKEH_BLUR":
        return [
            ("Blur Size", "radius", "FLOAT", 0.002, 0.0, 0.12),
            ("Aperture Blades", "scale", "FLOAT", 1.0, 3.0, 24.0),
            ("Blade Angle", "angle", "FLOAT", 3.0, -180.0, 180.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_COLOR_BALANCE":
        return [
            ("Shadows (Lift)", "color_a", "COLOR", 0, 0, 2),
            ("Midtones (Gamma)", "color_b", "COLOR", 0, 0, 2),
            ("Highlights (Gain)", "color_c", "COLOR", 0, 0, 2),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_FOG_GLOW":
        return [
            ("Strength", "intensity", "FLOAT", 0.05, 0.0, 5.0),
            ("Threshold", "threshold", "FLOAT", 0.03, 0.01, 4.0),
            ("Size", "softness", "FLOAT", 0.03, 0.1, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_GHOSTS":
        return [
            ("Strength", "intensity", "FLOAT", 0.05, 0.0, 5.0),
            ("Threshold", "threshold", "FLOAT", 0.03, 0.01, 4.0),
            ("Iterations", "scale", "FLOAT", 1.0, 2.0, 5.0),
            ("Color Mod", "amount", "FLOAT", 0.03, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_BILATERAL_BLUR":
        return [
            ("Iterations", "scale", "FLOAT", 1.0, 1.0, 32.0),
            ("Color Sigma", "softness", "FLOAT", 0.03, 0.01, 3.0),
            ("Space Sigma", "amount", "FLOAT", 0.1, 0.1, 10.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_DEFOCUS":
        return [
            ("Blur Radius", "radius", "FLOAT", 0.002, 0.0, 0.12),
            ("Threshold", "threshold", "FLOAT", 0.05, 0.0, 5.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_DILATE_ERODE":
        return [
            ("Distance", "amount", "FLOAT", 1.0, -50.0, 50.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_DESPECKLE":
        return [
            ("Threshold", "threshold", "FLOAT", 0.03, 0.0, 1.0),
            ("Neighbor", "amount", "FLOAT", 0.03, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_ANTI_ALIAS":
        return [
            ("Threshold", "threshold", "FLOAT", 0.02, 0.0, 1.0),
            ("Contrast Limit", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("COMP_EDGE_DETECT", "COMP_EMBOSS"):
        return [
            ("Amount", "amount", "FLOAT", 0.04, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("COMP_DENOISE", "COMP_BW_MONOCHROME", "COMP_FLIP"):
        return [
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_TONEMAP":
        return [
            ("Key", "intensity", "FLOAT", 0.02, 0.01, 1.0),
            ("Gamma", "amount", "FLOAT", 0.04, 0.1, 3.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_COLOR_CORRECTION":
        return [
            ("Saturation", "intensity", "FLOAT", 0.04, 0.0, 3.0),
            ("Contrast", "amount", "FLOAT", 0.04, 0.0, 3.0),
            ("Gamma", "softness", "FLOAT", 0.04, 0.1, 3.0),
            ("Gain", "offset_x", "FLOAT", 0.04, 0.0, 3.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_CHROMA_KEY":
        return [
            ("Key Color", "color_a", "COLOR", 0, 0, 1),
            ("Tolerance", "threshold", "FLOAT", 0.02, 0.01, 1.0),
            ("Softness", "softness", "FLOAT", 0.02, 0.01, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_LUMA_KEY":
        return [
            ("Low", "threshold", "FLOAT", 0.02, 0.0, 1.0),
            ("High", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_COLOR_SPILL":
        return [
            ("Strength", "amount", "FLOAT", 0.03, 0.0, 1.0),
            ("Ratio", "threshold", "FLOAT", 0.03, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "COMP_TRANSFORM":
        return [
            ("Offset X", "offset_x", "FLOAT", 0.01, -2.0, 2.0),
            ("Offset Y", "offset_y", "FLOAT", 0.01, -2.0, 2.0),
            ("Angle", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Scale", "scale", "FLOAT", 0.04, 0.05, 5.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "BRIGHT_CONTRAST":
        return [
            ("Brightness", "offset_x", "FLOAT", 0.02, -1.0, 1.0),
            ("Contrast", "amount", "FLOAT", 0.03, -2.0, 2.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "HUE_SATURATION":
        return [
            ("Hue Shift", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Saturation", "intensity", "FLOAT", 0.04, 0.0, 3.0),
            ("Lightness", "offset_x", "FLOAT", 0.02, -1.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "EXPOSURE":
        return [
            ("Exposure", "amount", "FLOAT", 0.05, -5.0, 5.0),
            ("Gamma", "intensity", "FLOAT", 0.03, 0.1, 4.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "LINEAR_WIPE":
        return [
            ("Completion", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Wipe Angle", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Feather", "softness", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "RADIAL_WIPE":
        return [
            ("Completion", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Start Angle", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Feather", "softness", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "VENETIAN_BLINDS":
        return [
            ("Completion", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Direction", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Strips", "scale", "FLOAT", 0.25, 1.0, 60.0),
            ("Feather", "softness", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "IRIS_WIPE":
        return [
            ("Completion", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Feather", "softness", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "CHECKERBOARD":
        return [
            ("Tile Scale", "scale", "FLOAT", 0.25, 1.0, 80.0),
            ("Color A", "color_a", "COLOR", 0, 0, 1),
            ("Color B", "color_b", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "CIRCLE_GEN":
        return [
            ("Radius", "radius", "FLOAT", 0.01, 0.01, 1.0),
            ("Feather", "softness", "FLOAT", 0.01, 0.0, 1.0),
            ("Center X", "offset_x", "FLOAT", 0.01, 0.0, 1.0),
            ("Center Y", "offset_y", "FLOAT", 0.01, 0.0, 1.0),
            ("Color", "color_a", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "FRACTAL_NOISE":
        return [
            ("Contrast", "amount", "FLOAT", 0.04, 0.05, 5.0),
            ("Brightness", "offset_x", "FLOAT", 0.02, -1.0, 1.0),
            ("Scale", "scale", "FLOAT", 0.15, 0.2, 50.0),
            ("Evolution", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "CC_LIGHT_SWEEP":
        return [
            ("Sweep Pos", "offset_x", "FLOAT", 0.02, -0.5, 1.5),
            ("Direction", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Width", "radius", "FLOAT", 0.01, 0.01, 1.0),
            ("Intensity", "intensity", "FLOAT", 0.05, 0.0, 10.0),
            ("Sweep Color", "color_a", "COLOR", 0, 0, 1),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "ROUGHEN_EDGES":
        return [
            ("Border", "amount", "FLOAT", 0.02, 0.0, 0.95),
            ("Scale", "scale", "FLOAT", 0.2, 0.5, 50.0),
            ("Evolution", "speed", "FLOAT", 0.1, 0.0, 20.0),
            ("Softness", "softness", "FLOAT", 0.02, 0.01, 1.0),
        ]
    if etype == "FIND_EDGES":
        return [
            ("Edge Gain", "intensity", "FLOAT", 0.05, 0.2, 8.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "VIBRANCE":
        return [
            ("Vibrance", "amount", "FLOAT", 0.03, -1.0, 2.0),
            ("Strength", "intensity", "FLOAT", 0.04, 0.0, 3.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "PHOTO_FILTER":
        return [
            ("Filter Color", "color_a", "COLOR", 0, 0, 1),
            ("Density", "amount", "FLOAT", 0.02, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "MIRROR":
        return [
            ("Angle", "angle", "FLOAT", 2.0, -360.0, 360.0),
            ("Center X", "offset_x", "FLOAT", 0.01, 0.0, 1.0),
            ("Center Y", "offset_y", "FLOAT", 0.01, 0.0, 1.0),
        ]
    if etype == "TWIRL":
        return [
            ("Twirl Angle", "amount", "FLOAT", 0.05, -5.0, 5.0),
            ("Radius", "radius", "FLOAT", 0.01, 0.05, 1.5),
            ("Center X", "offset_x", "FLOAT", 0.01, 0.0, 1.0),
            ("Center Y", "offset_y", "FLOAT", 0.01, 0.0, 1.0),
        ]
    if etype == "EXTRACT_LUMA":
        return [
            ("Black Point", "threshold", "FLOAT", 0.02, 0.0, 1.0),
            ("Softness", "softness", "FLOAT", 0.02, 0.01, 1.0),
        ]
    if etype == "SIMPLE_CHOKER":
        return [
            ("Choke Matte", "amount", "FLOAT", 0.02, -0.85, 0.85),
            ("Softness", "softness", "FLOAT", 0.02, 0.01, 1.0),
        ]
    if etype == "LEVELS":
        return [
            ("Black Point", "offset_x", "FLOAT", 0.01, 0.0, 0.95),
            ("White Point", "intensity", "FLOAT", 0.02, 0.05, 2.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("MOSAIC", "POSTERIZE"):
        return [
            ("Levels / Cells", "scale", "FLOAT", 0.2, 1.0, 60.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "THRESHOLD":
        return [
            ("Cutoff", "threshold", "FLOAT", 0.02, 0.0, 1.0),
            ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype == "CHECKER_GRID":
        return [
            ("Grid Color", "color_a", "COLOR", 0, 0, 1),
            ("Grid Size X", "scale", "FLOAT", 0.25, 1.0, 80.0),
            ("Grid Size Y", "scale_y", "FLOAT", 0.25, 1.0, 80.0),
            ("Line Width", "radius", "FLOAT", 0.005, 0.005, 1.0),
            ("Opacity", "mix", "FLOAT", 0.02, 0.0, 1.0),
        ]
    if etype in ("TINT", "TRITONE"):
        specs = [("Color A", "color_a", "COLOR", 0, 0, 1), ("Color B", "color_b", "COLOR", 0, 0, 1)]
        if etype == "TRITONE":
            specs.append(("Color C", "color_c", "COLOR", 0, 0, 1))
        specs.append(("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0))
        return specs
    return [
        ("Amount", "amount", "FLOAT", 0.04, -5.0, 5.0),
        ("Intensity", "intensity", "FLOAT", 0.04, 0.0, 10.0),
        ("Scale", "scale", "FLOAT", 0.2, 0.1, 80.0),
        ("Mix", "mix", "FLOAT", 0.02, 0.0, 1.0),
    ]


def _draw_left_properties_tab(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    ml = scene.motion_layers
    layer = layer_manager.get_active_layer(scene)
    pad = 10
    iw = w - pad * 2
    if layer is None:
        draw_text(x + pad, cy - 20, "Select or create a layer to inspect.", size=10, color=AE_TEXT_DIM)
        return

    idx = ml.active_layer_index

    # Section: Layer Transform (matches EffectCraft Properties panel!)
    cy -= 20
    if min_y <= cy <= clip_top - 6:
        draw_text(x + pad, cy + 4, "Layer Transform", size=9, color=AE_TEXT)
        _draw_button(state, x + w - pad - 44, cy, 44, 18, "F9", size=8, action_id="EASY_EASE", layer_index=idx)
        _draw_button(state, x + w - pad - 88, cy, 40, 18, "Reset", size=8, action_id="RESET_TRANSFORM", layer_index=idx)

    vec_rows = [
        ("Anchor", "anchor_point", 0.03, None, None, "{:.2f}"),
        ("Position", "position", 0.03, None, None, "{:.2f}"),
        ("Scale %", "scale", 0.5, 0.0, 2000.0, "{:.0f}"),
        ("Rotation", "rotation", 0.5, -3600.0, 3600.0, "{:.1f}\u00b0"),
    ]
    for lbl, attr, step, mn, mx, fmt in vec_rows:
        cy -= 25
        if min_y <= cy <= clip_top - 10:
            is_anim = animation.has_property_keyframes(scene, idx, attr)
            draw_stopwatch_icon(x + pad + 8, cy + 10, is_anim)
            state.register_widget((x + pad, cy, 18, 20), "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name=attr)
            draw_text(x + pad + 22, cy + 6, lbl, size=10, color=AE_TEXT_DIM)
            val = getattr(layer, attr)
            axes = get_prop_axes(attr, layer.is_3d)
            n_axes = len(axes)
            gap = 3
            link_w = 20 if attr == "scale" else 0
            avail = max(84.0, w - pad * 2 - 82 - (link_w + gap if link_w else 0))
            if n_axes == 1:
                fw = min(92.0, avail)
            else:
                fw = max(42.0, (avail - gap * (n_axes - 1)) / n_axes)
            fields_total = n_axes * fw + gap * max(0, n_axes - 1)
            start_x = x + w - pad - fields_total
            if attr == "scale":
                _draw_button(
                    state, start_x - link_w - gap, cy + 1, link_w, 19,
                    "=" if layer.scale_linked else "~",
                    active=layer.scale_linked, size=9,
                    action_id="TOGGLE_SCALE_LINK", layer_index=idx,
                )
            for i_ax, ax in enumerate(axes):
                _draw_scrub_field(
                    state, start_x + i_ax * (fw + gap), cy + 1, fw, 19,
                    val[ax], fmt, step=step, min_val=mn, max_val=mx,
                    target_kind="LAYER", prop_name=attr, vec_index=ax,
                    vec_axes=axes, layer_index=idx,
                )

    # Opacity row
    cy -= 25
    if min_y <= cy <= clip_top - 10:
        is_anim = animation.has_property_keyframes(scene, idx, "opacity")
        draw_stopwatch_icon(x + pad + 8, cy + 10, is_anim)
        state.register_widget((x + pad, cy, 18, 20), "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name="opacity")
        draw_text(x + pad + 22, cy + 6, "Opacity", size=10, color=AE_TEXT_DIM)
        _draw_scrub_field(state, x + w - pad - 80, cy + 1, 80, 19, layer.opacity, "{:.0f}%", step=0.5, min_val=0.0, max_val=100.0, target_kind="LAYER", prop_name="opacity", layer_index=idx)

    cy -= 12
    if min_y <= cy <= clip_top - 10:
        draw_line(x + pad, cy + 4, x + w - pad, cy + 4, AE_BORDER_SUB)

    # Type-Specific Live Properties
    if layer.layer_type == "TEXT":
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, "CHARACTER & BLENDER TEXT", size=10, color=AE_TEXT)
        cy -= 25
        if min_y <= cy <= clip_top - 10:
            preview = layer.text_body.replace("\n", " ")[:22]
            _draw_button(state, x + pad, cy, iw, 21, f"Edit Text: \"{preview}\"", active=True, accent=AE_BLUE_DIM, action_id="EDIT_TEXT", layer_index=idx)
        # Font Picker + Browse File button
        cy -= 24
        if min_y <= cy <= clip_top - 10:
            font_lbl = layer_manager.get_layer_font_display_name(layer)
            fb_w = max(60.0, iw - 28.0)
            _draw_button(
                state, x + pad, cy + 1, fb_w, 20, f"{font_lbl[:22]} v", size=9,
                action_id="OPEN_FONT_MENU", layer_index=idx, mx=x + pad, my=cy,
            )
            _draw_button(
                state, x + pad + fb_w + 3, cy + 1, 25, 20, "...", size=9,
                action_id="LOAD_FONT_FILE", layer_index=idx, font_slot="REGULAR",
            )
        # AE-style Bold / Italic / Underline / All Caps / Small Caps strip
        cy -= 23
        if min_y <= cy <= clip_top - 10:
            styles = (
                ("text_bold", "B"),
                ("text_italic", "I"),
                ("text_underline", "U"),
                ("text_all_caps", "TT"),
                ("text_small_caps", "Tt"),
            )
            sbw = min(32.0, (iw - 12.0) / 5.0)
            for si, (s_attr, s_lbl) in enumerate(styles):
                _draw_button(
                    state, x + pad + si * (sbw + 3), cy + 1, sbw, 19, s_lbl, size=8,
                    active=bool(getattr(layer, s_attr, False)), accent=AE_BLUE,
                    action_id="TOGGLE_TEXT_STYLE", layer_index=idx, style_attr=s_attr,
                )
        for lbl, attr, step, mn, mx in (
            ("Font Size", "font_size", 0.02, 0.05, 10.0),
            ("Tracking", "letter_spacing", 0.02, 0.3, 4.0),
            ("Line Spacing", "line_spacing", 0.02, 0.3, 4.0),
            ("Shear / Slant", "text_shear", 0.02, -1.0, 1.0),
            ("Weight / Offset", "text_offset", 0.002, -0.1, 0.2),
            ("3D Extrude", "text_extrude", 0.005, 0.0, 1.0),
            ("Bevel Depth", "text_bevel", 0.002, 0.0, 0.1),
        ):
            cy -= 22
            if min_y <= cy <= clip_top - 10:
                draw_text(x + pad + 4, cy + 5, lbl, size=9, color=AE_TEXT_DIM)
                _draw_scrub_field(state, x + w - pad - 80, cy + 1, 80, 18, float(getattr(layer, attr, 0.0)), "{:.2f}", step=step, min_val=mn, max_val=mx, target_kind="LAYER", prop_name=attr, layer_index=idx)
        cy -= 23
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad + 4, cy + 5, "Text Color", size=9, color=AE_TEXT_DIM)
            sw = (x + w - pad - 80, cy + 2, 80, 16)
            c = layer.text_color
            draw_rect(*sw, (c[0], c[1], c[2], 1.0))
            draw_rect_outline(*sw, AE_TEXT_DIM)
            state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="text_color")
        cy -= 24
        if min_y <= cy <= clip_top - 10:
            _draw_button(state, x + pad, cy + 1, iw, 20, "Blender Font & Text Settings...", size=8, action_id="OPEN_TEXT_SETTINGS", layer_index=idx)

        # Per-character Text Animator controls
        anim = layer.text_animator
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            _draw_button(state, x + pad, cy, iw, 21, f"Text Animator: {'ON' if anim.enabled else 'OFF'}", active=anim.enabled, accent=AE_PURPLE_FX, action_id="TOGGLE_TEXT_ANIM", layer_index=idx)
        if anim.enabled:
            cy -= 26
            if min_y <= cy <= clip_top - 10:
                p_lbl = dict((k, l) for k, l, _ in TEXT_ANIMATOR_PRESET_ITEMS).get(anim.preset, anim.preset)
                _draw_button(state, x + pad, cy, iw, 22, f"Style: {p_lbl} (click to cycle)", action_id="CYCLE_TEXT_ANIM", layer_index=idx)

    elif layer.layer_type == "SHAPE":
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, "SHAPE & STROKE TRIM", size=10, color=AE_TEXT)
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            sk_lbl = dict((k, l) for k, l, _ in SHAPE_KIND_ITEMS).get(layer.shape_kind, layer.shape_kind)
            _draw_button(state, x + pad, cy, iw, 22, f"Shape: {sk_lbl} v", action_id="OPEN_SHAPE_MENU", layer_index=idx, mx=x + pad, my=cy)
        shape_fields = [
            ("Width", "shape_width", 0.04, 0.05, 30.0, "{:.2f}"),
            ("Height", "shape_height", 0.04, 0.05, 30.0, "{:.2f}"),
        ]
        if layer.shape_kind == "ROUNDED_RECT":
            shape_fields.append(("Roundness", "corner_radius", 0.01, 0.0, 5.0, "{:.2f}"))
        elif layer.shape_kind in ("POLYGON", "STAR"):
            shape_fields.append(("Sides", "polygon_sides", 1.0, 3.0, 64.0, "{:.0f}"))
            if layer.shape_kind == "STAR":
                shape_fields.append(("Inner Ratio", "star_inner_ratio", 0.01, 0.1, 0.95, "{:.2f}"))
        shape_fields.extend([
            ("Stroke W", "stroke_width", 0.003, 0.002, 0.8, "{:.3f}"),
            ("Trim Start", "trim_start", 0.5, 0.0, 100.0, "{:.0f}%"),
            ("Trim End", "trim_end", 0.5, 0.0, 100.0, "{:.0f}%"),
        ])
        for lbl, attr, step, mn, mx, fmt in shape_fields:
            cy -= 24
            if min_y <= cy <= clip_top - 10:
                if attr in ("corner_radius", "trim_start", "trim_end"):
                    is_a = animation.has_property_keyframes(scene, idx, attr)
                    draw_stopwatch_icon(x + pad + 8, cy + 9, is_a)
                    state.register_widget((x + pad, cy, 18, 20), "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name=attr)
                draw_text(x + pad + 22, cy + 6, lbl, size=10, color=AE_TEXT_DIM)
                _draw_scrub_field(state, x + w - pad - 80, cy + 1, 80, 18, getattr(layer, attr), fmt, step=step, min_val=mn, max_val=mx, target_kind="LAYER", prop_name=attr, layer_index=idx)
        cy -= 24
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad + 4, cy + 6, "Fill / Stroke", size=10, color=AE_TEXT_DIM)
            fc = layer.fill_color
            sc = layer.stroke_color
            sw1 = (x + w - pad - 84, cy + 2, 38, 16)
            sw2 = (x + w - pad - 40, cy + 2, 38, 16)
            draw_rect(*sw1, (fc[0], fc[1], fc[2], 1.0))
            draw_rect_outline(*sw1, AE_TEXT_DIM)
            state.register_widget(sw1, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="fill_color")
            draw_rect(*sw2, (sc[0], sc[1], sc[2], 1.0))
            draw_rect_outline(*sw2, AE_TEXT_DIM)
            state.register_widget(sw2, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="stroke_color")

    elif layer.layer_type == "SOLID":
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad + 4, cy + 6, "Solid Color", size=10, color=AE_TEXT_DIM)
            sw = (x + w - pad - 80, cy + 2, 80, 18)
            c = layer.solid_color
            draw_rect(*sw, (c[0], c[1], c[2], 1.0))
            draw_rect_outline(*sw, AE_TEXT_DIM)
            state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="solid_color")

    elif layer.layer_type == "REFLECTIVE_FLOOR":
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, "REFLECTIVE FLOOR", size=10, color=AE_TEXT)
        for lbl, attr in (
            ("Reflectivity", "floor_reflectivity"),
            ("Roughness", "floor_roughness"),
            ("Gloss Blur", "floor_gloss_blur"),
            ("Streaks", "floor_streaks"),
            ("Falloff", "floor_falloff"),
            ("Breakup", "floor_breakup_strength"),
        ):
            cy -= 24
            if min_y <= cy <= clip_top - 10:
                draw_text(x + pad + 4, cy + 6, lbl, size=10, color=AE_TEXT_DIM)
                _draw_scrub_field(state, x + w - pad - 80, cy + 1, 80, 18, getattr(layer, attr), "{:.2f}", step=0.01, min_val=0.0, max_val=1.0, target_kind="LAYER", prop_name=attr, layer_index=idx)

    elif layer.layer_type == "PRECOMP":
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, "NESTED PRE-COMP", size=10, color=AE_TEXT)
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            cname = layer.precomp_scene.name if layer.precomp_scene else "(Unlinked)"
            _draw_button(
                state, x + pad, cy, iw, 22,
                f"Open Pre-Comp: {cname[:16]} ->",
                active=True, accent=AE_BLUE, size=9,
                action_id="SWITCH_COMP", scene_name=cname,
            )

    elif layer.layer_type == "SVG":
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, "VECTOR LOGO (SVG)", size=10, color=AE_TEXT)
        for lbl, attr, step, mx in (
            ("3D Extrude", "svg_extrude", 0.005, 2.0),
            ("3D Bevel", "svg_bevel", 0.002, 0.2),
        ):
            cy -= 24
            if min_y <= cy <= clip_top - 10:
                draw_text(x + pad + 4, cy + 6, lbl, size=10, color=AE_TEXT_DIM)
                _draw_scrub_field(
                    state, x + w - pad - 80, cy + 1, 80, 18,
                    getattr(layer, attr, 0.0), "{:.3f}", step=step, min_val=0.0, max_val=mx,
                    target_kind="LAYER", prop_name=attr, layer_index=idx,
                )
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            use_ov = bool(getattr(layer, "svg_use_color_override", False))
            _draw_button(
                state, x + pad, cy + 1, iw - 54, 19,
                f"Color Override: {'ON' if use_ov else 'OFF'}",
                active=use_ov, accent=AE_BLUE, size=8,
                action_id="TOGGLE_SVG_COLOR_OVERRIDE", layer_index=idx,
            )
            sw = (x + w - pad - 48, cy + 1, 48, 19)
            c = layer.solid_color
            draw_rect(*sw, (c[0], c[1], c[2], 1.0))
            draw_rect_outline(*sw, AE_TEXT_DIM)
            state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="solid_color")

    elif layer.layer_type == "GREASE_PENCIL":
        from . import gp_paint
        n_strokes = len(gp_paint.load_strokes(layer))
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad, cy + 4, f"PAINT / GREASE PENCIL ({n_strokes} strokes)", size=10, color=(0.98, 0.68, 0.34, 1.0))

        # Brush / Eraser mode buttons + Brush Color swatch
        cy -= 24
        if min_y <= cy <= clip_top - 10:
            is_br = (ml.active_tool == "BRUSH")
            is_er = (ml.active_tool == "ERASER")
            bw_t = (iw - 58) * 0.5
            _draw_button(state, x + pad, cy + 1, bw_t, 19, "Brush (B)", active=is_br, accent=AE_BLUE, size=8, action_id="SET_TOOL", tool="BRUSH")
            _draw_button(state, x + pad + bw_t + 4, cy + 1, bw_t, 19, "Eraser", active=is_er, accent=(0.82, 0.28, 0.28, 1.0), size=8, action_id="SET_TOOL", tool="ERASER")
            sw = (x + w - pad - 48, cy + 1, 48, 19)
            bc = getattr(ml, "gp_brush_color", (1.0, 0.35, 0.20, 1.0))
            draw_rect(*sw, (bc[0], bc[1], bc[2], 1.0))
            draw_rect_outline(*sw, AE_TEXT_DIM)
            state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="gp_brush_color")

        # Brush Presets row (Marker / Airbrush / Calligraphy / Chalk)
        cy -= 22
        if min_y <= cy <= clip_top - 10:
            presets = (("MARKER", "Marker"), ("AIRBRUSH", "Airbrush"), ("CALLIGRAPHY", "Callig"), ("CHALK", "Chalk"))
            pw_b = (iw - 9.0) / 4.0
            for pi, (pid, plbl) in enumerate(presets):
                px_b = x + pad + pi * (pw_b + 3.0)
                _draw_button(
                    state, px_b, cy + 1, pw_b, 17, plbl,
                    active=False, accent=(0.30, 0.36, 0.46, 1.0), size=8,
                    action_id="GP_BRUSH_PRESET", preset_id=pid,
                )

        # Global Brush Size / Softness / Taper / Opacity / Smoothing / Eraser / Stroke Scale
        for lbl, tk, attr, fmt, step, mn, mx in (
            ("Brush Size  [ ]", "SCENE", "gp_brush_size", "{:.2f}", 0.005, 0.01, 2.0),
            ("Brush Softness", "SCENE", "gp_brush_softness", "{:.0f}%", 1.0, 0.0, 100.0),
            ("Brush Taper", "SCENE", "gp_brush_taper", "{:.0f}%", 1.0, 0.0, 100.0),
            ("Brush Opacity", "SCENE", "gp_brush_opacity", "{:.0f}%", 1.0, 1.0, 100.0),
            ("Smoothing", "SCENE", "gp_brush_smoothing", "{:.0f}", 0.08, 0.0, 6.0),
            ("Eraser Size", "SCENE", "gp_eraser_size", "{:.2f}", 0.01, 0.02, 3.0),
            ("Stroke Scale", "LAYER", "gp_stroke_scale", "{:.2f}x", 0.02, 0.1, 5.0),
        ):
            cy -= 23
            if min_y <= cy <= clip_top - 10:
                draw_text(x + pad + 4, cy + 6, lbl, size=9, color=AE_TEXT_DIM)
                val_c = getattr(ml, attr, 0.1) if tk == "SCENE" else getattr(layer, attr, 1.0)
                _draw_scrub_field(
                    state, x + w - pad - 82, cy + 1, 82, 18,
                    val_c, fmt, step=step, min_val=mn, max_val=mx,
                    target_kind=tk, prop_name=attr, layer_index=idx,
                )

        # Layer Color Override toggle + swatch
        cy -= 23
        if min_y <= cy <= clip_top - 10:
            use_ov = bool(getattr(layer, "gp_use_color_override", False))
            _draw_button(
                state, x + pad, cy + 1, iw - 54, 18,
                "Override Layer Color: ON" if use_ov else "Override Layer Color: OFF",
                active=use_ov, accent=AE_BLUE, size=8,
                action_id="TOGGLE_GP_COLOR_OVERRIDE", layer_index=idx,
            )
            sw_ov = (x + w - pad - 48, cy + 1, 48, 18)
            ov_c = getattr(layer, "solid_color", (1.0, 0.35, 0.20, 1.0))
            draw_rect(*sw_ov, (ov_c[0], ov_c[1], ov_c[2], 1.0))
            draw_rect_outline(*sw_ov, AE_TEXT_DIM)
            state.register_widget(sw_ov, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="solid_color")

        # Write-On Animation Section (with Stopwatches!)
        cy -= 24
        if min_y <= cy <= clip_top - 10:
            draw_line(x + pad, cy + 18, x + w - pad, cy + 18, AE_BORDER_SUB)
            draw_text(x + pad, cy + 3, "WRITE-ON ANIMATION", size=9, color=AE_BLUE_BRIGHT)
            wmode = str(getattr(layer, "gp_write_on_mode", "SEQUENTIAL"))
            _draw_button(
                state, x + w - pad - 86, cy, 86, 17,
                "Sequential" if wmode == "SEQUENTIAL" else "Simultaneous",
                active=True, accent=(0.24, 0.34, 0.50, 1.0), size=8,
                action_id="GP_TOGGLE_WRITE_ON_MODE", layer_index=idx,
            )

        for lbl, attr, fmt, step, mn, mx, has_sw in (
            ("Write-On Start", "gp_write_on_start", "{:.1f}%", 0.5, 0.0, 100.0, True),
            ("Write-On End", "gp_write_on_end", "{:.1f}%", 0.5, 0.0, 100.0, True),
            ("Write-On Offset", "gp_write_on_offset", "{:.1f}%", 0.5, 0.0, 100.0, False),
        ):
            cy -= 23
            if min_y <= cy <= clip_top - 10:
                if has_sw:
                    has_kf = animation.has_property_keyframes(scene, idx, attr)
                    sw_r = (x + pad, cy + 2, 16, 16)
                    draw_stopwatch_icon(sw_r[0] + 8, sw_r[1] + 8, has_kf)
                    state.register_widget(sw_r, "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name=attr)
                draw_text(x + pad + (20 if has_sw else 4), cy + 6, lbl, size=9, color=AE_TEXT_DIM)
                _draw_scrub_field(
                    state, x + w - pad - 82, cy + 1, 82, 18,
                    getattr(layer, attr, 0.0), fmt, step=step, min_val=mn, max_val=mx,
                    target_kind="LAYER", prop_name=attr, layer_index=idx,
                )

        cy -= 25
        if min_y <= cy <= clip_top - 10:
            _draw_button(
                state, x + pad, cy + 1, iw, 19,
                "Animate Write-On (0% -> 100%)",
                active=True, accent=AE_BLUE, size=8,
                action_id="GP_ANIMATE_WRITE_ON", layer_index=idx,
            )

        # Grease Pencil as Mask / Track Matte Section
        cy -= 26
        if min_y <= cy <= clip_top - 10:
            draw_line(x + pad, cy + 20, x + w - pad, cy + 20, AE_BORDER_SUB)
            draw_text(x + pad, cy + 4, "MASK / TRACK MATTE", size=9, color=(1.0, 0.84, 0.36, 1.0))

        cy -= 23
        if min_y <= cy <= clip_top - 10:
            draw_text(x + pad + 4, cy + 6, "Mask Feather", size=9, color=AE_TEXT_DIM)
            _draw_scrub_field(
                state, x + w - pad - 82, cy + 1, 82, 18,
                getattr(layer, "gp_mask_feather", 0.02), "{:.3f}", step=0.005, min_val=0.0, max_val=0.5,
                target_kind="LAYER", prop_name="gp_mask_feather", layer_index=idx,
            )

        cy -= 25
        if min_y <= cy <= clip_top - 10:
            half_w = (iw - 4) * 0.5
            _draw_button(
                state, x + pad, cy + 1, half_w, 19, "Mask Layer Below",
                size=8, action_id="GP_USE_AS_MASK", layer_index=idx, inverted=False,
            )
            _draw_button(
                state, x + pad + half_w + 4, cy + 1, half_w, 19, "Invert Mask Below",
                size=8, action_id="GP_USE_AS_MASK", layer_index=idx, inverted=True,
            )

        # Stroke Actions & Native Blender GP Draw Mode
        cy -= 25
        if min_y <= cy <= clip_top - 10:
            half_w = (iw - 4) * 0.5
            _draw_button(state, x + pad, cy + 1, half_w, 19, "Undo Stroke", size=8, action_id="GP_UNDO_STROKE", layer_index=idx)
            _draw_button(state, x + pad + half_w + 4, cy + 1, half_w, 19, "Clear Strokes", size=8, action_id="GP_CLEAR_STROKES", layer_index=idx)

        cy -= 25
        if min_y <= cy <= clip_top - 10:
            half_w = (iw - 4) * 0.5
            _draw_button(state, x + pad, cy + 1, half_w, 19, "Native GP Draw", size=8, action_id="GP_NATIVE_DRAW", layer_index=idx)
            _draw_button(state, x + pad + half_w + 4, cy + 1, half_w, 19, "Sync Native GP", size=8, action_id="GP_SYNC_NATIVE", layer_index=idx)

    layer_masks = getattr(layer, "masks", ())
    # Universal Animated Masks section (works on Regular AND Adjustment Layers!)
    cy -= 28
    if min_y <= cy <= clip_top - 6:
        draw_line(x + pad, cy + 20, x + w - pad, cy + 20, AE_BORDER_SUB)
        draw_text(x + pad, cy + 4, f"Masks ({len(layer_masks)})", size=9, color=(1.0, 0.86, 0.36, 1.0))
        bx_m = x + w - pad
        for stype, slbl, sbw in (("CUSTOM", "+Path", 38), ("STAR", "+Star", 36), ("ELLIPSE", "+Ellip", 38), ("RECT", "+Rect", 38)):
            bx_m -= sbw + 3
            if bx_m > x + pad + 62:
                _draw_button(state, bx_m, cy, sbw, 18, slbl, size=8, action_id="ADD_MASK", layer_index=idx, shape_type=stype)

    from . import masks_engine
    for m_idx, m in enumerate(layer_masks):
        cy -= 22
        if min_y <= cy <= clip_top - 6:
            mc = tuple(m.color)
            draw_rect(x + pad, cy + 4, 8, 12, (mc[0], mc[1], mc[2], 1.0) if m.enabled else (0.3, 0.3, 0.3, 1.0))
            draw_text(x + pad + 12, cy + 5, m.name[:12], size=9, color=AE_TEXT if m.enabled else AE_TEXT_DIM)
            _draw_button(state, x + w - pad - 18, cy + 1, 18, 17, "x", size=8, action_id="REMOVE_MASK", layer_index=idx, mask_index=m_idx)
            _draw_button(state, x + w - pad - 48, cy + 1, 28, 17, "Inv", active=m.inverted, accent=AE_BLUE, size=8, action_id="TOGGLE_MASK_INVERT", layer_index=idx, mask_index=m_idx)
            mlbl = masks_engine.MASK_MODE_SHORT.get(m.mode, "Add")
            _draw_button(state, x + w - pad - 86, cy + 1, 36, 17, mlbl, size=8, action_id="CYCLE_MASK_MODE", layer_index=idx, mask_index=m_idx)
            if m.shape_type != "CUSTOM":
                _draw_button(state, x + w - pad - 122, cy + 1, 34, 17, "Path", size=8, action_id="CONVERT_MASK_CUSTOM", layer_index=idx, mask_index=m_idx)
            else:
                _draw_button(state, x + w - pad - 126, cy + 1, 38, 17, "KeyPt", size=8, action_id="KEYFRAME_MASK_PATH", layer_index=idx, mask_index=m_idx)

        for mlbl, mattr, mstep, mmin, mmax, mfmt in (
            ("Feather", "feather", 0.004, 0.0, 0.5, "{:.3f}"),
            ("Expansion", "expansion", 0.004, -0.5, 0.5, "{:.3f}"),
            ("Opacity", "opacity", 1.0, 0.0, 100.0, "{:.0f}%"),
        ):
            cy -= 20
            if min_y <= cy <= clip_top - 6:
                sub_dp = animation.mask_prop_subpath(m_idx, mattr)
                is_anim_m = animation.has_property_keyframes(scene, idx, sub_dp)
                sw_r = (x + pad + 4, cy + 2, 16, 16)
                draw_stopwatch_icon(sw_r[0] + 8, sw_r[1] + 8, is_anim_m)
                state.register_widget(sw_r, "BUTTON", action_id="TOGGLE_MASK_STOPWATCH", layer_index=idx, mask_index=m_idx, prop_name=mattr)
                draw_text(x + pad + 24, cy + 4, mlbl, size=9, color=AE_TEXT_DIM)
                _draw_scrub_field(
                    state, x + w - pad - 76, cy + 1, 76, 17,
                    float(getattr(m, mattr)), mfmt, step=mstep, min_val=mmin, max_val=mmax,
                    target_kind="MASK", prop_name=mattr, effect_index=m_idx, layer_index=idx,
                )



def _draw_left_projects_tab(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    """After Effects Project Panel: preview card, Name/Type bin, collapsible custom & built-in folders, drag-drop, and footer."""
    ml = scene.motion_layers
    comps = comp_manager.list_compositions(scene)
    all_layers = list(enumerate(ml.layers))
    tree = project_folders.load_tree(scene)
    comp_map = tree["comp_folders"]
    layer_map = tree["layer_folders"]

    # Validate selected custom folder still exists
    sel_fld = project_folders.get_folder(tree, state.selected_project_folder) if state.selected_project_folder else None
    if state.selected_project_folder and sel_fld is None:
        state.selected_project_folder = ""

    footer_h = 26
    list_min_y = y + footer_h + 4
    is_proj_drag = bool(state.drag and state.drag.get("mode") == "PROJECT_ITEM" and state.drag.get("moved"))

    # 1. Top Asset Preview & Metadata Header (Folder info when a folder is selected, else Active Comp!)
    cy -= 52
    if list_min_y <= cy <= clip_top - 4:
        draw_rect(x, cy, w, 50, (0.095, 0.095, 0.095, 1.0))
        draw_line(x, cy, x + w, cy, AE_BORDER)
        thumb_x, thumb_y, thumb_w, thumb_h = x + 6, cy + 7, 46, 34
        draw_rect(thumb_x, thumb_y, thumb_w, thumb_h, (0.04, 0.04, 0.04, 1.0))
        draw_rect_outline(thumb_x, thumb_y, thumb_w, thumb_h, AE_BORDER_SUB)
        info_x = thumb_x + thumb_w + 7
        max_chars = max(8, int((w - (info_x - x) - 6) / 6.2))
        if sel_fld is not None:
            draw_folder_icon(thumb_x + 17, thumb_y + 13, (0.88, 0.72, 0.24, 1.0))
            cnt = project_folders.count_folder_items(tree, sel_fld["id"], comps, all_layers)
            draw_text(info_x, cy + 34, sel_fld["name"][:max_chars], size=9, color=AE_TEXT)
            draw_text(info_x, cy + 21, f"Folder · {cnt} item{'s' if cnt != 1 else ''}"[:max_chars + 4], size=8, color=AE_TEXT_DIM)
            draw_text(info_x, cy + 9, "Right-click to rename/nest"[:max_chars + 4], size=8, color=AE_TEXT_DIM)
        else:
            cur_bpc = exporter.get_project_bpc(scene)
            draw_text(thumb_x + 7, thumb_y + 12, "COMP", size=8, color=AE_TEXT_DIM)
            dur = format_timecode(max(1, scene.frame_end - scene.frame_start + 1), scene.render.fps)
            draw_text(info_x, cy + 34, scene.name[:max_chars], size=9, color=AE_TEXT)
            draw_text(info_x, cy + 21, f"{scene.render.resolution_x} x {scene.render.resolution_y} (1.0)"[:max_chars + 4], size=8, color=AE_TEXT_DIM)
            draw_text(info_x, cy + 9, f"{dur}, {scene.render.fps} fps · {cur_bpc} bpc"[:max_chars + 4], size=8, color=AE_TEXT_DIM)

    # 2. AE Column Header Bar (Name | Type — also acts as Project Root drop target & deselect!)
    cy -= 20
    col_type_x = x + max(106.0, w * 0.57)
    if list_min_y <= cy <= clip_top - 4:
        hdr_r = (x, cy, w, 19)
        hdr_drop = is_proj_drag and _in_rect(state.hover_x, state.hover_y, hdr_r)
        draw_rect(*hdr_r, (0.14, 0.28, 0.46, 1.0) if hdr_drop else AE_BG_HEADER)
        if hdr_drop:
            draw_rect_outline(*hdr_r, AE_BLUE)
        draw_line(x, cy, x + w, cy, AE_BORDER)
        draw_line(col_type_x - 5, cy, col_type_x - 5, cy + 19, AE_BORDER)
        draw_text(x + 8, cy + 5, "Drop -> Root" if hdr_drop else "Name", size=8, color=(1, 1, 1, 1) if hdr_drop else AE_TEXT_DIM)
        draw_text(col_type_x, cy + 5, "Type", size=8, color=AE_TEXT_DIM)
        state.register_widget(hdr_r, "PROJECT_DROP_TARGET", folder_id="")
        state.register_widget(hdr_r, "BUTTON", action_id="SELECT_PROJECT_ROOT")

    # Background area click/right-click catcher (registered early so rows sit on top!)
    body_r = (x, list_min_y, w, max(1.0, cy - list_min_y))
    state.register_widget(body_r, "PROJECT_BG")

    row_idx = 0

    def _row_bg(ry, rh, selected=False, drop_hl=False):
        if drop_hl:
            draw_rect(x, ry, w, rh, (0.14, 0.30, 0.50, 1.0))
            draw_rect_outline(x + 1, ry, max(1.0, w - 2), rh, AE_BLUE)
        elif selected:
            draw_rect(x, ry, w, rh, AE_BG_SELECT)
        elif row_idx % 2 == 1:
            draw_rect(x, ry, w, rh, (0.106, 0.106, 0.106, 1.0))

    def _draw_comp_row(sc, depth: int):
        nonlocal cy, row_idx
        cy -= 20
        if list_min_y <= cy <= clip_top - 4:
            is_cur = (sc == scene) and not state.selected_project_folder
            indent = depth * 12.0
            _row_bg(cy, 20, selected=is_cur)
            draw_comp_icon(x + 12 + indent, cy + 10.0, AE_BLUE_BRIGHT if (sc == scene) else AE_TEXT_DIM)
            name_max = max(5, int((col_type_x - (x + 23 + indent) - 4) / 6.0))
            draw_text(x + 23 + indent, cy + 5.5, sc.name[:name_max], size=9, color=(1.0, 1.0, 1.0, 1.0) if (sc == scene) else AE_TEXT)
            if sc == scene:
                draw_text(col_type_x, cy + 5.5, "Composition"[:max(4, int((x + w - col_type_x - 4) / 5.5))], size=8, color=AE_TEXT)
                row_r = (x, cy, w, 20)
            else:
                _draw_button(state, x + w - 40, cy + 1.5, 36, 17, "+Use", size=8, action_id="NEST_COMP", scene_name=sc.name)
                row_r = (x, cy, max(20.0, w - 42), 20)
            state.register_widget(
                row_r, "PROJECT_ITEM",
                item_kind="COMP", scene_name=sc.name, label=sc.name,
            )
        row_idx += 1

    def _draw_layer_row(li: int, layer, depth: int):
        nonlocal cy, row_idx
        cy -= 19
        if list_min_y <= cy <= clip_top - 4:
            is_sel = (li == ml.active_layer_index) and not state.selected_project_folder
            indent = depth * 12.0
            _row_bg(cy, 19, selected=is_sel)
            ix = x + 12 + indent
            if layer.layer_type == "SOLID":
                sc_col = layer.solid_color
                draw_layer_type_icon("SOLID", ix, cy + 9.5, (sc_col[0], sc_col[1], sc_col[2], 1.0))
                tlbl = "Solid"
            else:
                lbl_col = LABEL_COLOR_RGBA.get(layer.label_color, AE_BLUE)
                draw_layer_type_icon(layer.layer_type, ix, cy + 9.5, lbl_col)
                tlbl = layer.layer_type.title()[:7]
            name_max = max(5, int((col_type_x - (ix + 11) - 4) / 5.8))
            draw_text(ix + 11, cy + 4.5, layer.name[:name_max], size=9, color=(1, 1, 1, 1) if is_sel else AE_TEXT_DIM)
            draw_text(col_type_x, cy + 4.5, tlbl, size=8, color=AE_TEXT_DIM)
            state.register_widget(
                (x, cy, w, 19), "PROJECT_ITEM",
                item_kind="LAYER", layer_index=li, layer_uid=getattr(layer, "uid", ""), label=layer.name,
            )
        row_idx += 1

    def _draw_custom_folder_recursive(fld: dict, depth: int):
        nonlocal cy, row_idx
        fid = fld["id"]
        is_open = bool(fld.get("expanded", True))
        is_sel = (state.selected_project_folder == fid)
        indent = depth * 12.0
        cnt = project_folders.count_folder_items(tree, fid, comps, all_layers)

        cy -= 20
        if list_min_y <= cy <= clip_top - 4:
            row_r = (x, cy, w, 20)
            drop_hl = is_proj_drag and _in_rect(state.hover_x, state.hover_y, row_r)
            _row_bg(cy, 20, selected=is_sel, drop_hl=drop_hl)
            draw_chevron_icon(x + 7.5 + indent, cy + 10.0, is_open, col=AE_TEXT if is_sel else AE_TEXT_DIM, size=3.0)
            fcol = (0.95, 0.78, 0.28, 1.0) if is_open else (0.78, 0.64, 0.24, 1.0)
            draw_folder_icon(x + 15 + indent, cy + 5.5, fcol, opened=is_open)
            name_max = max(5, int((col_type_x - (x + 30 + indent) - 4) / 5.8))
            draw_text(x + 30 + indent, cy + 5.5, fld["name"][:name_max], size=9, color=(1, 1, 1, 1) if is_sel else AE_TEXT)
            type_lbl = f"Folder ({cnt})" if (cnt > 0 and not is_open) else "Folder"
            draw_text(col_type_x, cy + 5.5, type_lbl[:max(4, int((x + w - col_type_x - 4) / 5.5))], size=8, color=AE_TEXT_DIM)

            toggle_r = (x + indent, cy, 26.0, 20.0)
            state.register_widget(row_r, "PROJECT_DROP_TARGET", folder_id=fid)
            state.register_widget(
                row_r, "PROJECT_ITEM",
                item_kind="FOLDER", folder_id=fid, label=fld["name"], toggle_rect=toggle_r,
            )
        row_idx += 1

        if not is_open:
            return

        # 1. Nested subfolders
        for child_f in tree["folders"]:
            if child_f["parent"] == fid:
                _draw_custom_folder_recursive(child_f, depth + 1)
        # 2. Compositions in this folder
        for sc in comps:
            if comp_map.get(sc.name, "") == fid:
                _draw_comp_row(sc, depth + 1)
        # 3. Layers/Solids/Footage in this folder
        for li, layer in all_layers:
            if layer_map.get(getattr(layer, "uid", ""), "") == fid:
                _draw_layer_row(li, layer, depth + 1)

    # 3. Render Root Custom Folders
    for fld in tree["folders"]:
        if not fld["parent"]:
            _draw_custom_folder_recursive(fld, depth=0)

    # 4. Render Root Compositions (not placed inside a custom folder)
    for sc in comps:
        if not comp_map.get(sc.name, ""):
            _draw_comp_row(sc, depth=0)

    # 5. Built-in Collapsible Asset Folders (for layers not placed inside a custom folder)
    unassigned_layers = [(li, l) for li, l in all_layers if not layer_map.get(getattr(l, "uid", ""), "")]
    builtin_bins = [
        ("SOLIDS", "Solids", (0.90, 0.74, 0.26, 1.0), [(li, l) for li, l in unassigned_layers if l.layer_type == "SOLID"], True),
        ("FOOTAGE", "Footage", (0.38, 0.66, 0.94, 1.0), [(li, l) for li, l in unassigned_layers if l.layer_type in ("IMAGE", "VIDEO")], False),
        ("LAYERS", "Layers", (0.68, 0.54, 0.92, 1.0), [(li, l) for li, l in unassigned_layers if l.layer_type not in ("SOLID", "IMAGE", "VIDEO")], False),
    ]
    for bkey, blbl, bcol, items_bin, always_show in builtin_bins:
        if not items_bin and not always_show:
            continue
        is_open = project_folders.is_builtin_expanded(tree, bkey)
        cy -= 20
        if list_min_y <= cy <= clip_top - 4:
            row_r = (x, cy, w, 20)
            _row_bg(cy, 20)
            draw_chevron_icon(x + 7.5, cy + 10.0, is_open, col=AE_TEXT_DIM, size=3.0)
            draw_folder_icon(x + 15, cy + 5.5, bcol, opened=is_open)
            draw_text(x + 30, cy + 5.5, blbl, size=9, color=AE_TEXT)
            t_str = f"Folder ({len(items_bin)})" if (items_bin and not is_open) else "Folder"
            draw_text(col_type_x, cy + 5.5, t_str[:max(4, int((x + w - col_type_x - 4) / 5.5))], size=8, color=AE_TEXT_DIM)
            state.register_widget(
                row_r, "BUTTON",
                action_id="TOGGLE_PROJECT_FOLDER", folder_id=bkey, is_builtin=True,
                proj_builtin=bkey,
            )
        row_idx += 1
        if is_open:
            for li, layer in items_bin:
                _draw_layer_row(li, layer, depth=1)

    # 6. Pinned Bottom After Effects Project Footer Bar (+Fld | +Comp | PreC | Imp | 8/16/32 bpc | Trash)
    draw_rect(x, y, w, footer_h, AE_BG_DARK)
    draw_line(x, y + footer_h, x + w, y + footer_h, AE_BORDER)
    bx = x + 4
    by = y + 3
    bh = 19
    trash_x = x + w - 26
    cur_bpc = exporter.get_project_bpc(scene)
    bpc_w = 42
    bpc_x = max(x + 4, trash_x - bpc_w - 4)
    left_limit = bpc_x - 3

    if bx + 36 <= left_limit:
        _draw_button(state, bx, by, 36, bh, "+Fld", size=8, action_id="NEW_PROJECT_FOLDER")
        bx += 39
    if bx + 44 <= left_limit:
        _draw_button(state, bx, by, 44, bh, "+Comp", size=8, action_id="NEW_COMP")
        bx += 47
    if bx + 34 <= left_limit:
        _draw_button(state, bx, by, 34, bh, "PreC", size=8, action_id="PRECOMPOSE_LAYER")
        bx += 37
    if bx + 30 <= left_limit:
        _draw_button(state, bx, by, 30, bh, "Imp", size=8, action_id="ADD_LAYER", layer_type="IMAGE")
        bx += 33

    bpc_accent = (0.16, 0.64, 0.76, 1.0) if cur_bpc == "32" else AE_BLUE
    _draw_button(
        state, bpc_x, by, bpc_w, bh, f"{cur_bpc} bpc", size=8,
        active=(cur_bpc != "8"), accent=bpc_accent,
        action_id="OPEN_COLOR_DEPTH_MENU",
        bpc_btn_x=bpc_x, bpc_btn_top=by + bh,
    )
    del_act = "DELETE_PROJECT_FOLDER" if state.selected_project_folder else "DELETE_COMP"
    _draw_button(state, trash_x, by, 22, bh, "", size=8, icon_fn=draw_trash_icon, action_id=del_act)


# ---------------------------------------------------------------------------
# 3. Standalone Dockable Panel Renderers (Preview, Align, Char, Info, Effects & Presets)
# ---------------------------------------------------------------------------

def _draw_preview_panel(context, scene, x, y, w, body_h, state: StudioUIState):
    from . import ram_cache
    pad = 8
    iw = max(60.0, w - pad * 2)
    is_live_playing = bool(context.screen and context.screen.is_animation_playing)
    fps_info = ram_cache.get_fps_status(scene, is_blender_playing=is_live_playing)
    c_stats = ram_cache.get_cache_stats(scene)
    is_ram_active = bool(c_stats["is_caching"] or c_stats["is_ram_playing"])
    is_any_playing = bool(is_live_playing or c_stats["is_ram_playing"])

    # Row 1 (top): Transport buttons + RAM Preview + Purge
    top_y = y + body_h - 26.0
    bh = 21.0
    if body_h < 48.0:
        top_y = y + max(3.0, (body_h - bh) * 0.5)

    bx = x + pad
    for dx, bw, cmd in ((0, 22, "START"), (25, 22, "PREV"), (50, 38, "PLAY"), (91, 22, "NEXT"), (116, 22, "END")):
        is_play_btn = (cmd == "PLAY")
        _draw_button(
            state, bx + dx, top_y, bw, bh, "",
            active=(is_play_btn and is_any_playing),
            accent=AE_GREEN_OK if c_stats["is_ram_playing"] else AE_BLUE,
            radius=4.0 if is_play_btn else 3.0,
            icon_fn=(lambda cx, cy, col, _c=cmd, _p=is_any_playing: draw_transport_icon(_c, cx, cy, col, is_playing=_p)),
            action_id="TRANSPORT",
            cmd=cmd,
        )

    rx = x + w - pad
    purge_w = 38.0
    ram_w = max(46.0, min(72.0, rx - (bx + 142.0) - purge_w - 4.0))
    if rx - purge_w > bx + 144.0:
        _draw_button(
            state, rx - purge_w, top_y, purge_w, bh, "Purge", size=8,
            action_id="PURGE_RAM_CACHE",
        )
        rx -= (purge_w + 3.0)
    if rx - ram_w >= bx + 140.0:
        ram_lbl = "Stop" if c_stats["is_caching"] else "RAM"
        _draw_button(
            state, rx - ram_w, top_y, ram_w, bh, ram_lbl, size=8,
            active=is_ram_active,
            accent=AE_GREEN_OK,
            action_id="RAM_PREVIEW",
        )

    # Row 2 (bottom): After Effects-style Live Frame Rate Indicator + RAM Cache progress strip
    if body_h >= 46.0:
        row2_y = top_y - 21.0
        mode = fps_info["mode"]
        if mode == "CACHING":
            dot_col = AE_GREEN_OK
            txt_col = AE_GREEN_OK
        elif mode in ("RAM", "LIVE"):
            dot_col = AE_GREEN_OK if fps_info["is_realtime"] else AE_RED_PLAY
            txt_col = AE_GREEN_OK if fps_info["is_realtime"] else AE_RED_PLAY
        else:
            dot_col = AE_GREEN_OK if c_stats["cached_in_work"] > 0 else AE_TEXT_DIM
            txt_col = AE_TEXT_DIM

        draw_circle(x + pad + 4.0, row2_y + 10.0, 3.0, dot_col, segments=10)
        draw_text(x + pad + 11.0, row2_y + 6.0, fps_info["label"][:30], size=8, color=txt_col)

        # Compact MB usage right-aligned
        if c_stats["cached_count"] > 0:
            mb_txt = f"{c_stats['ram_mb']:.0f}MB"
            mb_w = _measure_text_width(mb_txt, size=8)
            if x + pad + 11.0 + _measure_text_width(fps_info["label"][:30], size=8) + 6.0 < x + w - pad - mb_w:
                draw_text(x + w - pad - mb_w, row2_y + 6.0, mb_txt, size=8, color=AE_TEXT_DIM)

        # Thin AE green RAM cache fill meter at bottom of Preview panel
        bar_y = max(y + 4.0, row2_y - 4.0)
        draw_rect(x + pad, bar_y, iw, 3.0, (0.07, 0.08, 0.09, 1.0))
        fill_ratio = min(1.0, max(0.0, c_stats["cached_in_work"] / float(max(1, c_stats["work_total"]))))
        if fill_ratio > 0.0:
            draw_rect(x + pad, bar_y, iw * fill_ratio, 3.0, AE_GREEN_OK)


def _draw_align_panel(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    pad = 8
    iw = max(40.0, w - pad * 2)
    cy -= 22
    if min_y <= cy <= clip_top - 4:
        draw_text(x + pad, cy + 6, "Align Layers to Composition", size=9, color=AE_TEXT_DIM)
    cy -= 28
    if min_y <= cy <= clip_top - 4:
        bw = max(20.0, (iw - 15.0) / 6.0)
        for i, aid in enumerate(("LEFT", "HCENTER", "RIGHT", "TOP", "VCENTER", "BOTTOM")):
            _draw_button(
                state, x + pad + i * (bw + 3.0), cy, bw, 24, "",
                icon_fn=(lambda cx, cy_, col, _m=aid: draw_align_icon(_m, cx, cy_, col)),
                action_id="ALIGN_LAYER",
                align_mode=aid,
            )


def _draw_char_panel(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    ml = scene.motion_layers
    pad = 8
    iw = max(40.0, w - pad * 2)
    layer = layer_manager.get_active_layer(scene)
    idx = ml.active_layer_index

    if layer is None or layer.layer_type != "TEXT":
        if min_y <= cy - 22 <= clip_top - 4:
            draw_text(x + pad, cy - 22, "Select a Text layer to edit typography & Text Animator.", size=9, color=AE_TEXT_DIM)
        return

    # 1. Edit Live + Native Blender Font & Text Settings button on one crisp row
    cy -= 21
    if min_y <= cy <= clip_top - 4:
        preview = layer.text_body.replace("\n", " ")[:12]
        ed_w = max(56.0, iw - 66.0)
        _draw_button(state, x + pad, cy + 1, ed_w, 18, f"Edit: \"{preview}\"", active=True, accent=AE_BLUE_DIM, size=8, action_id="EDIT_TEXT", layer_index=idx)
        _draw_button(state, x + pad + ed_w + 3, cy + 1, 63, 18, "All Text...", size=8, action_id="OPEN_TEXT_SETTINGS", layer_index=idx)

    # 2. Font Family Picker + Browse .ttf/.otf button
    cy -= 21
    if min_y <= cy <= clip_top - 4:
        font_lbl = layer_manager.get_layer_font_display_name(layer)
        fb_w = max(60.0, iw - 28.0)
        _draw_button(
            state, x + pad, cy + 1, fb_w, 18, f"{font_lbl[:20]} v", size=8,
            action_id="OPEN_FONT_MENU", layer_index=idx, mx=x + pad, my=cy,
        )
        _draw_button(
            state, x + pad + fb_w + 3, cy + 1, 25, 18, "...", size=8,
            action_id="LOAD_FONT_FILE", layer_index=idx, font_slot="REGULAR",
        )

    # 3. Style Toggles (Bold / Italic / Underline / All Caps / Small Caps) + Fill Color Swatch
    cy -= 21
    if min_y <= cy <= clip_top - 4:
        sw_w = 26.0
        styles = (
            ("text_bold", "B"),
            ("text_italic", "I"),
            ("text_underline", "U"),
            ("text_all_caps", "TT"),
            ("text_small_caps", "Tt"),
        )
        sbw = max(20.0, min(28.0, (iw - sw_w - 16.0) / 5.0))
        for si, (s_attr, s_lbl) in enumerate(styles):
            _draw_button(
                state, x + pad + si * (sbw + 2.5), cy + 1, sbw, 18, s_lbl, size=8,
                active=bool(getattr(layer, s_attr, False)), accent=AE_BLUE,
                action_id="TOGGLE_TEXT_STYLE", layer_index=idx, style_attr=s_attr,
            )
        sw = (x + w - pad - sw_w, cy + 3, sw_w, 14)
        c = layer.text_color
        draw_rect(*sw, (c[0], c[1], c[2], 1.0))
        draw_rect_outline(*sw, AE_BORDER_SUB)
        state.register_widget(sw, "BUTTON", action_id="PICK_COLOR", layer_index=idx, effect_index=-1, prop_name="text_color")

    # 4. Primary Typography Metrics (Size / Track, Lead / Shear)
    col_w = max(48.0, (iw - 10.0) * 0.5)
    col2_x = x + pad + col_w + 8.0
    lbl_w = 32.0
    fld_w = max(38.0, col_w - lbl_w - 2.0)

    def _draw_metric_pair(left_m, right_m):
        nonlocal cy
        cy -= 20
        if min_y <= cy <= clip_top - 4:
            l_lbl, l_attr, l_fmt, l_st, l_mn, l_mx = left_m
            r_lbl, r_attr, r_fmt, r_st, r_mn, r_mx = right_m
            draw_text(x + pad, cy + 4, l_lbl, size=8, color=AE_TEXT_DIM)
            _draw_scrub_field(
                state, x + pad + lbl_w, cy + 1, fld_w, 16,
                float(getattr(layer, l_attr, 0.0)), l_fmt, step=l_st, min_val=l_mn, max_val=l_mx,
                target_kind="LAYER", prop_name=l_attr, layer_index=idx,
            )
            draw_text(col2_x, cy + 4, r_lbl, size=8, color=AE_TEXT_DIM)
            _draw_scrub_field(
                state, col2_x + lbl_w, cy + 1, fld_w, 16,
                float(getattr(layer, r_attr, 0.0)), r_fmt, step=r_st, min_val=r_mn, max_val=r_mx,
                target_kind="LAYER", prop_name=r_attr, layer_index=idx,
            )

    _draw_metric_pair(
        ("Size", "font_size", "{:.2f}", 0.02, 0.05, 10.0),
        ("VA", "letter_spacing", "{:.2f}", 0.02, 0.2, 5.0),
    )
    _draw_metric_pair(
        ("Lead", "line_spacing", "{:.2f}", 0.02, 0.3, 4.0),
        ("Slant", "text_shear", "{:.2f}", 0.02, -1.0, 1.0),
    )

    # 5. Alignment (L/C/R/J + V-Align) + Text Animator Toggle
    cy -= 21
    if min_y <= cy <= clip_top - 4:
        for i_al, (al_id, al_lbl) in enumerate((("LEFT", "L"), ("CENTER", "C"), ("RIGHT", "R"), ("JUSTIFY", "J"))):
            _draw_button(state, x + pad + i_al * 22, cy + 1, 20, 17, al_lbl, active=(layer.text_align_x == al_id), size=8, action_id="SET_TEXT_ALIGN", layer_index=idx, align_x=al_id)
        ay_short = {"TOP": "Top", "TOP_BASELINE": "TopB", "CENTER": "Mid", "BOTTOM_BASELINE": "BotB", "BOTTOM": "Bot"}.get(getattr(layer, "text_align_y", "CENTER"), "Mid")
        vy_x = x + pad + 90
        vy_w = 46.0
        _draw_button(
            state, vy_x, cy + 1, vy_w, 17, f"V:{ay_short}", size=8,
            action_id="OPEN_TEXT_ALIGN_Y_MENU", layer_index=idx, mx=vy_x, my=cy,
        )
        anim = layer.text_animator
        an_x = vy_x + vy_w + 3
        _draw_button(state, an_x, cy + 1, max(44.0, x + w - pad - an_x), 17, f"Anim:{'ON' if anim.enabled else 'OFF'}", active=anim.enabled, accent=AE_PURPLE_FX, size=8, action_id="TOGGLE_TEXT_ANIM", layer_index=idx)

    anim = layer.text_animator
    if anim.enabled:
        cy -= 21
        if min_y <= cy <= clip_top - 4:
            p_lbl = dict((k, l) for k, l, _ in TEXT_ANIMATOR_PRESET_ITEMS).get(anim.preset, anim.preset)
            e_lbl = dict((k, l) for k, l, _ in EASE_TYPE_ITEMS).get(anim.ease_type, anim.ease_type)
            half_w = (iw - 4) * 0.5
            _draw_button(state, x + pad, cy + 1, half_w, 17, f"{p_lbl[:11]} v", size=8, action_id="OPEN_TEXT_ANIM_PRESET_MENU", layer_index=idx, mx=x + pad, my=cy)
            _draw_button(state, x + pad + half_w + 4, cy + 1, half_w, 17, f"{e_lbl[:10]} v", size=8, action_id="OPEN_TEXT_ANIM_EASE_MENU", layer_index=idx, mx=x + pad + half_w + 4, my=cy)

        val_x = x + w - pad - 72
        for p_lbl, p_attr, p_kind, p_step, p_min, p_max, p_fmt in TEXT_ANIM_PARAM_SPECS:
            if p_attr == "wave_frequency" and anim.preset != "WAVE":
                continue
            if p_attr == "tracking" and anim.preset != "TRACKING":
                continue
            cy -= 19
            if not (min_y <= cy <= clip_top - 4):
                continue
            subpath = animation.text_anim_prop_subpath(p_attr)
            is_anim = animation.has_property_keyframes(scene, idx, subpath)
            draw_stopwatch_icon(x + pad + 7, cy + 9, is_anim)
            state.register_widget((x + pad, cy, 15, 18), "BUTTON", action_id="TOGGLE_STOPWATCH", layer_index=idx, prop_name=subpath)
            draw_text(x + pad + 20, cy + 4, p_lbl, size=8, color=AE_TEXT if is_anim else AE_TEXT_DIM)
            _draw_scrub_field(
                state, val_x, cy + 1, 72, 16,
                float(getattr(anim, p_attr)), p_fmt, step=p_step, min_val=p_min, max_val=p_max,
                target_kind="TEXT_ANIM", prop_name=p_attr, layer_index=idx,
            )

    # 6. Extended Blender 3D Text & Paragraph Metrics (scroll cleanly below when Text Animator is expanded)
    _draw_metric_pair(
        ("Word", "word_spacing", "{:.2f}", 0.02, 0.1, 10.0),
        ("Wt", "text_offset", "{:.3f}", 0.002, -0.1, 0.2),
    )
    _draw_metric_pair(
        ("Ext", "text_extrude", "{:.3f}", 0.005, 0.0, 1.0),
        ("Bev", "text_bevel", "{:.3f}", 0.002, 0.0, 0.1),
    )
    _draw_metric_pair(
        ("Wrap", "text_box_width", "{:.2f}", 0.05, 0.0, 40.0),
        ("Res", "text_resolution", "{:.0f}", 1.0, 1.0, 64.0),
    )


def _draw_info_panel(scene, x, y, w, cy, min_y, clip_top, state: StudioUIState):
    from . import ram_cache
    pad = 8
    layer = layer_manager.get_active_layer(scene)
    scr = getattr(bpy.context, "screen", None)
    is_live = bool(scr is not None and getattr(scr, "is_animation_playing", False))
    fps_info = ram_cache.get_fps_status(scene, is_blender_playing=is_live)
    c_stats = ram_cache.get_cache_stats(scene)

    cy -= 68
    if not (min_y <= cy <= clip_top - 4):
        return
    draw_rect(x + 6, cy, max(40.0, w - 12), 62, AE_BG_DARK)
    if layer is not None:
        p = layer.position
        sc = layer.scale
        draw_text(x + pad + 4, cy + 47, f"{layer.name[:18]}  [{'3D' if layer.is_3d else '2D'}]", size=9, color=AE_TEXT)
        draw_text(x + pad + 4, cy + 34, f"X: {p[0]:.2f}   Y: {p[1]:.2f}   Z: {p[2]:.2f}", size=9, color=AE_BLUE_TEXT)
        draw_text(x + pad + 4, cy + 21, f"S: {sc[0]:.0f}%  R: {layer.rotation[2]:.1f}\u00b0  O: {layer.opacity:.0f}%", size=9, color=AE_TEXT_DIM)
    else:
        draw_text(x + pad + 4, cy + 43, f"Cursor: X {int(state.hover_x)}  Y {int(state.hover_y)}", size=9, color=AE_TEXT_DIM)
        draw_text(x + pad + 4, cy + 28, f"Comp: {scene.render.resolution_x}x{scene.render.resolution_y} · {scene.render.fps}fps", size=9, color=AE_TEXT_DIM)

    # Authentic After Effects Info-panel Frame Rate Indicator ('fps: 30.0 / 30.0 (realtime)' or red 'NOT realtime')
    draw_line(x + 10, cy + 17, x + w - 10, cy + 17, AE_BORDER_SUB)
    mode = fps_info["mode"]
    if mode == "CACHING":
        fps_col = AE_GREEN_OK
    elif mode in ("RAM", "LIVE"):
        fps_col = AE_GREEN_OK if fps_info["is_realtime"] else AE_RED_PLAY
    else:
        fps_col = AE_GREEN_OK if c_stats["cached_in_work"] > 0 else AE_TEXT_DIM
    draw_circle(x + pad + 7, cy + 8.5, 2.8, fps_col, segments=10)
    draw_text(x + pad + 14, cy + 5, fps_info["info_label"][:32], size=8, color=fps_col)


def _draw_effects_presets_panel(scene, x, y, w, body_h, scroll: float, state: StudioUIState):
    ml = scene.motion_layers
    pad = 8
    iw = max(40.0, w - pad * 2)
    min_y = y + 4.0
    top_y = y + body_h

    # Interactive Live Search Box (rounded pill with crisp magnifying glass icon)
    sb_y = top_y - 27.0
    if sb_y < min_y:
        return
    draw_rounded_rect(x + pad, sb_y, iw, 21, 4.0, AE_BG_INPUT)
    draw_rounded_rect_outline(x + pad, sb_y, iw, 21, 4.0, AE_BLUE_BRIGHT if state.search_focused else AE_BORDER_SUB)
    draw_search_icon(x + pad + 10.5, sb_y + 10.5, AE_BLUE_BRIGHT if state.search_focused else AE_TEXT_DIM)
    q = ml.effect_search
    cursor = "|" if (state.search_focused and int(time.monotonic() * 2) % 2 == 0) else ""
    disp_q = (q + cursor) if (q or state.search_focused) else "Search effects & presets"
    draw_text(x + pad + 21, sb_y + 5.5, disp_q[:26], size=9, color=AE_TEXT if (q or state.search_focused) else AE_TEXT_DIM)
    state.register_widget((x + pad, sb_y, max(20.0, iw - 18), 21), "SEARCH_BOX")
    if q:
        _draw_button(state, x + w - pad - 17, sb_y + 2.5, 15, 16, "", icon_fn=draw_close_icon, action_id="CLEAR_SEARCH")

    clip_top = sb_y - 4.0
    lcy = clip_top + scroll
    ql = q.strip().lower()

    # 1. '* Animation Presets' right at the top of Effects & Presets (exact AE/EffectCraft order!)
    anim_items = [
        (pid, label, cat)
        for pid, label, _desc, cat in animation.ANIMATION_PRESETS
        if not ql or (ql in label.lower() or ql in cat.lower() or ql in "animation presets")
    ]
    if anim_items:
        anim_cat = "* Animation Presets"
        collapsed = (anim_cat in state.collapsed_cats) and not ql
        lcy -= 19
        if min_y <= lcy <= clip_top - 4:
            r = (x + 2, lcy, w - 4, 18)
            if _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None:
                draw_rounded_rect(*r, 2.5, AE_BG_HOVER)
            draw_chevron_icon(x + 10.0, lcy + 9.0, not collapsed, col=AE_TEXT_DIM, size=3.0)
            draw_folder_icon(x + 18, lcy + 5.0, (0.76, 0.56, 0.98, 1.0), opened=(not collapsed))
            draw_text(x + 33, lcy + 4.5, "Animation Presets", size=9, color=AE_TEXT)
            state.register_widget(r, "BUTTON", action_id="TOGGLE_CAT", cat=anim_cat)
        if not collapsed:
            for pid, label, cat in anim_items:
                lcy -= 18
                if min_y <= lcy <= clip_top - 4:
                    r = (x + 16, lcy, w - 20, 17)
                    hov = _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None
                    if hov:
                        draw_rounded_rect(*r, 2.5, AE_BLUE_DIM)
                    draw_diamond(x + 22, lcy + 8.5, 2.6, (1.0, 1.0, 1.0, 1.0) if hov else AE_PURPLE_FX)
                    draw_text(x + 29, lcy + 4, label, size=9, color=(1, 1, 1, 1) if hov else AE_TEXT_DIM)
                    state.register_widget(r, "BUTTON", action_id="APPLY_PRESET", preset_id=pid)

    # 2. All 30 GPU Effects grouped by clean AE folder categories
    categories: dict[str, list] = {}
    for eid, label, desc, cat in EFFECT_TYPE_ITEMS:
        if ql and (ql not in label.lower() and ql not in cat.lower() and ql not in desc.lower()):
            continue
        categories.setdefault(cat, []).append((eid, label))

    for cat, items in categories.items():
        collapsed = (cat in state.collapsed_cats) and not ql
        lcy -= 19
        if min_y <= lcy <= clip_top - 4:
            r = (x + 2, lcy, w - 4, 18)
            if _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None:
                draw_rounded_rect(*r, 2.5, AE_BG_HOVER)
            draw_chevron_icon(x + 10.0, lcy + 9.0, not collapsed, col=AE_TEXT_DIM, size=3.0)
            draw_folder_icon(x + 18, lcy + 5.0, (0.62, 0.66, 0.74, 1.0), opened=(not collapsed))
            draw_text(x + 33, lcy + 4.5, cat, size=9, color=AE_TEXT)
            state.register_widget(r, "BUTTON", action_id="TOGGLE_CAT", cat=cat)
        if collapsed:
            continue
        for eid, label in items:
            lcy -= 18
            if min_y <= lcy <= clip_top - 4:
                r = (x + 16, lcy, w - 20, 17)
                hov = _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None
                if hov:
                    draw_rounded_rect(*r, 2.5, AE_BLUE_DIM)
                draw_circle(x + 22, lcy + 8.5, 2.0, (1.0, 1.0, 1.0, 1.0) if hov else AE_BLUE_TEXT, segments=8)
                draw_text(x + 29, lcy + 4, label, size=9, color=(1, 1, 1, 1) if hov else AE_TEXT_DIM)
                state.register_widget(r, "BUTTON", action_id="ADD_EFFECT", effect_type=eid)


# ---------------------------------------------------------------------------
# 4. Center Composition Viewer Chrome (Authentic AE Header & Bottom Controls)
# ---------------------------------------------------------------------------

def _draw_viewer_chrome(context, scene, rects: StudioRects, state: StudioUIState):
    from . import ram_cache
    ml = scene.motion_layers

    # Viewer Top Tab Strip: '≡ Composition Comp 1' + tabs for all open Comps + '+' + AE FPS Indicator Pill
    hx, hy, hw, hh = rects.viewer_header
    draw_rect(hx, hy, hw, hh, AE_BG_DARK)
    draw_line(hx, hy, hx + hw, hy, AE_BORDER)

    has_3d = any(l.is_3d for l in ml.layers)
    rend_txt = "Classic 3D" if has_3d else f"{scene.render.resolution_x}x{scene.render.resolution_y}"
    rend_w = _measure_text_width(rend_txt, size=8) + (22.0 if has_3d else 14.0)

    is_live_playing = bool(context.screen and context.screen.is_animation_playing)
    fps_info = ram_cache.get_fps_status(scene, is_blender_playing=is_live_playing)
    c_stats = ram_cache.get_cache_stats(scene)
    fps_txt = fps_info["label"] if hw >= 540.0 else fps_info["short_label"]
    fps_pill_w = min(210.0, max(54.0, _measure_text_width(fps_txt, size=8) + 22.0))
    max_tabs_x = hx + hw - rend_w - fps_pill_w - 36.0

    comps = comp_manager.list_compositions(scene)
    tx = hx
    for sc in comps:
        lbl = f"Composition  {sc.name[:12]}" if sc == scene else sc.name[:14]
        tw = max(100.0, min(192.0, _measure_text_width(lbl, size=9) + 38.0))
        if tx + tw > max_tabs_x and sc != scene:
            continue
        is_cur = (sc == scene)
        r = (tx, hy, tw, hh)
        if is_cur:
            draw_rect(*r, AE_BG_PANEL)
            draw_rect(tx, hy + hh - 2.5, tw, 2.5, AE_BLUE_BRIGHT)
        elif _in_rect(state.hover_x, state.hover_y, r) and state.floating_menu is None:
            draw_rect(*r, AE_BG_HOVER)
        draw_line(tx + tw, hy, tx + tw, hy + hh, AE_BORDER)
        draw_hamburger_icon(tx + 7, hy + 9.5, AE_TEXT_DIM)
        draw_comp_icon(tx + 24, hy + hh * 0.5, AE_BLUE_BRIGHT if is_cur else AE_TEXT_DIM)
        draw_text(tx + 34, hy + 7.5, lbl, size=9, color=AE_TEXT if is_cur else AE_TEXT_DIM)
        state.register_widget(r, "BUTTON", action_id="SWITCH_COMP", scene_name=sc.name)
        tx += tw

    # '+' button to create a new Composition right from the tab bar!
    if tx + 24.0 <= hx + hw - rend_w - fps_pill_w - 10.0:
        _draw_button(state, tx + 4, hy + 3, 20, hh - 6, "+", size=10, action_id="NEW_COMP")

    # Authentic After Effects Live Frame Rate Indicator Pill (click to start/stop RAM Preview!)
    fps_x = hx + hw - rend_w - fps_pill_w - 6.0
    if fps_x >= tx + 6.0:
        fps_r = (fps_x, hy + 3.0, fps_pill_w, hh - 6.0)
        mode = fps_info["mode"]
        if mode == "CACHING":
            dot_col = AE_GREEN_OK
            txt_col = AE_GREEN_OK
            bg_col = (0.10, 0.20, 0.13, 0.95)
            brd_col = (0.24, 0.68, 0.38, 0.85)
        elif mode in ("RAM", "LIVE"):
            if fps_info["is_realtime"]:
                dot_col = AE_GREEN_OK
                txt_col = (0.86, 0.98, 0.89, 1.0)
                bg_col = (0.10, 0.22, 0.14, 0.95)
                brd_col = (0.24, 0.72, 0.40, 0.90)
            else:
                dot_col = AE_RED_PLAY
                txt_col = (1.0, 0.82, 0.82, 1.0)
                bg_col = (0.26, 0.09, 0.10, 0.95)
                brd_col = (0.88, 0.26, 0.28, 0.92)
        else:
            hov_fps = _in_rect(state.hover_x, state.hover_y, fps_r) and state.floating_menu is None
            dot_col = AE_GREEN_OK if c_stats["cached_in_work"] > 0 else AE_TEXT_DIM
            txt_col = AE_TEXT if (hov_fps or c_stats["cached_in_work"] > 0) else AE_TEXT_DIM
            bg_col = AE_BG_HOVER if hov_fps else (0.12, 0.13, 0.14, 0.95)
            brd_col = AE_GREEN_OK if c_stats["cached_in_work"] > 0 else AE_BORDER_SUB
        draw_rounded_rect(*fps_r, 3.5, bg_col)
        draw_rounded_rect_outline(*fps_r, 3.5, brd_col)
        draw_circle(fps_x + 8.0, hy + hh * 0.5, 2.8, dot_col, segments=10)
        draw_text(fps_x + 15.0, hy + 7.5, fps_txt, size=8, color=txt_col)
        state.register_widget(fps_r, "BUTTON", action_id="RAM_PREVIEW")

    if has_3d:
        draw_cube_icon(hx + hw - rend_w + 4, hy + hh * 0.5, True)
    draw_text(hx + hw - _measure_text_width(rend_txt, size=8) - 10, hy + 7.5, rend_txt, size=8, color=AE_CYAN_3D if has_3d else AE_TEXT_DIM)

    # Crisp border around viewer canvas
    cx, cy, cw, ch = rects.viewer
    draw_rect_outline(cx, cy, cw, ch, AE_BORDER)

    # Viewer Bottom Control Strip (Zoom | Res | Guides | Handles | Checker | Camera | Timecode | Panes)
    vx, vy, vw, vh = rects.viewer_bar
    draw_rect(vx, vy, vw, vh, AE_BG_PANEL)
    draw_line(vx, vy + vh, vx + vw, vy + vh, AE_BORDER)
    draw_line(vx, vy, vx + vw, vy, AE_BORDER)

    bx = vx + 6
    by = vy + 3
    bh = 20
    # 1. Magnification dropdown (live continuous AE 2025 % readout + Fit / presets menu)
    from . import gpu_viewer
    _rv3d = getattr(context, "region_data", None)
    zoom_lbl = f"{gpu_viewer.get_viewport_zoom_percent(_rv3d)}%" if (_rv3d is not None and hasattr(_rv3d, "view_camera_zoom")) else "Fit"
    _draw_button(state, bx, by, 52, bh, zoom_lbl, size=8, caret=True, action_id="OPEN_ZOOM_MENU", mx=bx, my=by + 110)
    bx += 56
    # 2. Resolution dropdown (Full / Half / Third / Quarter)
    rp = int(getattr(scene.render, "resolution_percentage", 100))
    res_lbl = {100: "Full", 50: "Half", 33: "Third", 25: "Quarter"}.get(rp, f"{rp}%")
    _draw_button(state, bx, by, 54, bh, res_lbl, size=8, caret=True, action_id="OPEN_RES_MENU", mx=bx, my=by + 110)
    bx += 58
    # 3. Guides, Handles, Transparency Checkerboard
    _draw_button(state, bx, by, 48, bh, "Guides", active=ml.show_safe_guides, size=8, action_id="TOGGLE_GUIDES")
    bx += 51
    _draw_button(state, bx, by, 52, bh, "Handles", active=ml.show_viewer_hud, size=8, action_id="TOGGLE_HANDLES")
    bx += 55
    _draw_button(
        state, bx, by, 24, bh, "",
        active=ml.show_transparency_grid,
        icon_fn=(lambda cx_, cy_, _col, _a=ml.show_transparency_grid: draw_checker_icon(cx_, cy_, _a)),
        action_id="TOGGLE_TRANSPARENCY",
    )
    bx += 28
    # 4. 3D View popup ('Active Cam' / '3D Orbit')
    if bx + 88 < vx + vw - 155:
        cam_lbl = "3D Orbit" if ml.viewer_orbit_mode else "Active Cam"
        _draw_button(state, bx, by, 84, bh, cam_lbl, active=ml.viewer_orbit_mode, accent=AE_CYAN_3D, size=8, caret=True, action_id="TOGGLE_ORBIT")
        bx += 88
    # 5. Live Blue Timecode (Ctrl+Click to toggle Timecode <-> Frames!)
    tc = format_time_display(scene)
    tc_rect = (bx, by, 72, bh)
    if _in_rect(state.hover_x, state.hover_y, tc_rect) and state.floating_menu is None:
        draw_rounded_rect(*tc_rect, 3.0, AE_BG_HOVER)
        draw_line(bx + 3, by + 1.5, bx + 69, by + 1.5, AE_BLUE_BRIGHT)
    draw_text(bx + 5, by + 5.5, tc, size=9, color=AE_BLUE_TEXT)
    state.register_widget(tc_rect, "BUTTON", action_id="TOGGLE_TIME_DISPLAY")

    # Right side: sleek vector pane visibility toggles (Left | Bottom Timeline | Right)
    rx = vx + vw - 6
    _draw_button(
        state, rx - 22, by, 22, bh, "",
        active=ml.show_right_dock,
        icon_fn=(lambda cx_, cy_, _c, _a=ml.show_right_dock: draw_dock_pane_icon(cx_, cy_, "RIGHT", _a)),
        action_id="TOGGLE_RIGHT_DOCK",
    )
    rx -= 25
    if ml.show_timeline_overlay:
        _draw_button(
            state, rx - 22, by, 22, bh, "",
            active=True,
            icon_fn=(lambda cx_, cy_, _c: draw_dock_pane_icon(cx_, cy_, "BOTTOM", True)),
            action_id="TOGGLE_TIMELINE",
        )
        rx -= 25
    else:
        _draw_button(state, rx - 82, by, 82, bh, "Show Timeline", active=True, accent=AE_BLUE, size=8, action_id="TOGGLE_TIMELINE")
        rx -= 85
    _draw_button(
        state, rx - 22, by, 22, bh, "",
        active=ml.show_left_dock,
        icon_fn=(lambda cx_, cy_, _c, _a=ml.show_left_dock: draw_dock_pane_icon(cx_, cy_, "LEFT", _a)),
        action_id="TOGGLE_LEFT_DOCK",
    )


# ---------------------------------------------------------------------------
# Event Handling for Studio Chrome, Scrubbers, Search Input & Popups
# ---------------------------------------------------------------------------

def open_blend_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    items = []
    for bm_id, label, _desc in BLEND_MODE_ITEMS:
        def _make_cb(bid=bm_id):
            def _cb():
                layer.blend_mode = bid
                effects_engine.rebuild_layer_material(scene, layer)
                state.set_status(f"{layer.name}: Blend Mode -> {bid}")
            return _cb
        items.append((label, layer.blend_mode == bm_id, _make_cb()))
    state.floating_menu = {"x": mx, "y": my, "w": 150, "items": items}


def open_matte_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    items = []
    for tm_id, label, _desc in TRACK_MATTE_ITEMS:
        def _make_cb(tid=tm_id):
            def _cb():
                layer.track_matte_type = tid
                effects_engine.rebuild_layer_material(scene, layer)
                state.set_status(f"{layer.name}: Track Matte -> {label}")
            return _cb
        items.append((label, layer.track_matte_type == tm_id, _make_cb()))
    state.floating_menu = {"x": mx, "y": my, "w": 155, "items": items}


def open_parent_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]

    def _set_parent(target_obj):
        def _cb():
            layer.parent_object = target_obj
            layer_manager.apply_layer_parenting(scene, layer)
            pname = target_obj.name if target_obj else "None"
            state.set_status(f"{layer.name}: Parent -> {pname}")
        return _cb

    items = [("None (Unparent)", layer.parent_object is None, _set_parent(None))]
    for obj in scene.objects:
        if obj == layer.object_ref or obj.name == layer_manager.RIG_2D_NAME or obj.name.startswith("ML_Char_"):
            continue
        items.append((obj.name.replace("ML_", ""), layer.parent_object == obj, _set_parent(obj)))
        if len(items) >= 18:
            break
    state.floating_menu = {"x": mx, "y": my, "w": 190, "items": items}


def open_shape_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    items = []
    for sk_id, label, _desc in SHAPE_KIND_ITEMS:
        def _make_cb(sid=sk_id):
            def _cb():
                layer.shape_kind = sid
                layer_manager.rebuild_layer_geometry(scene, layer)
            return _cb
        items.append((label, layer.shape_kind == sk_id, _make_cb()))
    state.floating_menu = {"x": mx, "y": my, "w": 165, "items": items}


def open_text_anim_preset_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    anim = layer.text_animator
    items = []
    for pid, label, _desc in TEXT_ANIMATOR_PRESET_ITEMS:
        if pid == "NONE":
            continue
        def _make_cb(p=pid, lbl=label):
            def _cb():
                from . import text_animators
                anim.enabled = True
                anim.preset = p
                text_animators.rebuild_text_animator(scene, layer)
                text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
                state.set_status(f"Text Animator -> {lbl}")
            return _cb
        items.append((label, anim.preset == pid, _make_cb()))
    state.floating_menu = {"x": max(10, mx - 20), "y": my, "w": 175, "items": items}


def open_text_anim_ease_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    anim = layer.text_animator
    items = []
    for eid, label, _desc in EASE_TYPE_ITEMS:
        def _make_cb(e=eid, lbl=label):
            def _cb():
                from . import text_animators
                anim.ease_type = e
                text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
                state.set_status(f"Text Animator Ease -> {lbl}")
            return _cb
        items.append((label, anim.ease_type == eid, _make_cb()))
    state.floating_menu = {"x": max(10, mx - 40), "y": my, "w": 165, "items": items}


def open_font_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    """Open floating Font Picker (Browse .ttf/.otf + Blender Bfont + loaded & OS system fonts)."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    cur_name = layer_manager.get_layer_font_display_name(layer).lower()

    def _browse():
        try:
            bpy.ops.motion_layers.load_font("INVOKE_DEFAULT", layer_index=layer_index, font_slot="REGULAR")
        except Exception as exc:
            state.set_status(f"Load Font: {exc}")

    items = [("Browse Font File (.ttf/.otf)...", False, _browse)]
    avail = layer_manager.list_available_fonts()
    # Keep floating menu compact & readable on screen (built-in + loaded + first 16 OS fonts)
    for label, font_ref in avail[:18]:
        is_cur = (
            (not font_ref and not getattr(layer, "font_path", "") and "bfont" in cur_name)
            or (bool(font_ref) and font_ref == getattr(layer, "font_path", ""))
            or (label.lower() == cur_name)
        )
        def _make_cb(ref=font_ref):
            def _cb():
                msg = layer_manager.apply_font_to_layer(scene, layer, ref, slot="REGULAR")
                state.set_status(msg)
            return _cb
        items.append((label[:28], is_cur, _make_cb()))

    state.floating_menu = {"x": max(10.0, mx - 30.0), "y": my, "w": 220, "items": items}


def open_text_align_y_menu(scene, layer_index: int, mx: float, my: float, state: StudioUIState):
    """Open Blender native Vertical Text Alignment menu (Top / Top Baseline / Center / Bottom Baseline / Bottom)."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return
    layer = ml.layers[layer_index]
    cur = str(getattr(layer, "text_align_y", "CENTER"))
    opts = (
        ("TOP", "Top"),
        ("TOP_BASELINE", "Top Baseline"),
        ("CENTER", "Center"),
        ("BOTTOM_BASELINE", "Bottom Baseline"),
        ("BOTTOM", "Bottom"),
    )
    items = []
    for aid, albl in opts:
        def _make_cb(a=aid, lbl=albl):
            def _cb():
                layer.text_align_y = a
                layer_manager.rebuild_layer_geometry(scene, layer)
                state.set_status(f"Vertical Align -> {lbl}")
            return _cb
        items.append((albl, cur == aid, _make_cb()))
    state.floating_menu = {"x": max(10.0, mx - 40.0), "y": my, "w": 155, "items": items}


def reset_layer_transform(scene, layer_index: int) -> bool:
    """Reset a layer's Anchor Point, Position, Scale, Rotation, and Opacity to clean AE defaults."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    layer.anchor_point = (0.0, 0.0, 0.0)
    layer.position = (0.0, 0.0, 0.0)
    layer.scale = (100.0, 100.0, 100.0)
    layer.rotation = (0.0, 0.0, 0.0)
    layer.opacity = 100.0
    layer_manager.sync_layer_transform_to_object(scene, layer)
    effects_engine.rebuild_layer_material(scene, layer)
    return True


def reset_effect_params(scene, layer_index: int, effect_index: int) -> bool:
    """Reset an effect's parameters to After Effects defaults."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if not (0 <= effect_index < len(layer.effects)):
        return False
    eff = layer.effects[effect_index]
    from . import properties
    properties.apply_effect_defaults(eff)
    effects_engine.rebuild_layer_material(scene, layer)
    return True


def align_layer_to_comp(scene, layer_index: int, align_mode: str) -> bool:
    """Align the active layer cleanly to the Composition camera frustum edges or center."""
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    cam = layer_manager.get_comp_camera(scene)
    fw, fh = layer_manager.compute_frustum_dimensions(
        cam, ml.comp_plane_distance, scene.render.resolution_x, scene.render.resolution_y
    )
    half_w = fw * 0.42
    half_h = fh * 0.42
    px, py, pz = layer.position[0], layer.position[1], layer.position[2]
    if align_mode == "LEFT":
        px = -half_w
    elif align_mode == "HCENTER":
        px = 0.0
    elif align_mode == "RIGHT":
        px = half_w
    elif align_mode == "TOP":
        py = half_h
    elif align_mode == "VCENTER":
        py = 0.0
    elif align_mode == "BOTTOM":
        py = -half_h
    layer.position = (px, py, pz)
    layer_manager.sync_layer_transform_to_object(scene, layer)
    return True


def apply_ae_workspace(scene, ws_id: str, state: StudioUIState) -> None:
    """Switch between After Effects workspace presets (Default / Effects / Animation / Text)."""
    ml = scene.motion_layers
    ml.active_workspace = ws_id
    ml.show_left_dock = True
    ml.show_right_dock = True
    ml.show_timeline_overlay = True
    if ws_id == "DEFAULT":
        ml.left_dock_tab = "EXAMPLES"
        ml.right_panel_info_open = False
        ml.right_panel_preview_open = True
        ml.right_panel_align_open = False
        ml.right_panel_char_open = False
        ml.right_panel_fx_open = True
        ml.timeline_height_ratio = 0.35
    elif ws_id == "EFFECTS":
        ml.left_dock_tab = "EFFECTS"
        ml.right_panel_info_open = False
        ml.right_panel_preview_open = False
        ml.right_panel_align_open = False
        ml.right_panel_char_open = False
        ml.right_panel_fx_open = True
        ml.timeline_height_ratio = 0.30
    elif ws_id == "ANIMATION":
        ml.left_dock_tab = "PROPERTIES"
        ml.right_panel_info_open = True
        ml.right_panel_preview_open = True
        ml.right_panel_align_open = True
        ml.right_panel_char_open = False
        ml.right_panel_fx_open = False
        ml.timeline_height_ratio = 0.45
    elif ws_id == "TEXT":
        ml.left_dock_tab = "PROPERTIES"
        ml.right_panel_info_open = False
        ml.right_panel_preview_open = False
        ml.right_panel_align_open = True
        ml.right_panel_char_open = True
        ml.right_panel_fx_open = True
        ml.timeline_height_ratio = 0.32
    panel_layout.save_layout(scene, panel_layout.make_workspace_layout(ws_id))
    state.frame_scrolls.clear()
    from . import gpu_viewer
    gpu_viewer.request_camera_fit(4)
    state.set_status(f"Workspace: {ws_id.title()}")


def open_panel_menu(scene, frame_id: str, panel_id: str, mx: float, my: float, state: StudioUIState):
    """Open authentic After Effects panel hamburger / right-click menu (Separate, Move Region, Close, Reset)."""
    from . import gpu_viewer
    layout = panel_layout.load_layout(scene)
    cur_reg, cur_fr = panel_layout.find_frame(layout, frame_id)
    p_lbl = panel_layout.PANEL_SPECS.get(panel_id, {}).get("label", panel_id)
    has_siblings = cur_fr is not None and len(cur_fr.get("tabs", ())) > 1

    def _apply(new_layout, msg: str):
        panel_layout.save_layout(scene, new_layout)
        gpu_viewer.request_camera_fit(3)
        state.set_status(msg)

    items = []
    if has_siblings:
        items.append((
            f"Separate '{p_lbl}' Below",
            False,
            lambda: _apply(panel_layout.separate_panel(panel_layout.load_layout(scene), panel_id, "BOTTOM"), f"Separated '{p_lbl}' below"),
        ))
        items.append((
            f"Separate '{p_lbl}' Right",
            False,
            lambda: _apply(panel_layout.separate_panel(panel_layout.load_layout(scene), panel_id, "RIGHT"), f"Separated '{p_lbl}' right"),
        ))
    items.append((
        "Move to Left Region",
        cur_reg == "left",
        lambda: _apply(panel_layout.move_panel_to_region(panel_layout.load_layout(scene), panel_id, "left", side="BOTTOM"), f"Moved '{p_lbl}' -> Left Region"),
    ))
    items.append((
        "Move to Right Region",
        cur_reg == "right",
        lambda: _apply(panel_layout.move_panel_to_region(panel_layout.load_layout(scene), panel_id, "right", side="BOTTOM"), f"Moved '{p_lbl}' -> Right Region"),
    ))
    items.append((
        "Move to Bottom Region",
        cur_reg == "bottom",
        lambda: _apply(panel_layout.move_panel_to_region(panel_layout.load_layout(scene), panel_id, "bottom", side="RIGHT"), f"Moved '{p_lbl}' -> Bottom Region"),
    ))
    items.append((
        f"Close Panel '{p_lbl}'",
        False,
        lambda: _apply(panel_layout.close_panel(panel_layout.load_layout(scene), panel_id), f"Closed '{p_lbl}' (reopen in Window menu)"),
    ))
    items.append((
        "Reset Workspace Layout",
        False,
        lambda: apply_ae_workspace(scene, getattr(scene.motion_layers, "active_workspace", "DEFAULT"), state),
    ))
    state.floating_menu = {"x": max(6.0, mx), "y": max(140.0, my), "w": 210, "items": items}


def open_project_item_menu(context, scene, target: dict, mx: float, my: float, state: StudioUIState):
    """Open After Effects-style Project Panel context menu (New Folder, Open/Collapse, Rename, Move, Delete)."""
    tree = project_folders.load_tree(scene)
    kind = target.get("item_kind", "BG")
    items = []

    def _new_fld(parent_id=""):
        def _cb():
            fld, msg = project_folders.create_folder(scene, parent_id=parent_id)
            state.selected_project_folder = fld["id"]
            state.set_status(msg)
        return _cb

    if kind == "FOLDER":
        fid = target.get("folder_id", "")
        fld = project_folders.get_folder(tree, fid)
        if fld is None:
            return
        is_open = bool(fld.get("expanded", True))
        items.append((
            f"{'Collapse' if is_open else 'Open'} Folder '{fld['name'][:14]}'",
            False,
            lambda: state.set_status(f"{'Opened' if project_folders.toggle_folder_expanded(scene, fid, False) else 'Collapsed'} '{fld['name']}'"),
        ))
        items.append(("New Subfolder Inside", False, _new_fld(fid)))
        items.append((
            "Rename Folder...",
            False,
            lambda: bpy.ops.motion_layers.project_folder_rename("INVOKE_DEFAULT", folder_id=fid),
        ))
        if fld["parent"]:
            items.append((
                "Move to Project Root",
                False,
                lambda: state.set_status(project_folders.move_folder(scene, fid, "")[1]),
            ))
        for other in tree["folders"]:
            oid = other["id"]
            if oid == fid or oid == fld["parent"] or project_folders.is_descendant(tree, oid, fid):
                continue
            items.append((
                f"Move into '{other['name'][:16]}'",
                False,
                lambda dst_id=oid: state.set_status(project_folders.move_folder(scene, fid, dst_id)[1]),
            ))
        def _del_fld():
            _ok, msg = project_folders.delete_folder(scene, fid)
            if state.selected_project_folder == fid:
                state.selected_project_folder = ""
            state.set_status(msg)
        items.append((f"Delete Folder '{fld['name'][:14]}'", False, _del_fld))
    elif kind == "BUILTIN":
        bkey = target.get("folder_id", "")
        is_open = project_folders.is_builtin_expanded(tree, bkey)
        blbl = bkey.title()
        items.append((
            f"{'Collapse' if is_open else 'Open'} '{blbl}'",
            False,
            lambda: state.set_status(f"{'Opened' if project_folders.toggle_folder_expanded(scene, bkey, True) else 'Collapsed'} '{blbl}'"),
        ))
        items.append(("New Folder", False, _new_fld("")))
    elif kind in ("COMP", "LAYER"):
        is_comp = (kind == "COMP")
        cur_fid = tree["comp_folders"].get(target.get("scene_name", ""), "") if is_comp else tree["layer_folders"].get(target.get("layer_uid", ""), "")

        def _move_item(dst_fid: str):
            def _cb():
                if is_comp:
                    _ok, msg = project_folders.move_comp_to_folder(scene, target["scene_name"], dst_fid)
                else:
                    _ok, msg = project_folders.move_layer_to_folder(scene, target.get("layer_uid", ""), dst_fid)
                state.set_status(msg)
            return _cb

        if cur_fid:
            items.append(("Move to Project Root", False, _move_item("")))
        for fld in tree["folders"]:
            if fld["id"] == cur_fid:
                continue
            items.append((f"Move to '{fld['name'][:18]}'", False, _move_item(fld["id"])))

        def _new_and_move():
            fld, _m = project_folders.create_folder(scene, parent_id="")
            state.selected_project_folder = fld["id"]
            _move_item(fld["id"])()
        items.append(("New Folder & Move Here", False, _new_and_move))
    else:  # BG
        items.append(("New Folder", False, _new_fld(state.selected_project_folder)))
        items.append(("New Composition (Ctrl+N)", False, lambda: _dispatch_button(context, scene, {"action_id": "NEW_COMP"}, state)))

    items.append(("Expand All Folders", False, lambda: (project_folders.set_all_folders_expanded(scene, True), state.set_status("Expanded all Project folders"))))
    items.append(("Collapse All Folders", False, lambda: (project_folders.set_all_folders_expanded(scene, False), state.set_status("Collapsed all Project folders"))))
    state.floating_menu = {"x": max(6.0, mx), "y": max(140.0, my), "w": 215, "items": items}


def open_zoom_menu(context, mx: float, my: float, state: StudioUIState):
    from . import gpu_viewer, workspace_ui

    def _set_zoom(zval, fit=False):
        def _cb():
            context.scene.motion_layers.viewer_orbit_mode = False
            workspace_ui.sync_viewer_camera_mode(context)
            if fit:
                gpu_viewer.request_camera_fit(4)
                state.set_status("Viewer: Fit Composition")
            else:
                win = workspace_ui._get_active_window(context)
                if win and win.screen:
                    _, _, _, rv3d = workspace_ui._find_main_view3d(win.screen)
                    if rv3d and hasattr(rv3d, "view_camera_zoom"):
                        rv3d.view_camera_zoom = zval
                state.set_status("Viewer Zoom Updated")
        return _cb

    items = [
        ("Fit to Viewer", False, _set_zoom(0.0, fit=True)),
        ("50%", False, _set_zoom(-22.0)),
        ("100%", False, _set_zoom(0.0)),
        ("200%", False, _set_zoom(45.0)),
    ]
    state.floating_menu = {"x": mx, "y": my, "w": 130, "items": items}


def open_res_menu(scene, mx: float, my: float, state: StudioUIState):
    cur = int(getattr(scene.render, "resolution_percentage", 100))

    def _set_res(pct, lbl):
        def _cb():
            scene.render.resolution_percentage = pct
            from . import ram_cache
            ram_cache.clear_scene_cache(scene.name)
            state.set_status(f"Preview Resolution -> {lbl} ({pct}%) — RAM cache cleared")
        return _cb

    items = [
        ("Full (100%)", cur == 100, _set_res(100, "Full")),
        ("Half (50%)", cur == 50, _set_res(50, "Half")),
        ("Third (33%)", cur == 33, _set_res(33, "Third")),
        ("Quarter (25%)", cur == 25, _set_res(25, "Quarter")),
    ]
    state.floating_menu = {"x": mx, "y": my, "w": 135, "items": items}


def open_color_depth_menu(scene, mx: float, my: float, state: StudioUIState):
    """Open the After Effects-style Project Color Depth selector (8 / 16 / 32 bpc)."""
    cur = exporter.get_project_bpc(scene)

    def _set_bpc(depth_str: str):
        def _cb():
            msg = exporter.apply_project_color_depth(scene, depth_str, sync_all_comps=True)
            state.set_status(msg)
        return _cb

    items = [
        ("8 bpc — Integer (PNG / Video)", cur == "8", _set_bpc("8")),
        ("16 bpc — High Precision (16-bit)", cur == "16", _set_bpc("16")),
        ("32 bpc — Float HDR (OpenEXR)", cur == "32", _set_bpc("32")),
    ]
    menu_w = 228
    menu_h = len(items) * 23 + 8
    # Open cleanly upward above the Project footer button while keeping x inside panel bounds
    open_x = max(8.0, mx - 90.0)
    open_y = my + menu_h + 4.0
    state.floating_menu = {"x": open_x, "y": open_y, "w": menu_w, "items": items}


def open_top_menu(context, menu_id: str, mx: float, my: float, state: StudioUIState):
    """Open real working Adobe After Effects top menu dropdowns."""
    scene = context.scene
    ml = scene.motion_layers
    from . import gpu_viewer, workspace_ui

    def _add(lt):
        def _cb():
            if lt in ("IMAGE", "VIDEO"):
                bpy.ops.motion_layers.add_media_layer("INVOKE_DEFAULT", layer_type=lt)
            else:
                l = layer_manager.create_layer(scene, lt)
                state.set_status(f"New {l.layer_type.title()}: '{l.name}'")
        return _cb

    def _set_comp_res(rx_p, ry_p, fps_p, lbl):
        def _cb():
            scene.render.resolution_x = rx_p
            scene.render.resolution_y = ry_p
            scene.render.fps = fps_p
            gpu_viewer.request_camera_fit(4)
            state.set_status(f"Comp Settings -> {lbl}")
        return _cb

    def _open_render_settings():
        try:
            bpy.ops.motion_layers.blender_render_settings("INVOKE_DEFAULT")
        except Exception as exc:
            state.set_status(f"Render Settings: {exc}")

    def _set_bpc_cb(depth_str: str):
        return lambda: state.set_status(exporter.apply_project_color_depth(scene, depth_str, sync_all_comps=True))

    cur_bpc = exporter.get_project_bpc(scene)
    items = []
    mw = 235
    if menu_id == "FILE":
        items = [
            ("Save as Motion Template", False, lambda: state.set_status(templates.save_current_as_template(scene)[1])),
            ("Blender Render & Output Settings...", False, _open_render_settings),
            ("Project Depth: 8 bpc (Integer)", cur_bpc == "8", _set_bpc_cb("8")),
            ("Project Depth: 16 bpc (High Precision)", cur_bpc == "16", _set_bpc_cb("16")),
            ("Project Depth: 32 bpc (Float / EXR)", cur_bpc == "32", _set_bpc_cb("32")),
            ("Render Current Frame (F12)", False, lambda: state.set_status(exporter.render_composition(scene, mode="FRAME", interactive=True)[1])),
            ("Render Animation (Ctrl+F12)", False, lambda: state.set_status(exporter.render_composition(scene, mode="ANIMATION", interactive=True)[1])),
            ("Import After Effects (.aep / .aepx)...", False, lambda: bpy.ops.motion_layers.import_aep("INVOKE_DEFAULT")),
            ("Import SVG Vector Logo (.svg)...", False, lambda: bpy.ops.motion_layers.import_svg("INVOKE_DEFAULT")),
            ("Export After Effects (.aep / .aepx / .jsx)...", False, lambda: bpy.ops.motion_layers.export_aep("INVOKE_DEFAULT")),
            ("Import Image Layer...", False, _add("IMAGE")),
            ("Import Video Layer...", False, _add("VIDEO")),
            ("Return to Blender", False, lambda: workspace_ui.exit_motion_studio(context)),
        ]
    elif menu_id == "EDIT":
        items = [
            ("Undo (Ctrl+Z)", False, lambda: workspace_ui.request_safe_undo(redo=False)),
            ("Redo (Ctrl+Shift+Z)", False, lambda: workspace_ui.request_safe_undo(redo=True)),
            ("Duplicate Layer (Ctrl+D)", False, lambda: layer_manager.duplicate_layer(scene, ml.active_layer_index)),
            ("Split Layer (Ctrl+Shift+D)", False, lambda: layer_manager.split_layer_at_frame(scene, ml.active_layer_index)),
            ("Delete Layer (Del)", False, lambda: layer_manager.delete_layer(scene, ml.active_layer_index)),
            ("Reset Active Transform", False, lambda: reset_layer_transform(scene, ml.active_layer_index)),
        ]
    elif menu_id == "COMP":
        items = [
            ("New Composition (Ctrl+N)", False, lambda: _dispatch_button(context, scene, {"action_id": "NEW_COMP"}, state)),
            ("Composition Settings... (Ctrl+K)", False, lambda: bpy.ops.motion_layers.comp_settings("INVOKE_DEFAULT")),
            ("Add to Render Queue (Ctrl+M)", False, lambda: state.set_status(exporter.add_comp_to_render_queue(scene, open_queue=True)[1])),
            ("Blender Render & Output Settings...", False, _open_render_settings),
            ("Pre-Compose Active Layer (Ctrl+Shift+C)", False, lambda: _dispatch_button(context, scene, {"action_id": "PRECOMPOSE_LAYER"}, state)),
            ("Delete Current Composition", False, lambda: _dispatch_button(context, scene, {"action_id": "DELETE_COMP"}, state)),
            ("1920x1080 HD · 30fps", scene.render.resolution_x == 1920 and scene.render.resolution_y == 1080, _set_comp_res(1920, 1080, 30, "1080p 30fps")),
            ("3840x2160 4K · 30fps", scene.render.resolution_x == 3840, _set_comp_res(3840, 2160, 30, "4K 30fps")),
            ("1080x1920 Vertical · 30fps", scene.render.resolution_x == 1080 and scene.render.resolution_y == 1920, _set_comp_res(1080, 1920, 30, "Vertical 9:16")),
            ("1080x1080 Square · 30fps", scene.render.resolution_x == 1080 and scene.render.resolution_y == 1080, _set_comp_res(1080, 1080, 30, "Square 1:1")),
            ("1920x1080 HD · 60fps", scene.render.fps == 60, _set_comp_res(1920, 1080, 60, "1080p 60fps")),
            ("Fit Composition to Viewer", False, lambda: gpu_viewer.request_camera_fit(4)),
            ("Render Current Frame (F12)", False, lambda: state.set_status(exporter.render_composition(scene, mode="FRAME", interactive=True)[1])),
            ("Render Animation (Ctrl+F12)", False, lambda: state.set_status(exporter.render_composition(scene, mode="ANIMATION", interactive=True)[1])),
        ]
    elif menu_id == "LAYER":
        items = [
            ("New Text (Ctrl+Alt+Shift+T)", False, _add("TEXT")),
            ("New Shape Layer", False, _add("SHAPE")),
            ("New Solid (Ctrl+Y)", False, _add("SOLID")),
            ("New Paint / Grease Pencil Layer (B)", False, _add("GREASE_PENCIL")),
            ("New Image Layer...", False, _add("IMAGE")),
            ("New Video Layer...", False, _add("VIDEO")),
            ("Import SVG Vector Logo (.svg)...", False, lambda: bpy.ops.motion_layers.import_svg("INVOKE_DEFAULT")),
            ("New Null Object", False, _add("NULL")),
            ("New Adjustment Layer (Ctrl+Alt+Y)", False, _add("ADJUSTMENT")),
            ("New Reflective Floor", False, _add("REFLECTIVE_FLOOR")),
            ("Mask > New Rectangle Mask", False, lambda: _dispatch_button(context, scene, {"action_id": "ADD_MASK", "shape_type": "RECT"}, state)),
            ("Mask > New Ellipse Mask", False, lambda: _dispatch_button(context, scene, {"action_id": "ADD_MASK", "shape_type": "ELLIPSE"}, state)),
            ("Mask > New Star Mask", False, lambda: _dispatch_button(context, scene, {"action_id": "ADD_MASK", "shape_type": "STAR"}, state)),
            ("Mask > New Freeform Path Mask", False, lambda: _dispatch_button(context, scene, {"action_id": "ADD_MASK", "shape_type": "CUSTOM"}, state)),
            ("Pre-Compose Layer (Ctrl+Shift+C)", False, lambda: _dispatch_button(context, scene, {"action_id": "PRECOMPOSE_LAYER"}, state)),
            ("Center Layer in Comp", False, lambda: (align_layer_to_comp(scene, ml.active_layer_index, "HCENTER"), align_layer_to_comp(scene, ml.active_layer_index, "VCENTER"))),
            ("Reset Transform", False, lambda: reset_layer_transform(scene, ml.active_layer_index)),
        ]
    elif menu_id == "TIMELINE_CTX":
        def _del_selected():
            from . import gpu_timeline
            sel_l = sorted(gpu_timeline.get_selected_layers(), reverse=True)
            if len(sel_l) > 1:
                cnt = 0
                for li in sel_l:
                    if 0 <= li < len(ml.layers) and layer_manager.delete_layer(scene, li):
                        cnt += 1
                gpu_timeline.clear_timeline_selection()
                state.set_status(f"Deleted {cnt} layers")
            elif 0 <= ml.active_layer_index < len(ml.layers):
                lname = ml.layers[ml.active_layer_index].name
                if layer_manager.delete_layer(scene, ml.active_layer_index):
                    gpu_timeline.clear_timeline_selection()
                    state.set_status(f"Deleted layer '{lname}'")

        items = [
            ("New > Text Layer (Ctrl+Alt+Shift+T)", False, _add("TEXT")),
            ("New > Shape Layer", False, _add("SHAPE")),
            ("New > Solid (Ctrl+Y)", False, _add("SOLID")),
            ("New > Paint / Grease Pencil Layer (B)", False, _add("GREASE_PENCIL")),
            ("New > Adjustment Layer (Ctrl+Alt+Y)", False, _add("ADJUSTMENT")),
            ("New > Null Object", False, _add("NULL")),
            ("New > Image Layer...", False, _add("IMAGE")),
            ("New > Video Layer...", False, _add("VIDEO")),
            ("New > Import SVG Vector Logo (.svg)...", False, lambda: bpy.ops.motion_layers.import_svg("INVOKE_DEFAULT")),
            ("New > Reflective Floor", False, _add("REFLECTIVE_FLOOR")),
        ]
        if 0 <= ml.active_layer_index < len(ml.layers):
            items.extend([
                ("Duplicate Layer (Ctrl+D)", False, lambda: layer_manager.duplicate_layer(scene, ml.active_layer_index)),
                ("Split Layer at Playhead (Ctrl+Shift+D)", False, lambda: layer_manager.split_layer_at_frame(scene, ml.active_layer_index)),
                ("Pre-Compose Layer (Ctrl+Shift+C)", False, lambda: _dispatch_button(context, scene, {"action_id": "PRECOMPOSE_LAYER"}, state)),
                ("Delete Selected Layer(s) (Del)", False, _del_selected),
            ])
    elif menu_id == "EFFECT":
        def _add_fx(eid):
            def _cb():
                _dispatch_button(context, scene, {"action_id": "ADD_EFFECT", "effect_type": eid}, state)
            return _cb
        for eid, lbl in (
            ("GLOW", "Stylize > Glow"),
            ("NEON_GLOW", "Stylize > Neon Glow"),
            ("GAUSSIAN_BLUR", "Blur > Gaussian Blur"),
            ("RGB_SPLIT", "Glitch > RGB Split"),
            ("GRADIENT_RAMP", "Generate > Gradient Ramp"),
            ("NOISE_PLASMA", "Generate > Noise Plasma"),
            ("DROP_SHADOW", "Perspective > Drop Shadow"),
            ("VIGNETTE", "Color > Vignette"),
            ("FILM_GRAIN", "Noise > Film Grain"),
        ):
            items.append((lbl, False, _add_fx(eid)))
    elif menu_id == "ANIM":
        def _ap(pid):
            def _cb():
                _dispatch_button(context, scene, {"action_id": "APPLY_PRESET", "preset_id": pid}, state)
            return _cb
        items = [
            ("Easy Ease Keyframes (F9)", False, lambda: state.set_status(f"Easy Eased {animation.apply_easy_ease(scene, ml.active_layer_index)} keyframe(s)")),
            ("Reveal All Transform", False, lambda: bpy.ops.motion_layers.reveal_property(prop_key="ALL")),
            ("Reveal Animated (U)", False, lambda: bpy.ops.motion_layers.reveal_property(prop_key="U")),
            ("Preset: Fade In", False, _ap("FADE_IN")),
            ("Preset: Slide Up", False, _ap("SLIDE_UP")),
            ("Preset: Pop In", False, _ap("POP_IN")),
            ("Preset: Spin In", False, _ap("SPIN_IN")),
            ("Preset: Glitch Flicker", False, _ap("GLITCH_IN")),
        ]
    elif menu_id == "VIEW":
        items = [
            ("Fit Comp to Viewer", False, lambda: gpu_viewer.request_camera_fit(4)),
            ("Show Title/Action Safe Guides", ml.show_safe_guides, lambda: setattr(ml, "show_safe_guides", not ml.show_safe_guides)),
            ("Show Layer Controls / Handles", ml.show_viewer_hud, lambda: setattr(ml, "show_viewer_hud", not ml.show_viewer_hud)),
            ("Toggle Transparency Grid", ml.show_transparency_grid, lambda: _dispatch_button(context, scene, {"action_id": "TOGGLE_TRANSPARENCY"}, state)),
            ("Toggle 3D Orbit Preview", ml.viewer_orbit_mode, lambda: _dispatch_button(context, scene, {"action_id": "TOGGLE_ORBIT"}, state)),
        ]
    elif menu_id == "WINDOW":
        cur_layout = panel_layout.load_layout(scene)

        def _toggle_panel(pid):
            def _cb():
                lay = panel_layout.load_layout(scene)
                reg, fr = panel_layout.find_panel(lay, pid)
                plbl = panel_layout.PANEL_SPECS[pid]["label"]
                if fr is not None and fr.get("active") == pid:
                    panel_layout.save_layout(scene, panel_layout.close_panel(lay, pid))
                    state.set_status(f"Closed panel '{plbl}'")
                else:
                    panel_layout.save_layout(scene, panel_layout.open_or_focus_panel(lay, pid))
                    state.set_status(f"Opened panel '{plbl}'")
                gpu_viewer.request_camera_fit(3)
            return _cb

        items = [
            ("Workspace: Default", ml.active_workspace == "DEFAULT", lambda: apply_ae_workspace(scene, "DEFAULT", state)),
            ("Workspace: Effects", ml.active_workspace == "EFFECTS", lambda: apply_ae_workspace(scene, "EFFECTS", state)),
            ("Workspace: Animation", ml.active_workspace == "ANIMATION", lambda: apply_ae_workspace(scene, "ANIMATION", state)),
            ("Workspace: Text", ml.active_workspace == "TEXT", lambda: apply_ae_workspace(scene, "TEXT", state)),
            ("Reset Workspace Layout", False, lambda: apply_ae_workspace(scene, ml.active_workspace, state)),
        ]
        for pid in panel_layout.PANEL_ORDER:
            plbl = panel_layout.PANEL_SPECS[pid]["label"]
            items.append((f"Panel: {plbl}", panel_layout.is_panel_open(cur_layout, pid), _toggle_panel(pid)))
    else:  # HELP
        items = [
            ("After Effects Keyboard Shortcuts", False, lambda: bpy.ops.motion_layers.show_shortcuts("INVOKE_DEFAULT")),
        ]

    state.floating_menu = {"x": mx, "y": my, "w": mw, "items": items}


_KEY_TO_CHAR = {
    "ZERO": "0", "ONE": "1", "TWO": "2", "THREE": "3", "FOUR": "4",
    "FIVE": "5", "SIX": "6", "SEVEN": "7", "EIGHT": "8", "NINE": "9",
    "NUMPAD_0": "0", "NUMPAD_1": "1", "NUMPAD_2": "2", "NUMPAD_3": "3", "NUMPAD_4": "4",
    "NUMPAD_5": "5", "NUMPAD_6": "6", "NUMPAD_7": "7", "NUMPAD_8": "8", "NUMPAD_9": "9",
    "MINUS": "-", "NUMPAD_MINUS": "-",
    "PERIOD": ".", "NUMPAD_PERIOD": ".",
    "PLUS": "+", "NUMPAD_PLUS": "+",
    "NUMPAD_ASTERIX": "*", "SLASH": "/", "NUMPAD_SLASH": "/",
}

_NON_KEY_EVENTS = {
    "NONE", "MOUSEMOVE", "INBETWEEN_MOUSEMOVE",
    "LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE",
    "BUTTON4MOUSE", "BUTTON5MOUSE", "BUTTON6MOUSE", "BUTTON7MOUSE",
    "WHEELUPMOUSE", "WHEELDOWNMOUSE", "WHEELINMOUSE", "WHEELOUTMOUSE",
    "TIMER", "TIMER0", "TIMER1", "TIMER2", "TIMER_REPORT",
    "WINDOW_DEACTIVATE", "NDOF_MOTION",
}

_MODIFIER_EVENTS = {
    "LEFT_SHIFT", "RIGHT_SHIFT", "LEFT_CTRL", "RIGHT_CTRL",
    "LEFT_ALT", "RIGHT_ALT", "OSKEY",
}


def _eval_ast_num(node) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_num(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        v = _eval_ast_num(node.operand)
        if isinstance(node.op, ast.UAdd):
            return +v
        if isinstance(node.op, ast.USub):
            return -v
    if isinstance(node, ast.BinOp):
        l = _eval_ast_num(node.left)
        r = _eval_ast_num(node.right)
        if isinstance(node.op, ast.Add):
            return l + r
        if isinstance(node.op, ast.Sub):
            return l - r
        if isinstance(node.op, ast.Mult):
            return l * r
        if isinstance(node.op, ast.Div) and abs(r) > 1e-12:
            return l / r
    raise ValueError("Unsupported expression")


def _parse_numeric_expr(text: str) -> float | None:
    s = text.strip().rstrip("%\u00b0").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        tree = ast.parse(s, mode="eval")
        return float(_eval_ast_num(tree))
    except Exception:
        return None


def _read_target_value(scene, spec: dict) -> tuple[float, tuple | None]:
    """Read live scalar (and optional full vector tuple) for a scrub/edit spec."""
    ml = scene.motion_layers
    attr = spec["prop_name"]
    tk = spec.get("target_kind", "LAYER")
    if tk == "SCENE":
        return float(getattr(ml, attr, spec.get("orig_val", 0.0))), None
    li = spec.get("layer_index", -1)
    if not (0 <= li < len(ml.layers)):
        return float(spec.get("orig_val", 0.0)), None
    layer = ml.layers[li]
    if tk == "EFFECT":
        ei = spec.get("effect_index", -1)
        if 0 <= ei < len(layer.effects):
            return float(getattr(layer.effects[ei], attr)), None
        return float(spec.get("orig_val", 0.0)), None
    if tk == "MASK":
        mi = spec.get("effect_index", -1)
        if 0 <= mi < len(layer.masks):
            raw_m = getattr(layer.masks[mi], attr)
            vi_m = spec.get("vec_index", -1)
            if vi_m >= 0 and hasattr(raw_m, "__len__"):
                vec_m = tuple(float(v) for v in raw_m)
                return float(vec_m[vi_m]), vec_m
            return float(raw_m), None
        return float(spec.get("orig_val", 0.0)), None
    if tk == "TEXT_ANIM":
        return float(getattr(layer.text_animator, attr)), None

    vi = spec.get("vec_index", -1)
    raw = getattr(layer, attr)
    if vi >= 0 and hasattr(raw, "__len__"):
        vec = tuple(float(v) for v in raw)
        return float(vec[vi]), vec
    return float(raw), None


def _auto_keyframe_spec(scene, spec: dict) -> None:
    """If the edited Layer, Effect, Mask, or Text Animator property has keyframes, auto-insert a key at current frame."""
    li = spec.get("layer_index", -1)
    pn = spec.get("prop_name", "")
    if li < 0 or not pn:
        return
    tk = spec.get("target_kind", "LAYER")
    if tk == "EFFECT":
        ei = spec.get("effect_index", -1)
        if ei < 0:
            return
        subpath = animation.effect_prop_subpath(ei, pn)
    elif tk == "MASK":
        mi = spec.get("effect_index", -1)
        if mi < 0:
            return
        subpath = animation.mask_prop_subpath(mi, pn)
    elif tk == "TEXT_ANIM":
        subpath = animation.text_anim_prop_subpath(pn)
    else:
        subpath = pn
    if animation.has_property_keyframes(scene, li, subpath):
        animation.insert_layer_keyframe(scene, li, subpath, scene.frame_current)


def _format_edit_number(val: float) -> str:
    if abs(val) < 1e-6:
        return "0"
    s = f"{val:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def start_num_edit(scene, state: StudioUIState, spec: dict) -> None:
    """Open inline click-to-type numeric editing on the exact field in spec."""
    val, vec = _read_target_value(scene, spec)
    state.search_focused = False
    state.num_edit = {
        "target_kind": spec.get("target_kind", "LAYER"),
        "layer_index": spec.get("layer_index", -1),
        "effect_index": spec.get("effect_index", -1),
        "prop_name": spec["prop_name"],
        "vec_index": spec.get("vec_index", -1),
        "vec_axes": list(spec.get("vec_axes") or []),
        "min_val": spec.get("min_val"),
        "max_val": spec.get("max_val"),
        "step": spec.get("step", 0.05),
        "orig_val": val,
        "orig_vec": vec,
        "text": _format_edit_number(val),
        "select_all": True,
    }
    axis_tag = {0: " X", 1: " Y", 2: " Z"}.get(spec.get("vec_index", -1), "")
    state.set_status(f"Edit {spec['prop_name']}{axis_tag} · Enter apply · Tab next · Esc cancel")


def commit_num_edit(scene, state: StudioUIState) -> bool:
    """Parse and commit the active inline numeric edit buffer."""
    ne = state.num_edit
    if ne is None:
        return False
    state.num_edit = None
    parsed = _parse_numeric_expr(ne.get("text", ""))
    if parsed is None:
        return False
    if ne.get("min_val") is not None:
        parsed = max(ne["min_val"], parsed)
    if ne.get("max_val") is not None:
        parsed = min(ne["max_val"], parsed)
    apply_scrub_value(scene, ne, parsed)
    _auto_keyframe_spec(scene, ne)
    return True


def cancel_num_edit(state: StudioUIState) -> None:
    state.num_edit = None


def begin_scrub_drag(scene, state: StudioUIState, rx: float, spec: dict) -> None:
    """Begin click-or-drag interaction on any numeric field (shared by Left Dock & Timeline)."""
    if state.num_edit is not None:
        commit_num_edit(scene, state)
    state.search_focused = False
    orig_val, orig_vec = _read_target_value(scene, spec)
    state.drag = {
        "mode": "SCRUB",
        "start_x": rx,
        "moved": False,
        "orig_val": orig_val,
        "orig_vec": orig_vec,
        "step": spec.get("step", 0.05),
        "min_val": spec.get("min_val"),
        "max_val": spec.get("max_val"),
        "target_kind": spec.get("target_kind", "LAYER"),
        "prop_name": spec["prop_name"],
        "vec_index": spec.get("vec_index", -1),
        "vec_axes": list(spec.get("vec_axes") or []),
        "effect_index": spec.get("effect_index", -1),
        "layer_index": spec.get("layer_index", -1),
    }


def handle_num_edit_key(scene, event, state: StudioUIState) -> bool:
    """Handle keyboard input while inline numeric text editing is active."""
    ne = state.num_edit
    if ne is None:
        return False
    etype = event.type
    if etype in _NON_KEY_EVENTS:
        return False
    if etype in _MODIFIER_EVENTS:
        return True
    if event.value != "PRESS":
        return True

    if etype in ("RET", "NUMPAD_ENTER"):
        commit_num_edit(scene, state)
        return True
    if etype == "ESC":
        cancel_num_edit(state)
        return True
    if etype == "TAB":
        saved = dict(ne)
        commit_num_edit(scene, state)
        axes = saved.get("vec_axes") or []
        vi = saved.get("vec_index", -1)
        if len(axes) > 1 and vi in axes:
            step_dir = -1 if getattr(event, "shift", False) else 1
            nxt = axes[(axes.index(vi) + step_dir) % len(axes)]
            start_num_edit(scene, state, {**saved, "vec_index": nxt})
        return True
    if etype in ("BACK_SPACE", "DEL"):
        if ne.get("select_all"):
            ne["text"] = ""
            ne["select_all"] = False
        else:
            ne["text"] = ne["text"][:-1]
        return True
    if etype == "A" and getattr(event, "ctrl", False):
        ne["select_all"] = True
        return True

    ch = ""
    uni = getattr(event, "unicode", "") or ""
    if len(uni) == 1 and uni in "0123456789.-+*/":
        ch = uni
    else:
        ch = _KEY_TO_CHAR.get(etype, "")

    if ch:
        if ne.get("select_all"):
            ne["text"] = ch
            ne["select_all"] = False
        else:
            ne["text"] += ch
        return True

    # Swallow stray keys while typing so AE single-key hotkeys don't trigger!
    return True


def start_text_edit(scene, state: StudioUIState | None, layer_index: int) -> bool:
    """Start live After Effects-style on-canvas text editing for a TEXT layer."""
    if state is None:
        return False
    ml = scene.motion_layers
    if not (0 <= layer_index < len(ml.layers)):
        return False
    layer = ml.layers[layer_index]
    if layer.layer_type != "TEXT":
        return False
    if state.num_edit is not None:
        commit_num_edit(scene, state)
    state.search_focused = False
    ml.active_layer_index = layer_index
    state.text_edit = {
        "layer_index": layer_index,
        "cursor": len(layer.text_body or ""),
    }
    state.set_status(f"Live Text Edit: '{layer.name}' · Type now · Esc or click outside when done")
    return True


def stop_text_edit(state: StudioUIState | None) -> None:
    if state is not None:
        state.text_edit = None


def handle_text_edit_key(scene, event, state: StudioUIState) -> bool:
    """Handle live keyboard typing directly into a Text layer's text_body & 3D/2D geometry."""
    te = state.text_edit
    if te is None:
        return False
    etype = event.type
    if etype in _NON_KEY_EVENTS:
        return False
    if etype in _MODIFIER_EVENTS:
        return True
    if event.value != "PRESS":
        return True

    ml = scene.motion_layers
    li = te.get("layer_index", -1)
    if not (0 <= li < len(ml.layers)) or ml.layers[li].layer_type != "TEXT":
        state.text_edit = None
        return False

    layer = ml.layers[li]
    txt = layer.text_body or ""
    cur = min(len(txt), max(0, int(te.get("cursor", len(txt)))))

    if etype == "ESC":
        state.text_edit = None
        state.set_status(f"Finished editing '{layer.name}'")
        return True
    if etype in ("RET", "NUMPAD_ENTER"):
        if getattr(event, "ctrl", False) or etype == "NUMPAD_ENTER":
            state.text_edit = None
            state.set_status(f"Finished editing '{layer.name}'")
            return True
        txt = txt[:cur] + "\n" + txt[cur:]
        cur += 1
    elif etype == "BACK_SPACE":
        if cur > 0:
            txt = txt[:cur - 1] + txt[cur:]
            cur -= 1
    elif etype == "DEL":
        if cur < len(txt):
            txt = txt[:cur] + txt[cur + 1:]
    elif etype == "LEFT_ARROW":
        cur = max(0, cur - 1)
        te["cursor"] = cur
        return True
    elif etype == "RIGHT_ARROW":
        cur = min(len(txt), cur + 1)
        te["cursor"] = cur
        return True
    elif etype == "HOME":
        te["cursor"] = 0
        return True
    elif etype == "END":
        te["cursor"] = len(txt)
        return True
    elif etype == "SPACE":
        txt = txt[:cur] + " " + txt[cur:]
        cur += 1
    else:
        uni = getattr(event, "unicode", "") or ""
        if uni and uni.isprintable():
            txt = txt[:cur] + uni + txt[cur:]
            cur += len(uni)
        elif etype in _KEY_TO_CHAR:
            ch = _KEY_TO_CHAR[etype]
            txt = txt[:cur] + ch + txt[cur:]
            cur += 1
        elif len(etype) == 1 and etype.isalpha():
            ch = etype if getattr(event, "shift", False) else etype.lower()
            txt = txt[:cur] + ch + txt[cur:]
            cur += 1
        else:
            return True

    layer.text_body = txt
    te["cursor"] = cur
    layer_manager.rebuild_layer_geometry(scene, layer)
    return True


_MOUSE_EVENTS = {
    "MOUSEMOVE", "INBETWEEN_MOUSEMOVE",
    "LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE",
    "BUTTON4MOUSE", "BUTTON5MOUSE", "BUTTON6MOUSE", "BUTTON7MOUSE",
    "WHEELUPMOUSE", "WHEELDOWNMOUSE", "WHEELINMOUSE", "WHEELOUTMOUSE",
}


def handle_studio_event(context, event, rx: float, ry: float, rects: StudioRects, state: StudioUIState) -> bool:
    """Process mouse, drag, scroll, live text typing, inline numeric typing, and search typing."""
    etype = getattr(event, "type", "")
    if etype.startswith("TIMER") or etype in ("NONE", "WINDOW_DEACTIVATE"):
        return False

    scene = context.scene
    ml = scene.motion_layers
    state.hover_x = rx
    state.hover_y = ry

    # 1. Floating dropdown menu always has top priority!
    if state.floating_menu is not None:
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            comp = state.floating_menu.get("_computed_rect")
            menu_items = state.floating_menu["items"]
            state.floating_menu = None
            if comp is not None:
                mx, y_bot, mw, mh, row_h = comp
                if mx <= rx <= mx + mw and y_bot <= ry <= y_bot + mh:
                    idx = int((y_bot + mh - 3 - ry) // row_h)
                    if 0 <= idx < len(menu_items):
                        menu_items[idx][2]()
            return True
        if event.type in ("RIGHTMOUSE", "ESC") and event.value == "PRESS":
            state.floating_menu = None
            return True
        return True

    # 2. Active Dragging (Scrub / Panel Tab Dock / Resize Left / Right / Bottom / Internal Split)
    if state.drag:
        dmode = state.drag.get("mode")
        if event.type in ("RIGHTMOUSE", "ESC") and event.value == "PRESS":
            state.drag.clear()
            return True
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            if dmode == "SCRUB":
                drag_copy = dict(state.drag)
                state.drag.clear()
                if not drag_copy.get("moved"):
                    # Click without drag -> enter inline numeric typing on this exact field!
                    start_num_edit(scene, state, drag_copy)
                else:
                    _auto_keyframe_spec(scene, drag_copy)
                return True
            if dmode == "DOCK_PANEL":
                drag_copy = dict(state.drag)
                state.drag.clear()
                pid = drag_copy.get("panel_id", "")
                fid = drag_copy.get("frame_id", "")
                if not drag_copy.get("moved"):
                    # Plain click on tab -> switch active tab in that frame!
                    cur_lay = panel_layout.load_layout(scene)
                    new_lay = panel_layout.set_active_tab(cur_lay, fid, pid)
                    panel_layout.save_layout(scene, new_lay)
                    state.set_frame_scroll(fid, 0.0)
                else:
                    target = panel_layout.compute_drop_target(
                        rx, ry, rects.frames, rects.viewer, pid, tab_h=float(TAB_H)
                    )
                    if target is not None:
                        cur_lay = panel_layout.load_layout(scene)
                        p_lbl = panel_layout.PANEL_SPECS.get(pid, {}).get("label", pid)
                        if target["kind"] == "FRAME":
                            new_lay = panel_layout.dock_panel(
                                cur_lay, pid, target["frame_id"], target["zone"], target.get("insert_index")
                            )
                            panel_layout.save_layout(scene, new_lay)
                            z = target["zone"]
                            msg = f"Combined '{p_lbl}' into tab group" if z == "CENTER" else f"Split '{p_lbl}' ({z.title()})"
                        else:
                            new_lay = panel_layout.move_panel_to_region(
                                cur_lay, pid, target["region"], side=target.get("side", "BOTTOM")
                            )
                            panel_layout.save_layout(scene, new_lay)
                            msg = f"Docked '{p_lbl}' -> {target['region'].title()} Region"
                        from . import gpu_viewer
                        gpu_viewer.request_camera_fit(3)
                        state.set_status(msg)
                return True
            if dmode == "PROJECT_ITEM":
                drag_copy = dict(state.drag)
                state.drag.clear()
                ikind = drag_copy.get("item_kind", "")
                if not drag_copy.get("moved"):
                    if ikind == "FOLDER":
                        fid = drag_copy.get("folder_id", "")
                        now = time.monotonic()
                        is_dbl = (state._last_proj_click["id"] == fid and (now - state._last_proj_click["time"]) < 0.45)
                        state._last_proj_click["time"] = now
                        state._last_proj_click["id"] = fid
                        state.selected_project_folder = fid
                        if is_dbl:
                            state._last_proj_click["time"] = 0.0
                            opened = project_folders.toggle_folder_expanded(scene, fid, False)
                            state.set_status(f"{'Opened' if opened else 'Collapsed'} '{drag_copy.get('label', 'Folder')}'")
                    elif ikind == "COMP":
                        state.selected_project_folder = ""
                        _dispatch_button(context, scene, {"action_id": "SWITCH_COMP", "scene_name": drag_copy.get("scene_name", "")}, state)
                    elif ikind == "LAYER":
                        state.selected_project_folder = ""
                        _dispatch_button(context, scene, {"action_id": "SELECT_LAYER", "layer_index": drag_copy.get("layer_index", 0)}, state)
                else:
                    # Find hovered PROJECT_DROP_TARGET (custom folder or root header)
                    dst_fid = None
                    for w in reversed(state.widgets):
                        if w["kind"] == "PROJECT_DROP_TARGET" and _in_rect(rx, ry, w["rect"]):
                            dst_fid = w.get("folder_id", "")
                            break
                    if dst_fid is not None:
                        if ikind == "FOLDER":
                            fid = drag_copy.get("folder_id", "")
                            if fid != dst_fid:
                                _ok, msg = project_folders.move_folder(scene, fid, dst_fid)
                                state.set_status(msg)
                        elif ikind == "COMP":
                            _ok, msg = project_folders.move_comp_to_folder(scene, drag_copy.get("scene_name", ""), dst_fid)
                            state.set_status(msg)
                        elif ikind == "LAYER":
                            _ok, msg = project_folders.move_layer_to_folder(scene, drag_copy.get("layer_uid", ""), dst_fid)
                            state.set_status(msg)
                return True
            state.drag.clear()
            return True

        if event.type == "MOUSEMOVE":
            if dmode == "RESIZE_LEFT":
                ml.left_dock_width = int(max(190, min(rects.w * 0.48, rx)))
            elif dmode == "RESIZE_RIGHT":
                ml.right_dock_width = int(max(180, min(rects.w * 0.42, rects.w - rx)))
            elif dmode == "RESIZE_BOTTOM":
                ml.timeline_height_ratio = max(0.18, min(0.65, ry / max(320.0, rects.h)))
            elif dmode == "RESIZE_SPLIT":
                px, py, pw, ph = state.drag["parent_rect"]
                if state.drag["axis"] == "H":
                    ratio = (rx - px) / max(1.0, pw)
                else:
                    # Vertical split: `a` is TOP, `b` is BOTTOM
                    ratio = ((py + ph) - ry) / max(1.0, ph)
                cur_lay = panel_layout.load_layout(scene)
                new_lay = panel_layout.update_split_ratio(cur_lay, state.drag["split_id"], ratio)
                panel_layout.save_layout(scene, new_lay, sync_flags=False)
            elif dmode in ("DOCK_PANEL", "PROJECT_ITEM"):
                dx = rx - state.drag["start_x"]
                dy = ry - state.drag["start_y"]
                if not state.drag.get("moved") and (abs(dx) > 5.0 or abs(dy) > 5.0):
                    state.drag["moved"] = True
            elif dmode == "SCRUB":
                dx = rx - state.drag["start_x"]
                if not state.drag.get("moved"):
                    if abs(dx) <= 3.0:
                        return True
                    state.drag["moved"] = True
                sens = 0.25 if event.shift else 1.0
                new_val = state.drag["orig_val"] + dx * state.drag["step"] * sens
                if state.drag["min_val"] is not None:
                    new_val = max(state.drag["min_val"], new_val)
                if state.drag["max_val"] is not None:
                    new_val = min(state.drag["max_val"], new_val)
                apply_scrub_value(scene, state.drag, new_val)
            return True
        return True

    # 3a. Live On-Canvas Text Editing (keyboard typing takes top priority over shortcuts!)
    if state.text_edit is not None:
        if event.type == "RIGHTMOUSE" and event.value == "PRESS":
            stop_text_edit(state)
            return True
        if handle_text_edit_key(scene, event, state):
            return True

    # 3b. Inline Numeric Value Editing (keyboard typing takes top priority over shortcuts!)
    if state.num_edit is not None:
        if event.type == "RIGHTMOUSE" and event.value == "PRESS":
            cancel_num_edit(state)
            return True
        if handle_num_edit_key(scene, event, state):
            return True

    # 4. Search box keyboard typing (unified Effects & Presets search)
    if state.search_focused and event.value == "PRESS":
        cur_txt = ml.effect_search
        if event.type in ("ESC", "RET", "NUMPAD_ENTER"):
            state.search_focused = False
            return True
        if event.type == "BACK_SPACE":
            ml.effect_search = cur_txt[:-1]
            return True
        if event.unicode and event.unicode.isprintable():
            ml.effect_search = cur_txt + event.unicode
            return True

    # 5. Per-Frame Mouse Wheel Scrolling (Timeline & Render Queue bodies handle their own scroll/zoom!)
    if event.type in ("WHEELUPMOUSE", "WHEELDOWNMOUSE"):
        delta = -26.0 if event.type == "WHEELUPMOUSE" else 26.0
        for fr in rects.frames:
            fx, fy, fw, fh = fr["rect"]
            if _in_rect(rx, ry, (fx, fy, fw, max(1.0, fh - TAB_H))):
                if fr["active"] in ("TIMELINE", "RENDER_QUEUE"):
                    return False
                cur_s = state.get_frame_scroll(fr["id"])
                state.set_frame_scroll(fr["id"], cur_s + delta)
                return True

    # 5b. Right-Click Menus (Panel Tabs & Project Panel Folders / Items / Background)
    if event.type == "RIGHTMOUSE" and event.value == "PRESS":
        for w in reversed(state.widgets):
            if not _in_rect(rx, ry, w["rect"]):
                continue
            wk = w["kind"]
            if wk == "PANEL_TAB":
                open_panel_menu(scene, w["frame_id"], w["panel_id"], rx, ry, state)
                return True
            if wk == "PROJECT_ITEM":
                open_project_item_menu(context, scene, w, rx, ry, state)
                return True
            if wk == "BUTTON" and w.get("proj_builtin"):
                open_project_item_menu(context, scene, {"item_kind": "BUILTIN", "folder_id": w["proj_builtin"]}, rx, ry, state)
                return True
            if wk == "PROJECT_BG":
                open_project_item_menu(context, scene, {"item_kind": "BG"}, rx, ry, state)
                return True

    # 6. Left-Clicks on Chrome Widgets (Panel Tabs, Splitters, Project Items, Scrub Fields, Buttons, Search Box)
    if event.type == "LEFTMOUSE" and event.value == "PRESS":
        # Clicking anywhere commits any active numeric text edit first
        if state.num_edit is not None:
            commit_num_edit(scene, state)
        if state.text_edit is not None and not _in_rect(rx, ry, rects.viewer):
            stop_text_edit(state)

        clicked_search = False
        for w in reversed(state.widgets):
            if not _in_rect(rx, ry, w["rect"]):
                continue
            kind = w["kind"]
            if kind == "PROJECT_DROP_TARGET":
                continue
            if kind == "SEARCH_BOX":
                state.search_focused = True
                clicked_search = True
                return True
            state.search_focused = False

            if kind == "RESIZE_LEFT":
                state.drag = {"mode": "RESIZE_LEFT"}
                return True
            if kind == "RESIZE_RIGHT":
                state.drag = {"mode": "RESIZE_RIGHT"}
                return True
            if kind == "RESIZE_BOTTOM":
                state.drag = {"mode": "RESIZE_BOTTOM"}
                return True
            if kind == "RESIZE_SPLIT":
                state.drag = {
                    "mode": "RESIZE_SPLIT",
                    "split_id": w["split_id"],
                    "axis": w["axis"],
                    "parent_rect": w["parent_rect"],
                }
                return True
            if kind == "PANEL_TAB":
                mrect = w.get("menu_rect")
                if mrect is not None and _in_rect(rx, ry, mrect):
                    open_panel_menu(scene, w["frame_id"], w["panel_id"], mrect[0], mrect[1], state)
                    return True
                state.drag = {
                    "mode": "DOCK_PANEL",
                    "frame_id": w["frame_id"],
                    "panel_id": w["panel_id"],
                    "start_x": rx,
                    "start_y": ry,
                    "moved": False,
                }
                return True
            if kind == "PROJECT_ITEM":
                trect = w.get("toggle_rect")
                if w.get("item_kind") == "FOLDER" and trect is not None and _in_rect(rx, ry, trect):
                    fid = w["folder_id"]
                    state.selected_project_folder = fid
                    opened = project_folders.toggle_folder_expanded(scene, fid, False)
                    state.set_status(f"{'Opened' if opened else 'Collapsed'} '{w.get('label', 'Folder')}'")
                    return True
                state.drag = {
                    "mode": "PROJECT_ITEM",
                    "item_kind": w["item_kind"],
                    "folder_id": w.get("folder_id", ""),
                    "scene_name": w.get("scene_name", ""),
                    "layer_index": w.get("layer_index", -1),
                    "layer_uid": w.get("layer_uid", ""),
                    "label": w.get("label", ""),
                    "start_x": rx,
                    "start_y": ry,
                    "moved": False,
                }
                return True
            if kind == "PROJECT_BG":
                state.selected_project_folder = ""
                return True
            if kind == "SCRUB":
                begin_scrub_drag(scene, state, rx, w)
                return True
            if kind == "BUTTON":
                ctrl_held = bool(getattr(event, "ctrl", False) or getattr(event, "oskey", False))
                alt_held = bool(getattr(event, "alt", False))
                _dispatch_button(context, scene, w, state, ctrl_held=ctrl_held, alt_held=alt_held)
                return True

        if not clicked_search:
            state.search_focused = False

    # Let clicks inside active TIMELINE or RENDER_QUEUE frame bodies pass through to gpu_timeline!
    for fr in rects.frames:
        if fr["active"] in ("TIMELINE", "RENDER_QUEUE"):
            fx, fy, fw, fh = fr["rect"]
            if _in_rect(rx, ry, (fx, fy, fw, max(1.0, fh - TAB_H))):
                return False

    # Swallow ONLY mouse events inside MenuBar/Toolbar/Left/Right/Bottom/ViewerHeader/ViewerBar chrome!
    # Keyboard shortcuts (SPACE, P/S/R/T/M/U, etc.) and TIMER playback events MUST pass through!
    if etype in _MOUSE_EVENTS and (
        _in_rect(rx, ry, rects.menubar)
        or _in_rect(rx, ry, rects.toolbar)
        or _in_rect(rx, ry, rects.left_dock)
        or _in_rect(rx, ry, rects.right_dock)
        or _in_rect(rx, ry, rects.bottom_dock)
        or _in_rect(rx, ry, rects.viewer_header)
        or _in_rect(rx, ry, rects.viewer_bar)
    ):
        return True

    return False


def apply_scrub_value(scene, drag: dict, val: float) -> None:
    ml = scene.motion_layers
    attr = drag["prop_name"]
    if drag.get("target_kind") == "SCENE":
        if hasattr(ml, attr):
            if attr == "gp_brush_smoothing":
                setattr(ml, attr, max(0, min(6, int(round(val)))))
            else:
                setattr(ml, attr, float(val))
        return
    li = drag["layer_index"]
    if not (0 <= li < len(ml.layers)):
        return
    layer = ml.layers[li]

    if drag["target_kind"] == "EFFECT":
        ei = drag["effect_index"]
        if 0 <= ei < len(layer.effects):
            setattr(layer.effects[ei], attr, val)
            effects_engine.rebuild_layer_material(scene, layer)
        return

    if drag["target_kind"] == "MASK":
        mi = drag["effect_index"]
        if 0 <= mi < len(layer.masks):
            mask = layer.masks[mi]
            vi_m = drag.get("vec_index", -1)
            if vi_m >= 0:
                cur_m = list(getattr(mask, attr))
                cur_m[vi_m] = val
                setattr(mask, attr, tuple(cur_m))
            elif attr == "sides":
                setattr(mask, attr, max(3, min(16, int(round(val)))))
            else:
                setattr(mask, attr, float(val))
            from . import masks_engine
            masks_engine.sync_layer_masks_live(scene, layer)
        return

    if drag["target_kind"] == "TEXT_ANIM":
        anim = layer.text_animator
        if attr in ("start_frame", "duration_frames"):
            setattr(anim, attr, int(round(val)))
        else:
            setattr(anim, attr, float(val))
        from . import text_animators
        text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
        return

    vi = drag["vec_index"]
    if vi >= 0:
        cur = list(getattr(layer, attr))
        if attr == "scale" and layer.scale_linked:
            base = drag.get("orig_vec") or tuple(cur)
            if abs(base[vi]) > 1e-4:
                ratio = val / base[vi]
                cur = [max(0.0, c * ratio) for c in base]
            else:
                cur = [max(0.0, val) for _ in cur]
        else:
            cur[vi] = val
        setattr(layer, attr, tuple(cur))
    else:
        if attr in ("text_resolution", "text_bevel_resolution", "polygon_sides"):
            setattr(layer, attr, max(1 if attr != "text_bevel_resolution" else 0, int(round(val))))
        else:
            setattr(layer, attr, val)

    # Explicitly sync scene & material immediately
    if attr in ("position", "scale", "rotation", "anchor_point"):
        layer_manager.sync_layer_transform_to_object(scene, layer)
    elif attr in (
        "font_size", "letter_spacing", "word_spacing", "line_spacing",
        "text_shear", "text_offset", "text_extrude", "text_bevel",
        "text_bevel_resolution", "text_resolution", "text_box_width", "text_small_caps_scale",
        "shape_width", "shape_height", "stroke_width", "trim_start", "trim_end",
    ):
        layer_manager.rebuild_layer_geometry(scene, layer)
    else:
        effects_engine.rebuild_layer_material(scene, layer)


_apply_scrub_value = apply_scrub_value


def _dispatch_button(context, scene, w: dict, state: StudioUIState, ctrl_held: bool = False, alt_held: bool = False) -> None:
    ml = scene.motion_layers
    act = w.get("action_id", "")

    if act == "OPEN_COLOR_DEPTH_MENU":
        if alt_held:
            msg = exporter.cycle_project_color_depth(scene, sync_all_comps=True)
            state.set_status(msg)
        else:
            open_color_depth_menu(
                scene,
                w.get("bpc_btn_x", state.hover_x),
                w.get("bpc_btn_top", state.hover_y),
                state,
            )
        return

    if act == "SET_COLOR_DEPTH":
        msg = exporter.apply_project_color_depth(scene, w.get("bpc", "8"), sync_all_comps=True)
        state.set_status(msg)
        return

    if act == "TOGGLE_TIME_DISPLAY":
        if ctrl_held:
            ml.time_display_frames = not getattr(ml, "time_display_frames", False)
            mode_lbl = "Frames" if ml.time_display_frames else "Timecode (SMPTE)"
            state.set_status(f"Time Display -> {mode_lbl}")
        else:
            state.set_status("Ctrl+Click timecode to switch between Timecode & Frames")
        return

    if act == "SET_TOOL":
        ml.active_tool = w["tool"]
        tool_tips = {
            "SELECT": "Selection Tool (V)",
            "HAND": "Hand Tool (H) — drag Viewer to pan",
            "ZOOM": "Zoom Tool (Z) — drag right/left for Scrubby Zoom · click to zoom in, Alt+Click out",
            "ROTATE": "Rotation Tool (W) — drag active layer to rotate",
            "ANCHOR": "Pan Behind Tool (Y) — drag Anchor Point cleanly",
            "SHAPE": "Shape Tool (Q) — click Viewer to create Shape",
            "MASK": "Pen / Mask Tool (G) — click vertices to draw path (Enter/1st pt closes · Shift+Drag Ellipse · Ctrl+Drag Rect)",
            "TEXT": "Type Tool (Ctrl+T) — click Viewer to edit or create Text",
            "BRUSH": "Brush / Paint Tool (B) — drag in Viewer to paint Grease Pencil strokes",
            "ERASER": "Eraser Tool (Ctrl+B) — drag over Grease Pencil strokes to erase",
        }
        state.set_status(tool_tips.get(ml.active_tool, f"Tool: {ml.active_tool.title()}"))
    elif act == "SET_WORKSPACE":
        apply_ae_workspace(scene, w["workspace"], state)
    elif act == "TOGGLE_REALTIME_COMP":
        currently_on = _is_realtime_compositor_enabled(context)
        new_mode = "DISABLED" if currently_on else "ALWAYS"
        try:
            sp = getattr(context, "space_data", None)
            if sp is not None and getattr(sp, "type", "") == "VIEW_3D" and hasattr(sp, "shading"):
                sp.shading.use_compositor = new_mode
            wm = getattr(context, "window_manager", None)
            if wm is not None:
                for win in getattr(wm, "windows", ()):
                    scr = getattr(win, "screen", None)
                    if scr is None:
                        continue
                    for area in getattr(scr, "areas", ()):
                        if area.type == "VIEW_3D":
                            for s in getattr(area, "spaces", ()):
                                if s.type == "VIEW_3D" and hasattr(s, "shading"):
                                    s.shading.use_compositor = new_mode
        except Exception:
            pass
        if new_mode == "ALWAYS":
            effects_engine.sync_adjustment_compositor(scene)
        state.set_status(f"Blender Real-Time GPU Compositor: {'ON (Always)' if new_mode == 'ALWAYS' else 'OFF'}")
    elif act == "NEW_COMP":
        sc = comp_manager.create_composition(context, switch=True)
        state.set_status(f"Created Composition '{sc.name}'")
    elif act == "SWITCH_COMP":
        target = bpy.data.scenes.get(w.get("scene_name", ""))
        if target is not None and target != scene:
            comp_manager.switch_composition(context, target)
            state.set_status(f"Switched to Comp '{target.name}'")
    elif act == "NEST_COMP":
        target = bpy.data.scenes.get(w.get("scene_name", ""))
        _layer, msg = comp_manager.add_comp_as_layer(scene, target)
        state.set_status(msg)
    elif act == "PRECOMPOSE_LAYER":
        _pl, _cs, msg = comp_manager.precompose_active_layer(context, open_new_comp=False)
        state.set_status(msg)
    elif act == "DELETE_COMP":
        _ok, msg = comp_manager.delete_composition(context, scene)
        state.set_status(msg)
    elif act == "TOGGLE_RIGHT_PANEL":
        pk = w["panel_key"]
        attr = f"right_panel_{pk}_open"
        if hasattr(ml, attr):
            setattr(ml, attr, not getattr(ml, attr))
            state.right_scroll = 0.0
    elif act == "SELECT_LAYER":
        li = w["layer_index"]
        if 0 <= li < len(ml.layers):
            ml.active_layer_index = li
            obj = ml.layers[li].object_ref
            if obj is not None:
                try:
                    for o in scene.objects:
                        o.select_set(False)
                    obj.select_set(True)
                    context.view_layer.objects.active = obj
                except Exception:
                    pass
    elif act == "SET_LEFT_TAB":
        ml.left_dock_tab = w["tab"]
        state.left_scroll = 0.0
        pid = {"EXAMPLES": "PROJECT", "EFFECTS": "EFFECT_CONTROLS", "PROPERTIES": "PROPERTIES"}.get(w["tab"])
        if pid:
            panel_layout.sync_legacy_tab_to_layout(scene, pid)
    elif act == "SET_RIGHT_TAB":
        ml.right_dock_tab = w["tab"]
        state.right_scroll = 0.0
    elif act == "SET_RIGHT_MID_TAB":
        if hasattr(ml, "right_mid_tab"):
            ml.right_mid_tab = w["tab"]
        if ml.left_dock_tab == "PROPERTIES" and w["tab"] != "PROPERTIES":
            ml.left_dock_tab = "EFFECTS"
        state.mid_scroll = 0.0
        panel_layout.sync_legacy_tab_to_layout(scene, w["tab"])
    elif act == "TOGGLE_TIMELINE_MODES":
        if hasattr(ml, "show_timeline_modes"):
            ml.show_timeline_modes = not ml.show_timeline_modes
    elif act == "TOGGLE_CAT":
        cat = w["cat"]
        if cat in state.collapsed_cats:
            state.collapsed_cats.remove(cat)
        else:
            state.collapsed_cats.add(cat)
    elif act == "CLEAR_SEARCH":
        ml.effect_search = ""
        ml.preset_search = ""
    elif act == "TOGGLE_SCALE_LINK":
        li = w["layer_index"]
        if 0 <= li < len(ml.layers):
            ml.layers[li].scale_linked = not ml.layers[li].scale_linked
            st = "Linked (Uniform)" if ml.layers[li].scale_linked else "Unlinked (Independent X/Y/Z)"
            state.set_status(f"{ml.layers[li].name}: Scale {st}")
    elif act == "RESET_TRANSFORM":
        if reset_layer_transform(scene, w["layer_index"]):
            state.set_status("Reset Transform to defaults")
    elif act == "RESET_EFFECT":
        if reset_effect_params(scene, w["layer_index"], w["effect_index"]):
            state.set_status("Reset Effect parameters")
    elif act == "ALIGN_LAYER":
        if align_layer_to_comp(scene, ml.active_layer_index, w["align_mode"]):
            state.set_status(f"Aligned layer -> {w['align_mode'].title()}")
        else:
            state.set_status("Select a layer to align")
    elif act == "SET_TEXT_ALIGN":
        li = w["layer_index"]
        if 0 <= li < len(ml.layers):
            ml.layers[li].text_align_x = w["align_x"]
            layer_manager.rebuild_layer_geometry(scene, ml.layers[li])
    elif act == "TOGGLE_TEXT_STYLE":
        li = w["layer_index"]
        s_attr = w.get("style_attr", "")
        if 0 <= li < len(ml.layers) and s_attr and hasattr(ml.layers[li], s_attr):
            new_v = not bool(getattr(ml.layers[li], s_attr))
            setattr(ml.layers[li], s_attr, new_v)
            if s_attr == "text_all_caps" and new_v and hasattr(ml.layers[li], "text_small_caps"):
                ml.layers[li].text_small_caps = False
            elif s_attr == "text_small_caps" and new_v and hasattr(ml.layers[li], "text_all_caps"):
                ml.layers[li].text_all_caps = False
            layer_manager.rebuild_layer_geometry(scene, ml.layers[li])
            lbl = s_attr.replace("text_", "").replace("_", " ").title()
            state.set_status(f"Text {lbl}: {'ON' if new_v else 'OFF'}")
    elif act == "OPEN_FONT_MENU":
        open_font_menu(scene, w["layer_index"], w.get("mx", state.hover_x), w.get("my", state.hover_y), state)
    elif act == "OPEN_TEXT_ALIGN_Y_MENU":
        open_text_align_y_menu(scene, w["layer_index"], w.get("mx", state.hover_x), w.get("my", state.hover_y), state)
    elif act == "LOAD_FONT_FILE":
        try:
            bpy.ops.motion_layers.load_font(
                "INVOKE_DEFAULT",
                layer_index=int(w.get("layer_index", ml.active_layer_index)),
                font_slot=str(w.get("font_slot", "REGULAR")),
            )
        except Exception as exc:
            state.set_status(f"Load Font: {exc}")
    elif act == "OPEN_TEXT_SETTINGS":
        try:
            bpy.ops.motion_layers.blender_text_settings(
                "INVOKE_DEFAULT",
                layer_index=int(w.get("layer_index", ml.active_layer_index)),
            )
        except Exception as exc:
            state.set_status(f"Text Settings: {exc}")
    elif act == "TOGGLE_TRANSPARENCY":
        ml.show_transparency_grid = not ml.show_transparency_grid
        if hasattr(scene.render, "film_transparent"):
            scene.render.film_transparent = ml.show_transparency_grid
        state.set_status(f"Transparency Grid: {'ON' if ml.show_transparency_grid else 'OFF'}")
    elif act == "OPEN_TOP_MENU":
        open_top_menu(context, w["menu_id"], w["mx"], w["my"], state)
    elif act == "OPEN_ZOOM_MENU":
        open_zoom_menu(context, w["mx"], w["my"], state)
    elif act == "OPEN_RES_MENU":
        open_res_menu(scene, w["mx"], w["my"], state)
    elif act == "ADD_LAYER":
        ltype = w["layer_type"]
        if ltype in ("IMAGE", "VIDEO"):
            bpy.ops.motion_layers.add_media_layer("INVOKE_DEFAULT", layer_type=ltype)
        else:
            layer = layer_manager.create_layer(scene, ltype)
            state.set_status(f"Added {layer.layer_type.title()} layer '{layer.name}'")
    elif act == "TOGGLE_LAYER_3D":
        li = w["layer_index"]
        if 0 <= li < len(ml.layers):
            ml.layers[li].is_3d = not ml.layers[li].is_3d
            layer_manager.apply_layer_3d_mode(scene, ml.layers[li])
            state.set_status(f"{ml.layers[li].name}: {'3D Scene Layer' if ml.layers[li].is_3d else '2D Comp Layer'}")
    elif act == "OPEN_BLEND_MENU":
        open_blend_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "OPEN_MATTE_MENU":
        open_matte_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "OPEN_PARENT_MENU":
        open_parent_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "OPEN_SHAPE_MENU":
        open_shape_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "OPEN_TEXT_ANIM_PRESET_MENU":
        open_text_anim_preset_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "OPEN_TEXT_ANIM_EASE_MENU":
        open_text_anim_ease_menu(scene, w["layer_index"], w["mx"], w["my"], state)
    elif act == "ADD_MASK":
        li = w.get("layer_index", ml.active_layer_index)
        layer = ml.layers[li] if (0 <= li < len(ml.layers)) else layer_manager.get_active_layer(scene)
        if layer is None:
            state.set_status("Select a layer first before adding a Mask")
            return
        from . import masks_engine
        st = w.get("shape_type", "RECT")
        m = masks_engine.add_mask(scene, layer, shape_type=st)
        state.set_status(f"Added {st.title()} '{m.name}' to '{layer.name}' (press M in Timeline to animate)")
    elif act == "REMOVE_MASK":
        li = w["layer_index"]
        if 0 <= li < len(ml.layers):
            from . import masks_engine
            masks_engine.remove_mask(scene, ml.layers[li], w["mask_index"])
            state.set_status(f"Removed mask from '{ml.layers[li].name}'")
    elif act == "CYCLE_MASK_MODE":
        li = w["layer_index"]
        mi = w["mask_index"]
        if 0 <= li < len(ml.layers) and 0 <= mi < len(ml.layers[li].masks):
            from . import masks_engine
            m = ml.layers[li].masks[mi]
            ci = masks_engine.MASK_MODE_ORDER.index(m.mode) if m.mode in masks_engine.MASK_MODE_ORDER else 0
            m.mode = masks_engine.MASK_MODE_ORDER[(ci + 1) % len(masks_engine.MASK_MODE_ORDER)]
            masks_engine.sync_layer_masks_live(scene, ml.layers[li])
            state.set_status(f"{m.name} Mode -> {m.mode.title()}")
    elif act == "TOGGLE_MASK_INVERT":
        li = w["layer_index"]
        mi = w["mask_index"]
        if 0 <= li < len(ml.layers) and 0 <= mi < len(ml.layers[li].masks):
            from . import masks_engine
            m = ml.layers[li].masks[mi]
            m.inverted = not m.inverted
            masks_engine.sync_layer_masks_live(scene, ml.layers[li])
            state.set_status(f"{m.name} Inverted -> {'ON' if m.inverted else 'OFF'}")
    elif act == "CONVERT_MASK_CUSTOM":
        li = w["layer_index"]
        mi = w["mask_index"]
        if 0 <= li < len(ml.layers) and 0 <= mi < len(ml.layers[li].masks):
            from . import masks_engine
            masks_engine.convert_mask_to_custom(scene, ml.layers[li], mi)
            state.set_status(f"Converted mask to editable Freeform Path")
    elif act == "KEYFRAME_MASK_PATH":
        li = w["layer_index"]
        mi = w["mask_index"]
        from . import masks_engine
        if masks_engine.set_path_keyframe(scene, li, mi, scene.frame_current):
            state.set_status(f"Keyframed Mask Path at frame {scene.frame_current} (drag vertices at another frame!)")
    elif act == "TOGGLE_MASK_STOPWATCH":
        li = w["layer_index"]
        mi = w["mask_index"]
        pn = w["prop_name"]
        if pn == "path_key_value":
            from . import masks_engine
            on = masks_engine.toggle_path_stopwatch(scene, li, mi)
        else:
            sub = animation.mask_prop_subpath(mi, pn)
            on = animation.toggle_property_stopwatch(scene, li, sub)
        state.set_status(f"Mask {pn} stopwatch {'ON (press U in Timeline)' if on else 'OFF'}")
    elif act == "ADD_EFFECT":
        layer = layer_manager.get_active_layer(scene)
        if layer is None:
            state.set_status("Add or select a layer first!")
            return
        from . import properties
        eid = w["effect_type"]
        eff = layer.effects.add()
        eff.uid = uuid.uuid4().hex[:8]
        eff.effect_type = eid
        eff.name = properties.EFFECT_LABEL_MAP.get(eid, eid.replace("_", " ").title())
        properties.apply_effect_defaults(eff)
        layer.active_effect_index = len(layer.effects) - 1
        layer.effects_enabled = True
        effects_engine.rebuild_layer_material(scene, layer)
        ml.left_dock_tab = "EFFECTS"
        state.set_status(f"Added '{eff.name}' to '{layer.name}'")
    elif act == "TOGGLE_EFFECT":
        layer = ml.layers[w["layer_index"]]
        eff = layer.effects[w["effect_index"]]
        eff.enabled = not eff.enabled
        effects_engine.rebuild_layer_material(scene, layer)
    elif act == "TOGGLE_EFFECT_EXPAND":
        layer = ml.layers[w["layer_index"]]
        eff = layer.effects[w["effect_index"]]
        eff.expanded = not eff.expanded
    elif act == "REMOVE_EFFECT":
        li = w["layer_index"]
        ei = w["effect_index"]
        layer = ml.layers[li]
        old_cnt = len(layer.effects)
        layer.effects.remove(ei)
        animation.remap_effect_fcurves_for_remove(scene, li, old_cnt, ei)
        effects_engine.rebuild_layer_material(scene, layer)
    elif act == "MOVE_EFFECT":
        li = w["layer_index"]
        layer = ml.layers[li]
        ei = w["effect_index"]
        dst = ei - 1 if w["direction"] == "UP" else ei + 1
        if 0 <= dst < len(layer.effects):
            layer.effects.move(ei, dst)
            animation.remap_effect_fcurves_for_move(scene, li, len(layer.effects), ei, dst)
            effects_engine.rebuild_layer_material(scene, layer)
    elif act == "APPLY_PRESET":
        if animation.apply_animation_preset(scene, ml.active_layer_index, w["preset_id"]):
            state.set_status(f"Applied preset: {w['preset_id']}")
        else:
            state.set_status("Select a layer first!")
    elif act == "TOGGLE_STOPWATCH":
        on = animation.toggle_property_stopwatch(scene, w["layer_index"], w["prop_name"])
        state.set_status(f"Stopwatch {'ON (press U in Timeline to see keys)' if on else 'OFF'}: {w['prop_name']}")
    elif act == "TOGGLE_KEYFRAME_AT_PLAYHEAD":
        li = w["layer_index"]
        pn = w["prop_name"]
        cur = scene.frame_current
        if animation.has_keyframe_at_frame(scene, li, pn, cur):
            animation.delete_layer_keyframe_at_frame(scene, li, pn, cur)
            state.set_status(f"Removed keyframe at F{cur}: {pn}")
        else:
            animation.insert_layer_keyframe(scene, li, pn, cur)
            state.set_status(f"Added keyframe at F{cur}: {pn}")
    elif act == "EASY_EASE":
        cnt = animation.apply_easy_ease(scene, w["layer_index"])
        state.set_status(f"Easy Eased {cnt} keyframe(s) (F9)")
    elif act == "EDIT_TEXT":
        start_text_edit(scene, state, w["layer_index"])
    elif act == "FIT_VIEWER":
        ml.viewer_orbit_mode = False
        from . import gpu_viewer, workspace_ui
        workspace_ui.sync_viewer_camera_mode(context)
        gpu_viewer.request_camera_fit(4)
        state.set_status("Fit Composition to Viewer")
    elif act == "PICK_COLOR":
        bpy.ops.motion_layers.edit_color_popup(
            "INVOKE_DEFAULT",
            layer_index=w["layer_index"],
            effect_index=w["effect_index"],
            prop_name=w["prop_name"],
        )
    elif act == "TOGGLE_TEXT_ANIM":
        idx_ta = w["layer_index"]
        layer = ml.layers[idx_ta]
        layer.text_animator.enabled = not layer.text_animator.enabled
        if layer.text_animator.enabled and layer.text_animator.preset == "NONE":
            layer.text_animator.preset = "RISE_UP"
        from . import text_animators
        text_animators.rebuild_text_animator(scene, layer)
        if layer.text_animator.enabled:
            text_animators.seed_text_animator_keyframes(scene, idx_ta)
            layer.expanded = True
            layer.show_animated_only = False
        text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
        if layer.text_animator.enabled:
            state.set_status(f"Text Animator ON ({layer.text_animator.preset}) — Range Start keyframes exposed in Timeline")
        else:
            state.set_status("Text Animator OFF")
    elif act == "CYCLE_TEXT_ANIM":
        layer = ml.layers[w["layer_index"]]
        ids = [it[0] for it in TEXT_ANIMATOR_PRESET_ITEMS if it[0] != "NONE"]
        cur = ids.index(layer.text_animator.preset) if layer.text_animator.preset in ids else 0
        layer.text_animator.preset = ids[(cur + 1) % len(ids)]
        from . import text_animators
        text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
    elif act == "TOGGLE_SVG_COLOR_OVERRIDE":
        layer = ml.layers[w["layer_index"]]
        layer.svg_use_color_override = not bool(getattr(layer, "svg_use_color_override", False))
        effects_engine.rebuild_layer_material(scene, layer)
        state.set_status(f"SVG Color Override: {'ON' if layer.svg_use_color_override else 'OFF'}")
    elif act == "GP_BRUSH_PRESET":
        from . import gp_paint
        pid = str(w.get("preset_id", "MARKER"))
        lbl = gp_paint.apply_brush_preset(scene, pid)
        if lbl:
            state.set_status(
                f"Brush Preset -> {lbl} (Size {ml.gp_brush_size:.2f}, Softness {ml.gp_brush_softness:.0f}%, Taper {ml.gp_brush_taper:.0f}%)"
            )
    elif act == "TOGGLE_GP_COLOR_OVERRIDE":
        from . import gp_paint
        layer = ml.layers[w["layer_index"]]
        layer.gp_use_color_override = not bool(getattr(layer, "gp_use_color_override", False))
        gp_paint.sync_gp_layer(scene, layer, update_mask=True)
        state.set_status(f"Paint Color Override: {'ON' if layer.gp_use_color_override else 'OFF'}")
    elif act == "GP_TOGGLE_WRITE_ON_MODE":
        from . import gp_paint
        layer = ml.layers[w["layer_index"]]
        cur = str(getattr(layer, "gp_write_on_mode", "SEQUENTIAL"))
        layer.gp_write_on_mode = "SIMULTANEOUS" if cur == "SEQUENTIAL" else "SEQUENTIAL"
        gp_paint.sync_gp_layer(scene, layer, update_mask=True)
        state.set_status(f"Write-On Mode -> {layer.gp_write_on_mode.title()}")
    elif act == "GP_ANIMATE_WRITE_ON":
        from . import gp_paint
        li = int(w["layer_index"])
        fps = max(1, int(getattr(scene.render, "fps", 24)))
        if gp_paint.animate_write_on(scene, li, duration_frames=fps * 2):
            state.set_status("Animated Write-On (0% -> 100%) — press Space to preview!")
    elif act == "GP_USE_AS_MASK":
        from . import gp_paint
        li = int(w["layer_index"])
        inv = bool(w.get("inverted", False))
        _ok, msg = gp_paint.setup_gp_as_mask_for_layer_below(scene, li, inverted=inv)
        state.set_status(msg)
    elif act == "GP_UNDO_STROKE":
        from . import gp_paint
        layer = ml.layers[w["layer_index"]]
        if gp_paint.undo_last_stroke(scene, layer):
            state.set_status(f"Undid last paint stroke on '{layer.name}'")
        else:
            state.set_status("No paint strokes to undo")
    elif act == "GP_CLEAR_STROKES":
        from . import gp_paint
        layer = ml.layers[w["layer_index"]]
        gp_paint.clear_strokes(scene, layer)
        state.set_status(f"Cleared all paint strokes on '{layer.name}'")
    elif act == "GP_NATIVE_DRAW":
        bpy.ops.motion_layers.gp_enter_native_draw(sync_only=False)
    elif act == "GP_SYNC_NATIVE":
        bpy.ops.motion_layers.gp_enter_native_draw(sync_only=True)
    elif act == "TOGGLE_EFFECT_MODE":
        layer = ml.layers[w["layer_index"]]
        e_idx = int(w["effect_index"])
        if 0 <= e_idx < len(layer.effects):
            eff = layer.effects[e_idx]
            eff.mode = "LINEAR" if str(getattr(eff, "mode", "LINEAR")) == "RADIAL" else "RADIAL"
            effects_engine.rebuild_layer_material(scene, layer)
            state.set_status(f"{eff.name}: {'Radial Ramp' if eff.mode == 'RADIAL' else 'Linear Ramp'}")
    elif act == "RAM_PREVIEW":
        from . import ram_cache
        _ok, msg = ram_cache.toggle_ram_preview(context)
        state.set_status(msg)
    elif act == "PURGE_RAM_CACHE":
        from . import ram_cache
        ram_cache.clear_scene_cache(scene.name)
        state.set_status("Purged RAM Preview cache")
    elif act == "TRANSPORT":
        from . import ram_cache, workspace_ui
        cmd = w["cmd"]
        if cmd == "PLAY":
            workspace_ui.smart_toggle_playback(context)
        else:
            if ram_cache.is_caching():
                ram_cache.stop_caching()
            if ram_cache.is_ram_playing():
                ram_cache.stop_ram_playback(sync_scene_frame=True)
            if cmd == "START":
                scene.frame_set(scene.frame_start)
            elif cmd == "PREV":
                scene.frame_set(max(scene.frame_start, scene.frame_current - 1))
            elif cmd == "NEXT":
                scene.frame_set(min(scene.frame_end, scene.frame_current + 1))
            elif cmd == "END":
                scene.frame_set(scene.frame_end)
    elif act == "TOGGLE_ORBIT":
        ml.viewer_orbit_mode = not ml.viewer_orbit_mode
        from . import gpu_viewer, workspace_ui
        workspace_ui.sync_viewer_camera_mode(context)
        if not ml.viewer_orbit_mode:
            gpu_viewer.request_camera_fit(3)
    elif act == "TOGGLE_HANDLES":
        ml.show_viewer_hud = not ml.show_viewer_hud
    elif act == "TOGGLE_GUIDES":
        ml.show_safe_guides = not ml.show_safe_guides
    elif act == "TOGGLE_LEFT_DOCK":
        ml.show_left_dock = not ml.show_left_dock
        from . import gpu_viewer
        gpu_viewer.request_camera_fit(3)
    elif act == "TOGGLE_RIGHT_DOCK":
        ml.show_right_dock = not ml.show_right_dock
        from . import gpu_viewer
        gpu_viewer.request_camera_fit(3)
    elif act == "TOGGLE_TIMELINE":
        ml.show_timeline_overlay = not ml.show_timeline_overlay
        from . import gpu_viewer
        gpu_viewer.request_camera_fit(3)
    elif act == "CYCLE_EXPORT_FMT":
        fmts = ("BLENDER", "MP4", "PRORES_MOV", "PNG_SEQ", "EXR_SEQ", "PNG_FRAME")
        cur = ml.export_format if ml.export_format in fmts else "BLENDER"
        ml.export_format = fmts[(fmts.index(cur) + 1) % len(fmts)]
    elif act == "TOGGLE_EXPORT_ALPHA":
        ml.export_transparent = not ml.export_transparent
    elif act == "OPEN_RENDER_SETTINGS":
        try:
            bpy.ops.motion_layers.blender_render_settings("INVOKE_DEFAULT")
        except Exception as exc:
            state.set_status(f"Render Settings: {exc}")
    elif act == "RENDER_COMP":
        ok, msg = exporter.render_composition(scene, interactive=True)
        state.set_status(msg)
    elif act == "SAVE_TEMPLATE":
        ok, msg = templates.save_current_as_template(scene)
        state.set_status(msg)
    elif act == "TOGGLE_PROJECT_FOLDER":
        fid = w.get("folder_id", "")
        is_bi = bool(w.get("is_builtin", False))
        opened = project_folders.toggle_folder_expanded(scene, fid, is_builtin=is_bi)
        lbl = fid.title() if is_bi else (project_folders.get_folder(project_folders.load_tree(scene), fid) or {}).get("name", "Folder")
        state.set_status(f"{'Opened' if opened else 'Collapsed'} '{lbl}'")
    elif act == "NEW_PROJECT_FOLDER":
        parent_id = w.get("parent_id", state.selected_project_folder)
        fld, msg = project_folders.create_folder(scene, parent_id=parent_id)
        state.selected_project_folder = fld["id"]
        state.set_status(msg)
    elif act == "DELETE_PROJECT_FOLDER":
        fid = w.get("folder_id", state.selected_project_folder)
        if fid:
            _ok, msg = project_folders.delete_folder(scene, fid)
            if state.selected_project_folder == fid:
                state.selected_project_folder = ""
            state.set_status(msg)
    elif act == "SELECT_PROJECT_ROOT":
        state.selected_project_folder = ""
    elif act == "SHOW_SHORTCUTS":
        bpy.ops.motion_layers.show_shortcuts("INVOKE_DEFAULT")
    elif act == "EXIT_STUDIO":
        from . import workspace_ui
        workspace_ui.exit_motion_studio(context)

    if act in _UNDOABLE_BUTTON_ACTIONS:
        layer_manager.push_undo_step(f"Motion Studio: {act.replace('_', ' ').title()}")


_UNDOABLE_BUTTON_ACTIONS = {
    "ADD_LAYER", "DELETE_LAYER", "DUPLICATE_LAYER", "SPLIT_LAYER",
    "ADD_EFFECT", "REMOVE_EFFECT", "MOVE_EFFECT", "TOGGLE_EFFECT", "RESET_EFFECT",
    "ADD_MASK", "REMOVE_MASK", "TOGGLE_MASK", "TOGGLE_MASK_INVERT",
    "CONVERT_MASK_FREEFORM", "KEYFRAME_MASK_PATH", "CYCLE_MASK_MODE",
    "APPLY_PRESET", "ALIGN_LAYER", "RESET_TRANSFORM", "TOGGLE_STOPWATCH",
    "TOGGLE_SCALE_LINK", "TOGGLE_FILL", "TOGGLE_STROKE", "TOGGLE_TEXT_ANIM",
    "SET_TEXT_ALIGN", "TOGGLE_TEXT_STYLE", "SET_COLOR_DEPTH", "NEW_COMP", "DELETE_COMP",
    "NEST_COMP", "PRECOMPOSE_LAYER", "NEW_PROJECT_FOLDER", "DELETE_PROJECT_FOLDER",
    "EASY_EASE",
}
