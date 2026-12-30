# SPDX-License-Identifier: GPL-3.0-or-later
"""Native pure-Python SVG vector logo importer for MotionLayers.

Parses SVG 1.1 / 2.0 files (<path>, <rect>, <circle>, <ellipse>, <polygon>,
<polyline>, <line>, <g>, <defs>, <use>, <style>, gradients, nested transforms,
and compound paths with holes) and builds crisp, resolution-independent Blender
2D Curve objects ready for 2D/3D animation, extrusion, effects, and masking.
"""

import math
import os
import re
import xml.etree.ElementTree as ET
import bpy


# ---------------------------------------------------------------------------
# Color Parsing (sRGB -> Linear RGB for Blender Shader Nodes)
# ---------------------------------------------------------------------------

_CSS_COLORS = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "lime": (0, 255, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "cyan": (0, 255, 255),
    "aqua": (0, 255, 255),
    "magenta": (255, 0, 255),
    "fuchsia": (255, 0, 255),
    "silver": (192, 192, 192),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169),
    "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211),
    "dimgray": (105, 105, 105),
    "maroon": (128, 0, 0),
    "olive": (128, 128, 0),
    "purple": (128, 0, 128),
    "teal": (0, 128, 128),
    "navy": (0, 0, 128),
    "orange": (255, 165, 0),
    "orangered": (255, 69, 0),
    "darkorange": (255, 140, 0),
    "gold": (255, 215, 0),
    "pink": (255, 192, 203),
    "hotpink": (255, 105, 180),
    "deeppink": (255, 20, 147),
    "coral": (255, 127, 80),
    "crimson": (220, 20, 60),
    "tomato": (255, 99, 71),
    "salmon": (250, 128, 114),
    "indigo": (75, 0, 130),
    "violet": (238, 130, 238),
    "plum": (221, 160, 221),
    "orchid": (218, 112, 214),
    "turquoise": (64, 224, 208),
    "skyblue": (135, 206, 235),
    "deepskyblue": (0, 191, 255),
    "dodgerblue": (30, 144, 255),
    "royalblue": (65, 105, 225),
    "steelblue": (70, 130, 180),
    "cornflowerblue": (100, 149, 237),
    "slateblue": (106, 90, 205),
    "slategray": (112, 128, 144),
    "slategrey": (112, 128, 144),
    "midnightblue": (25, 25, 112),
    "forestgreen": (34, 139, 34),
    "seagreen": (46, 139, 87),
    "limegreen": (50, 205, 50),
    "springgreen": (0, 255, 127),
    "brown": (165, 42, 42),
    "sienna": (160, 82, 45),
    "chocolate": (210, 105, 30),
    "tan": (210, 180, 140),
    "beige": (245, 245, 220),
    "ivory": (255, 255, 240),
    "whitesmoke": (245, 245, 245),
    "snow": (255, 250, 250),
}

_KAPPA = 0.5522847498307936


def srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _hsl_to_rgb(h: float, s: float, l: float) -> tuple[float, float, float]:
    h = (h % 360.0) / 360.0
    s = max(0.0, min(1.0, s))
    l = max(0.0, min(1.0, l))
    if s <= 1e-6:
        return (l, l, l)
    q = l * (1.0 + s) if l < 0.5 else l + s - l * s
    p = 2.0 * l - q

    def _hue(t: float) -> float:
        t = t % 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    return (_hue(h + 1.0 / 3.0), _hue(h), _hue(h - 1.0 / 3.0))


def parse_svg_color(
    raw: str | None,
    gradients: dict | None = None,
    current_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
) -> tuple[float, float, float, float] | None:
    """Parse an SVG color string into linear (r, g, b, a), or None for 'none'."""
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    sl = s.lower()
    if sl == "none":
        return None
    if sl == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    if sl == "currentcolor":
        return current_color

    # url(#gradId)
    m_url = re.match(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", s, re.IGNORECASE)
    if m_url:
        gid = m_url.group(1)
        if gradients and gid in gradients:
            return gradients[gid]
        return (1.0, 1.0, 1.0, 1.0)

    # Hex: #rgb, #rgba, #rrggbb, #rrggbbaa
    if sl.startswith("#"):
        hx = sl[1:]
        try:
            if len(hx) == 3:
                r, g, b = (int(hx[i] * 2, 16) / 255.0 for i in range(3))
                return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0)
            if len(hx) == 4:
                r, g, b, a = (int(hx[i] * 2, 16) / 255.0 for i in range(4))
                return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), a)
            if len(hx) == 6:
                r = int(hx[0:2], 16) / 255.0
                g = int(hx[2:4], 16) / 255.0
                b = int(hx[4:6], 16) / 255.0
                return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0)
            if len(hx) == 8:
                r = int(hx[0:2], 16) / 255.0
                g = int(hx[2:4], 16) / 255.0
                b = int(hx[4:6], 16) / 255.0
                a = int(hx[6:8], 16) / 255.0
                return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), a)
        except ValueError:
            return None

    # rgb(...) / rgba(...)
    m_rgb = re.match(r"rgba?\(\s*([^)]+)\s*\)", sl)
    if m_rgb:
        parts = [p.strip() for p in re.split(r"[,/\s]+", m_rgb.group(1).strip()) if p.strip()]
        if len(parts) >= 3:
            try:
                vals = []
                for p in parts[:3]:
                    if p.endswith("%"):
                        vals.append(float(p[:-1]) / 100.0)
                    else:
                        vals.append(float(p) / 255.0)
                a = 1.0
                if len(parts) >= 4:
                    a = float(parts[3][:-1]) / 100.0 if parts[3].endswith("%") else float(parts[3])
                return (
                    srgb_to_linear(vals[0]),
                    srgb_to_linear(vals[1]),
                    srgb_to_linear(vals[2]),
                    max(0.0, min(1.0, a)),
                )
            except ValueError:
                return None

    # hsl(...) / hsla(...)
    m_hsl = re.match(r"hsla?\(\s*([^)]+)\s*\)", sl)
    if m_hsl:
        parts = [p.strip() for p in re.split(r"[,/\s]+", m_hsl.group(1).strip()) if p.strip()]
        if len(parts) >= 3:
            try:
                h = float(re.sub(r"[a-z]+$", "", parts[0]))
                sat = float(parts[1].rstrip("%")) / 100.0
                lit = float(parts[2].rstrip("%")) / 100.0
                a = 1.0
                if len(parts) >= 4:
                    a = float(parts[3][:-1]) / 100.0 if parts[3].endswith("%") else float(parts[3])
                r, g, b = _hsl_to_rgb(h, sat, lit)
                return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), max(0.0, min(1.0, a)))
            except ValueError:
                return None

    if sl in _CSS_COLORS:
        r, g, b = _CSS_COLORS[sl]
        return (srgb_to_linear(r / 255.0), srgb_to_linear(g / 255.0), srgb_to_linear(b / 255.0), 1.0)

    return None


# ---------------------------------------------------------------------------
# 2D Affine Transforms (SVG 6-element matrix: a, b, c, d, e, f)
#   x' = a*x + c*y + e
#   y' = b*x + d*y + f
# ---------------------------------------------------------------------------

MAT_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m1: tuple, m2: tuple) -> tuple:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def mat_apply(m: tuple, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def mat_scale_factor(m: tuple) -> float:
    a, b, c, d, _e, _f = m
    sx = math.hypot(a, b)
    sy = math.hypot(c, d)
    return 0.5 * (sx + sy)


_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _parse_floats(text: str | None) -> list[float]:
    if not text:
        return []
    return [float(m.group(0)) for m in _NUM_RE.finditer(text)]


def _parse_length(val: str | None, default: float = 0.0) -> float:
    if not val:
        return default
    s = val.strip().lower()
    m = _NUM_RE.match(s)
    if not m:
        return default
    num = float(m.group(0))
    unit = s[m.end():].strip()
    if unit == "pt":
        return num * 1.3333333
    if unit == "pc":
        return num * 16.0
    if unit == "mm":
        return num * 3.7795275591
    if unit == "cm":
        return num * 37.795275591
    if unit == "in":
        return num * 96.0
    return num


def parse_transform(attr: str | None) -> tuple:
    if not attr:
        return MAT_IDENTITY
    cur = MAT_IDENTITY
    for name, args_str in _TRANSFORM_RE.findall(attr):
        vals = _parse_floats(args_str)
        cmd = name.strip()
        if cmd == "matrix" and len(vals) >= 6:
            m = tuple(vals[:6])
        elif cmd == "translate" and len(vals) >= 1:
            tx = vals[0]
            ty = vals[1] if len(vals) >= 2 else 0.0
            m = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif cmd == "scale" and len(vals) >= 1:
            sx = vals[0]
            sy = vals[1] if len(vals) >= 2 else sx
            m = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif cmd == "rotate" and len(vals) >= 1:
            rad = math.radians(vals[0])
            cs, sn = math.cos(rad), math.sin(rad)
            rot = (cs, sn, -sn, cs, 0.0, 0.0)
            if len(vals) >= 3:
                cx, cy = vals[1], vals[2]
                m = mat_mul(
                    mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy), rot),
                    (1.0, 0.0, 0.0, 1.0, -cx, -cy),
                )
            else:
                m = rot
        elif cmd == "skewX" and len(vals) >= 1:
            m = (1.0, 0.0, math.tan(math.radians(vals[0])), 1.0, 0.0, 0.0)
        elif cmd == "skewY" and len(vals) >= 1:
            m = (1.0, math.tan(math.radians(vals[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        cur = mat_mul(cur, m)
    return cur


# ---------------------------------------------------------------------------
# SVG Path Data ('d') Parser -> List of Cubic Bezier Subpaths
# Each subpath: (segments, closed)
# Each segment: (p0, c1, c2, p3) where each point is (x, y)
# ---------------------------------------------------------------------------

_PATH_CMD_RE = re.compile(r"[MmZzLlHhVvCcSsQqTtAa]|[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _arc_to_cubics(
    x1: float, y1: float,
    rx: float, ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    x2: float, y2: float,
) -> list[tuple]:
    """Convert an SVG elliptical arc (A/a) into 1..4 cubic Bezier segments (W3C F.6.5)."""
    if abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9:
        return []
    rx = abs(rx)
    ry = abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        p0, p3 = (x1, y1), (x2, y2)
        c1 = (x1 + (x2 - x1) / 3.0, y1 + (y2 - y1) / 3.0)
        c2 = (x1 + 2.0 * (x2 - x1) / 3.0, y1 + 2.0 * (y2 - y1) / 3.0)
        return [(p0, c1, c2, p3)]

    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)

    dx2 = (x1 - x2) * 0.5
    dy2 = (y1 - y2) * 0.5
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    rx_sq = rx * rx
    ry_sq = ry * ry
    x1p_sq = x1p * x1p
    y1p_sq = y1p * y1p

    lam = x1p_sq / rx_sq + y1p_sq / ry_sq
    if lam > 1.0:
        scale = math.sqrt(lam)
        rx *= scale
        ry *= scale
        rx_sq = rx * rx
        ry_sq = ry * ry

    num = max(0.0, rx_sq * ry_sq - rx_sq * y1p_sq - ry_sq * x1p_sq)
    den = rx_sq * y1p_sq + ry_sq * x1p_sq
    coef = math.sqrt(num / den) if den > 1e-12 else 0.0
    if large_arc == sweep:
        coef = -coef

    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)

    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) * 0.5

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = math.hypot(ux, uy) * math.hypot(vx, vy)
        ang = math.acos(max(-1.0, min(1.0, dot / max(1e-12, mag))))
        if ux * vy - uy * vx < 0.0:
            ang = -ang
        return ang

    vx1 = (x1p - cxp) / rx
    vy1 = (y1p - cyp) / ry
    vx2 = (-x1p - cxp) / rx
    vy2 = (-y1p - cyp) / ry

    theta1 = _vec_angle(1.0, 0.0, vx1, vy1)
    dtheta = _vec_angle(vx1, vy1, vx2, vy2)
    if sweep == 0 and dtheta > 0.0:
        dtheta -= 2.0 * math.pi
    elif sweep == 1 and dtheta < 0.0:
        dtheta += 2.0 * math.pi

    n_segs = max(1, int(math.ceil(abs(dtheta) / (math.pi * 0.5))))
    dt = dtheta / n_segs
    alpha = (4.0 / 3.0) * math.tan(dt * 0.25)

    def _map_pt(ux: float, uy: float) -> tuple[float, float]:
        return (
            cos_p * rx * ux - sin_p * ry * uy + cx,
            sin_p * rx * ux + cos_p * ry * uy + cy,
        )

    segs = []
    t = theta1
    for _ in range(n_segs):
        t2 = t + dt
        ct1, st1 = math.cos(t), math.sin(t)
        ct2, st2 = math.cos(t2), math.sin(t2)
        p0 = _map_pt(ct1, st1)
        c1 = _map_pt(ct1 - alpha * st1, st1 + alpha * ct1)
        c2 = _map_pt(ct2 + alpha * st2, st2 - alpha * ct2)
        p3 = _map_pt(ct2, st2)
        segs.append((p0, c1, c2, p3))
        t = t2
    return segs


def _line_seg(p0: tuple, p3: tuple) -> tuple:
    x0, y0 = p0
    x3, y3 = p3
    return (
        p0,
        (x0 + (x3 - x0) / 3.0, y0 + (y3 - y0) / 3.0),
        (x0 + 2.0 * (x3 - x0) / 3.0, y0 + 2.0 * (y3 - y0) / 3.0),
        p3,
    )


def _quad_to_cubic(p0: tuple, qp: tuple, p3: tuple) -> tuple:
    c1 = (p0[0] + (2.0 / 3.0) * (qp[0] - p0[0]), p0[1] + (2.0 / 3.0) * (qp[1] - p0[1]))
    c2 = (p3[0] + (2.0 / 3.0) * (qp[0] - p3[0]), p3[1] + (2.0 / 3.0) * (qp[1] - p3[1]))
    return (p0, c1, c2, p3)


def parse_path_d(d: str) -> list[tuple[list[tuple], bool]]:
    """Parse an SVG path 'd' attribute into cubic Bezier subpaths [(segments, closed), ...]."""
    if not d:
        return []
    tokens = _PATH_CMD_RE.findall(d)
    if not tokens:
        return []

    subpaths = []
    cur_segs = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl = None
    last_cmd = ""
    i = 0
    n = len(tokens)
    cmd = ""

    def _is_cmd(tok: str) -> bool:
        return len(tok) == 1 and tok.isalpha()

    def _next_float() -> float:
        nonlocal i
        val = float(tokens[i])
        i += 1
        return val

    def _next_flag() -> int:
        """SVG arc flags can be compacted like '01' or '10' without whitespace."""
        nonlocal i
        tok = tokens[i]
        if tok in ("0", "1"):
            i += 1
            return int(tok)
        if len(tok) > 1 and tok[0] in ("0", "1"):
            flag = int(tok[0])
            tokens[i] = tok[1:]
            return flag
        i += 1
        return 1 if float(tok) != 0.0 else 0

    while i < n:
        if _is_cmd(tokens[i]):
            cmd = tokens[i]
            i += 1
        elif not cmd:
            i += 1
            continue

        if cmd in ("Z", "z"):
            if cur_segs or (abs(cx - sx) > 1e-6 or abs(cy - sy) > 1e-6):
                if abs(cx - sx) > 1e-6 or abs(cy - sy) > 1e-6:
                    cur_segs.append(_line_seg((cx, cy), (sx, sy)))
                subpaths.append((cur_segs, True))
                cur_segs = []
            cx, cy = sx, sy
            last_ctrl = None
            last_cmd = cmd
            cmd = ""
            continue

        if cmd in ("M", "m"):
            if cur_segs:
                subpaths.append((cur_segs, False))
                cur_segs = []
            if i + 1 >= n:
                break
            x, y = _next_float(), _next_float()
            if cmd == "m":
                x += cx
                y += cy
            cx, cy = x, y
            sx, sy = x, y
            last_ctrl = None
            last_cmd = cmd
            cmd = "L" if cmd == "M" else "l"
            continue

        if cmd in ("L", "l"):
            if i + 1 >= n:
                break
            x, y = _next_float(), _next_float()
            if cmd == "l":
                x += cx
                y += cy
            if abs(x - cx) > 1e-9 or abs(y - cy) > 1e-9:
                cur_segs.append(_line_seg((cx, cy), (x, y)))
            cx, cy = x, y
            last_ctrl = None
            last_cmd = cmd

        elif cmd in ("H", "h"):
            if i >= n:
                break
            x = _next_float()
            if cmd == "h":
                x += cx
            if abs(x - cx) > 1e-9:
                cur_segs.append(_line_seg((cx, cy), (x, cy)))
            cx = x
            last_ctrl = None
            last_cmd = cmd

        elif cmd in ("V", "v"):
            if i >= n:
                break
            y = _next_float()
            if cmd == "v":
                y += cy
            if abs(y - cy) > 1e-9:
                cur_segs.append(_line_seg((cx, cy), (cx, y)))
            cy = y
            last_ctrl = None
            last_cmd = cmd

        elif cmd in ("C", "c"):
            if i + 5 >= n:
                break
            x1, y1 = _next_float(), _next_float()
            x2, y2 = _next_float(), _next_float()
            x3, y3 = _next_float(), _next_float()
            if cmd == "c":
                x1 += cx; y1 += cy
                x2 += cx; y2 += cy
                x3 += cx; y3 += cy
            cur_segs.append(((cx, cy), (x1, y1), (x2, y2), (x3, y3)))
            last_ctrl = (x2, y2)
            cx, cy = x3, y3
            last_cmd = cmd

        elif cmd in ("S", "s"):
            if i + 3 >= n:
                break
            if last_cmd in ("C", "c", "S", "s") and last_ctrl is not None:
                x1 = 2.0 * cx - last_ctrl[0]
                y1 = 2.0 * cy - last_ctrl[1]
            else:
                x1, y1 = cx, cy
            x2, y2 = _next_float(), _next_float()
            x3, y3 = _next_float(), _next_float()
            if cmd == "s":
                x2 += cx; y2 += cy
                x3 += cx; y3 += cy
            cur_segs.append(((cx, cy), (x1, y1), (x2, y2), (x3, y3)))
            last_ctrl = (x2, y2)
            cx, cy = x3, y3
            last_cmd = cmd

        elif cmd in ("Q", "q"):
            if i + 3 >= n:
                break
            qx, qy = _next_float(), _next_float()
            x3, y3 = _next_float(), _next_float()
            if cmd == "q":
                qx += cx; qy += cy
                x3 += cx; y3 += cy
            cur_segs.append(_quad_to_cubic((cx, cy), (qx, qy), (x3, y3)))
            last_ctrl = (qx, qy)
            cx, cy = x3, y3
            last_cmd = cmd

        elif cmd in ("T", "t"):
            if i + 1 >= n:
                break
            if last_cmd in ("Q", "q", "T", "t") and last_ctrl is not None:
                qx = 2.0 * cx - last_ctrl[0]
                qy = 2.0 * cy - last_ctrl[1]
            else:
                qx, qy = cx, cy
            x3, y3 = _next_float(), _next_float()
            if cmd == "t":
                x3 += cx; y3 += cy
            cur_segs.append(_quad_to_cubic((cx, cy), (qx, qy), (x3, y3)))
            last_ctrl = (qx, qy)
            cx, cy = x3, y3
            last_cmd = cmd

        elif cmd in ("A", "a"):
            if i + 4 >= n:
                break
            rx = _next_float()
            ry = _next_float()
            rot = _next_float()
            large_arc = _next_flag()
            sweep = _next_flag()
            if i + 1 >= n:
                break
            x2, y2 = _next_float(), _next_float()
            if cmd == "a":
                x2 += cx
                y2 += cy
            cur_segs.extend(_arc_to_cubics(cx, cy, rx, ry, rot, large_arc, sweep, x2, y2))
            cx, cy = x2, y2
            last_ctrl = None
            last_cmd = cmd
        else:
            break

    if cur_segs:
        subpaths.append((cur_segs, False))
    return subpaths


# ---------------------------------------------------------------------------
# Basic SVG Primitives -> Cubic Bezier Subpaths
# ---------------------------------------------------------------------------

def _rect_subpaths(x: float, y: float, w: float, h: float, rx: float = 0.0, ry: float = 0.0):
    if w <= 1e-6 or h <= 1e-6:
        return []
    rx = min(max(0.0, rx), w * 0.5)
    ry = min(max(0.0, ry), h * 0.5)
    if rx <= 1e-6 and ry <= 1e-6:
        p0, p1, p2, p3 = (x, y), (x + w, y), (x + w, y + h), (x, y + h)
        return [([_line_seg(p0, p1), _line_seg(p1, p2), _line_seg(p2, p3), _line_seg(p3, p0)], True)]
    if rx <= 1e-6:
        rx = ry
    if ry <= 1e-6:
        ry = rx
    kx, ky = rx * _KAPPA, ry * _KAPPA
    segs = [
        _line_seg((x + rx, y), (x + w - rx, y)),
        ((x + w - rx, y), (x + w - rx + kx, y), (x + w, y + ry - ky), (x + w, y + ry)),
        _line_seg((x + w, y + ry), (x + w, y + h - ry)),
        ((x + w, y + h - ry), (x + w, y + h - ry + ky), (x + w - rx + kx, y + h), (x + w - rx, y + h)),
        _line_seg((x + w - rx, y + h), (x + rx, y + h)),
        ((x + rx, y + h), (x + rx - kx, y + h), (x, y + h - ry + ky), (x, y + h - ry)),
        _line_seg((x, y + h - ry), (x, y + ry)),
        ((x, y + ry), (x, y + ry - ky), (x + rx - kx, y), (x + rx, y)),
    ]
    return [(segs, True)]


def _ellipse_subpaths(cx: float, cy: float, rx: float, ry: float):
    if rx <= 1e-6 or ry <= 1e-6:
        return []
    kx, ky = rx * _KAPPA, ry * _KAPPA
    segs = [
        ((cx + rx, cy), (cx + rx, cy + ky), (cx + kx, cy + ry), (cx, cy + ry)),
        ((cx, cy + ry), (cx - kx, cy + ry), (cx - rx, cy + ky), (cx - rx, cy)),
        ((cx - rx, cy), (cx - rx, cy - ky), (cx - kx, cy - ry), (cx, cy - ry)),
        ((cx, cy - ry), (cx + kx, cy - ry), (cx + rx, cy - ky), (cx + rx, cy)),
    ]
    return [(segs, True)]


def _poly_subpaths(points_str: str, closed: bool):
    vals = _parse_floats(points_str)
    if len(vals) < 4:
        return []
    pts = [(vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 2)]
    segs = [_line_seg(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    if closed and len(pts) >= 3:
        if abs(pts[-1][0] - pts[0][0]) > 1e-6 or abs(pts[-1][1] - pts[0][1]) > 1e-6:
            segs.append(_line_seg(pts[-1], pts[0]))
    return [(segs, closed)]


# ---------------------------------------------------------------------------
# SVG Document Parser (XML + CSS <style> + <defs>/<use> + Gradients)
# ---------------------------------------------------------------------------

def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _parse_inline_style(style_str: str | None) -> dict[str, str]:
    out = {}
    if not style_str:
        return out
    for decl in style_str.split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k:
                out[k] = v
    return out


def _parse_css_rules(css_text: str) -> dict[str, dict[str, str]]:
    """Parse simple CSS rules (.class, #id, tag) from <style> blocks."""
    rules = {}
    if not css_text:
        return rules
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned):
        selectors = [s.strip() for s in m.group(1).split(",") if s.strip()]
        decls = _parse_inline_style(m.group(2))
        if not decls:
            continue
        for sel in selectors:
            if sel not in rules:
                rules[sel] = {}
            rules[sel].update(decls)
    return rules


def _get_href(elem) -> str | None:
    for k, v in elem.attrib.items():
        if k == "href" or k.endswith("}href"):
            return v.strip()
    return None


def parse_svg_file(filepath: str) -> dict:
    """Parse an SVG file into normalized shape records, viewBox, and document metadata.

    Returns dict:
        {
            "name": str,
            "viewbox": (min_x, min_y, width, height),
            "shapes": [
                {
                    "name": str,
                    "subpaths": [(segs, closed), ...],   # already in SVG document space
                    "fill": (r, g, b, a) | None,
                    "stroke": (r, g, b, a) | None,
                    "stroke_width": float,
                }, ...
            ]
        }
    """
    tree = ET.parse(filepath)
    root = tree.getroot()
    return parse_svg_root(root, name=os.path.splitext(os.path.basename(filepath))[0])


def parse_svg_string(svg_text: str, name: str = "SVG_Logo") -> dict:
    """Parse an SVG XML string directly (useful for testing and clipboard/inline SVGs)."""
    root = ET.fromstring(svg_text)
    return parse_svg_root(root, name=name)


def parse_svg_root(root, name: str = "SVG_Logo") -> dict:
    # 1. Collect <style> rules, id->elem map, and gradient representative colors
    css_rules: dict[str, dict[str, str]] = {}
    id_map: dict[str, ET.Element] = {}
    raw_gradients: dict[str, tuple[str | None, list[tuple[float, str, float]]]] = {}

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        eid = elem.attrib.get("id")
        if eid:
            id_map[eid] = elem
        if tag == "style" and elem.text:
            for sel, decls in _parse_css_rules(elem.text).items():
                css_rules.setdefault(sel, {}).update(decls)
        elif tag in ("lineargradient", "radialgradient") and eid:
            href = _get_href(elem)
            ref_id = href[1:] if (href and href.startswith("#")) else None
            stops = []
            for ch in elem:
                if _local_tag(ch.tag) == "stop":
                    st_style = _parse_inline_style(ch.attrib.get("style"))
                    sc = st_style.get("stop-color") or ch.attrib.get("stop-color")
                    so_raw = st_style.get("stop-opacity") or ch.attrib.get("stop-opacity") or "1"
                    try:
                        so = float(so_raw)
                    except ValueError:
                        so = 1.0
                    off_raw = ch.attrib.get("offset", "0").strip()
                    try:
                        off = float(off_raw[:-1]) / 100.0 if off_raw.endswith("%") else float(off_raw)
                    except ValueError:
                        off = 0.0
                    if sc:
                        stops.append((off, sc, max(0.0, min(1.0, so))))
            raw_gradients[eid] = (ref_id, stops)

    gradients: dict[str, tuple[float, float, float, float]] = {}
    for gid in raw_gradients:
        visited = set()
        cur_id = gid
        stops = []
        while cur_id and cur_id not in visited and cur_id in raw_gradients:
            visited.add(cur_id)
            ref_id, cur_stops = raw_gradients[cur_id]
            if cur_stops:
                stops = cur_stops
                break
            cur_id = ref_id
        if stops:
            # Blend stops or pick middle representative stop color
            parsed_stops = []
            for _off, sc, so in stops:
                rgba = parse_svg_color(sc)
                if rgba is not None:
                    parsed_stops.append((rgba[0], rgba[1], rgba[2], rgba[3] * so))
            if parsed_stops:
                n_st = len(parsed_stops)
                gradients[gid] = (
                    sum(c[0] for c in parsed_stops) / n_st,
                    sum(c[1] for c in parsed_stops) / n_st,
                    sum(c[2] for c in parsed_stops) / n_st,
                    sum(c[3] for c in parsed_stops) / n_st,
                )

    # 2. Walk SVG tree with inherited style & transform stack
    base_style = {
        "fill": "#000000",
        "fill-opacity": "1",
        "stroke": "none",
        "stroke-width": "1",
        "stroke-opacity": "1",
        "opacity": "1",
        "color": "#000000",
        "display": "inline",
        "visibility": "visible",
    }

    shapes: list[dict] = []

    def _compute_style(elem, parent_style: dict[str, str]) -> dict[str, str]:
        st = dict(parent_style)
        # Opacity multiplies down the hierarchy (don't inherit raw string directly)
        parent_op = float(parent_style.get("_accum_opacity", "1.0"))
        st["opacity"] = "1"
        tag = _local_tag(elem.tag)

        # Apply CSS rules: tag -> .class -> #id
        if tag in css_rules:
            st.update(css_rules[tag])
        cls_attr = elem.attrib.get("class", "")
        for cls in cls_attr.split():
            key = f".{cls}"
            if key in css_rules:
                st.update(css_rules[key])
        eid = elem.attrib.get("id", "")
        if eid and f"#{eid}" in css_rules:
            st.update(css_rules[f"#{eid}"])

        # Presentation attributes
        for attr_k in (
            "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity",
            "opacity", "color", "display", "visibility",
        ):
            if attr_k in elem.attrib:
                st[attr_k] = elem.attrib[attr_k]

        # Inline style="" has highest precedence
        st.update(_parse_inline_style(elem.attrib.get("style")))

        try:
            own_op = max(0.0, min(1.0, float(st.get("opacity", "1"))))
        except ValueError:
            own_op = 1.0
        st["_accum_opacity"] = str(parent_op * own_op)
        return st

    def _transform_subpaths(subpaths, mat):
        out = []
        for segs, closed in subpaths:
            t_segs = []
            for p0, c1, c2, p3 in segs:
                t_segs.append((
                    mat_apply(mat, p0[0], p0[1]),
                    mat_apply(mat, c1[0], c1[1]),
                    mat_apply(mat, c2[0], c2[1]),
                    mat_apply(mat, p3[0], p3[1]),
                ))
            if t_segs:
                out.append((t_segs, closed))
        return out

    def _walk(elem, parent_mat: tuple, parent_style: dict[str, str], depth: int = 0) -> None:
        if depth > 64:
            return
        tag = _local_tag(elem.tag)
        if tag in ("defs", "style", "metadata", "title", "desc", "clippath", "mask", "filter", "lineargradient", "radialgradient", "symbol"):
            return

        st = _compute_style(elem, parent_style)
        if st.get("display", "").strip().lower() == "none":
            return

        local_mat = parse_transform(elem.attrib.get("transform"))
        mat = mat_mul(parent_mat, local_mat)

        if tag == "use":
            href = _get_href(elem)
            if href and href.startswith("#"):
                target = id_map.get(href[1:])
                if target is not None:
                    ux = _parse_length(elem.attrib.get("x"), 0.0)
                    uy = _parse_length(elem.attrib.get("y"), 0.0)
                    use_mat = mat_mul(mat, (1.0, 0.0, 0.0, 1.0, ux, uy))
                    _walk(target, use_mat, st, depth + 1)
            return

        if tag in ("svg", "g", "a", "switch"):
            if tag == "svg" and depth > 0:
                ux = _parse_length(elem.attrib.get("x"), 0.0)
                uy = _parse_length(elem.attrib.get("y"), 0.0)
                if ux != 0.0 or uy != 0.0:
                    mat = mat_mul(mat, (1.0, 0.0, 0.0, 1.0, ux, uy))
            for ch in elem:
                _walk(ch, mat, st, depth + 1)
            return

        if st.get("visibility", "").strip().lower() in ("hidden", "collapse"):
            return

        subpaths = []
        if tag == "path":
            subpaths = parse_path_d(elem.attrib.get("d", ""))
        elif tag == "rect":
            x = _parse_length(elem.attrib.get("x"), 0.0)
            y = _parse_length(elem.attrib.get("y"), 0.0)
            w = _parse_length(elem.attrib.get("width"), 0.0)
            h = _parse_length(elem.attrib.get("height"), 0.0)
            rx = _parse_length(elem.attrib.get("rx"), 0.0)
            ry = _parse_length(elem.attrib.get("ry"), 0.0)
            subpaths = _rect_subpaths(x, y, w, h, rx, ry)
        elif tag == "circle":
            cx = _parse_length(elem.attrib.get("cx"), 0.0)
            cy = _parse_length(elem.attrib.get("cy"), 0.0)
            r = _parse_length(elem.attrib.get("r"), 0.0)
            subpaths = _ellipse_subpaths(cx, cy, r, r)
        elif tag == "ellipse":
            cx = _parse_length(elem.attrib.get("cx"), 0.0)
            cy = _parse_length(elem.attrib.get("cy"), 0.0)
            rx = _parse_length(elem.attrib.get("rx"), 0.0)
            ry = _parse_length(elem.attrib.get("ry"), 0.0)
            subpaths = _ellipse_subpaths(cx, cy, rx, ry)
        elif tag == "polygon":
            subpaths = _poly_subpaths(elem.attrib.get("points", ""), closed=True)
        elif tag == "polyline":
            subpaths = _poly_subpaths(elem.attrib.get("points", ""), closed=False)
        elif tag == "line":
            x1 = _parse_length(elem.attrib.get("x1"), 0.0)
            y1 = _parse_length(elem.attrib.get("y1"), 0.0)
            x2 = _parse_length(elem.attrib.get("x2"), 0.0)
            y2 = _parse_length(elem.attrib.get("y2"), 0.0)
            if abs(x2 - x1) > 1e-6 or abs(y2 - y1) > 1e-6:
                subpaths = [([_line_seg((x1, y1), (x2, y2))], False)]

        if not subpaths:
            return

        accum_op = float(st.get("_accum_opacity", "1.0"))
        cur_col = parse_svg_color(st.get("color", "#000000"), gradients) or (0.0, 0.0, 0.0, 1.0)

        fill_rgba = parse_svg_color(st.get("fill", "#000000"), gradients, cur_col)
        if fill_rgba is not None:
            try:
                fop = max(0.0, min(1.0, float(st.get("fill-opacity", "1"))))
            except ValueError:
                fop = 1.0
            a = fill_rgba[3] * fop * accum_op
            fill_rgba = (fill_rgba[0], fill_rgba[1], fill_rgba[2], a) if a > 0.002 else None

        stroke_rgba = parse_svg_color(st.get("stroke", "none"), gradients, cur_col)
        sw = _parse_length(st.get("stroke-width"), 1.0) * mat_scale_factor(mat)
        if stroke_rgba is not None and sw > 1e-5:
            try:
                sop = max(0.0, min(1.0, float(st.get("stroke-opacity", "1"))))
            except ValueError:
                sop = 1.0
            a = stroke_rgba[3] * sop * accum_op
            stroke_rgba = (stroke_rgba[0], stroke_rgba[1], stroke_rgba[2], a) if a > 0.002 else None
        else:
            stroke_rgba = None

        if fill_rgba is None and stroke_rgba is None:
            return

        t_subpaths = _transform_subpaths(subpaths, mat)
        if not t_subpaths:
            return

        shape_name = elem.attrib.get("id") or f"{tag}_{len(shapes) + 1:02d}"
        shapes.append({
            "name": shape_name,
            "subpaths": t_subpaths,
            "fill": fill_rgba,
            "stroke": stroke_rgba,
            "stroke_width": sw,
        })

    _walk(root, MAT_IDENTITY, base_style, depth=0)

    # 3. Determine viewBox (explicit viewBox -> width/height -> geometry bbox)
    vb_vals = _parse_floats(root.attrib.get("viewBox") or root.attrib.get("viewbox"))
    if len(vb_vals) >= 4 and vb_vals[2] > 1e-6 and vb_vals[3] > 1e-6:
        viewbox = (vb_vals[0], vb_vals[1], vb_vals[2], vb_vals[3])
    else:
        w_attr = _parse_length(root.attrib.get("width"), 0.0)
        h_attr = _parse_length(root.attrib.get("height"), 0.0)
        if w_attr > 1e-6 and h_attr > 1e-6:
            viewbox = (0.0, 0.0, w_attr, h_attr)
        else:
            xs, ys = [], []
            for sh in shapes:
                for segs, _cl in sh["subpaths"]:
                    for p0, c1, c2, p3 in segs:
                        for pt in (p0, c1, c2, p3):
                            xs.append(pt[0])
                            ys.append(pt[1])
            if xs and ys:
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                viewbox = (min_x, min_y, max(1.0, max_x - min_x), max(1.0, max_y - min_y))
            else:
                viewbox = (0.0, 0.0, 100.0, 100.0)

    return {
        "name": name,
        "viewbox": viewbox,
        "shapes": shapes,
    }


# ---------------------------------------------------------------------------
# Blender 2D Curve Geometry & Material Builder
# ---------------------------------------------------------------------------

def get_svg_child_objects(layer) -> list[bpy.types.Object]:
    """Return sorted child Curve objects belonging to an SVG vector layer."""
    prefix = f"ML_SVG_{layer.uid}_"
    objs = [o for o in bpy.data.objects if o.name.startswith(prefix)]
    objs.sort(key=lambda o: o.get("ml_svg_order", 0))
    return objs


def clear_svg_child_objects(layer) -> None:
    """Remove all child Curve objects owned by an SVG layer."""
    for obj in get_svg_child_objects(layer):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and getattr(data, "users", 0) == 0:
            try:
                bpy.data.curves.remove(data)
            except Exception:
                pass


def _populate_curve_from_subpaths(
    curve_data,
    subpaths: list[tuple[list[tuple], bool]],
    cx: float,
    cy: float,
    scale: float,
) -> None:
    """Write cubic Bezier subpaths into a Blender Curve datablock (Y-flipped to Blender +Y up)."""
    def _to_3d(pt: tuple[float, float]) -> tuple[float, float, float]:
        return ((pt[0] - cx) * scale, -(pt[1] - cy) * scale, 0.0)

    for segs, closed in subpaths:
        if not segs:
            continue
        # Remove degenerate zero-length closing segment if cyclic
        eff_segs = list(segs)
        if closed and len(eff_segs) > 1:
            last_p0, _lc1, _lc2, last_p3 = eff_segs[-1]
            if abs(last_p0[0] - last_p3[0]) < 1e-6 and abs(last_p0[1] - last_p3[1]) < 1e-6:
                eff_segs.pop()

        num_pts = len(eff_segs) if closed else (len(eff_segs) + 1)
        if num_pts < 2:
            continue

        spline = curve_data.splines.new("BEZIER")
        if num_pts > 1:
            spline.bezier_points.add(num_pts - 1)
        spline.use_cyclic_u = bool(closed)

        pts = spline.bezier_points
        for idx, (p0, c1, c2, p3) in enumerate(eff_segs):
            bp = pts[idx]
            bp.handle_left_type = "FREE"
            bp.handle_right_type = "FREE"
            bp.co = _to_3d(p0)
            bp.handle_right = _to_3d(c1)
            if idx == 0 and not closed:
                bp.handle_left = bp.co
            next_idx = (idx + 1) % num_pts
            bp_next = pts[next_idx]
            bp_next.handle_left_type = "FREE"
            bp_next.handle_right_type = "FREE"
            bp_next.handle_left = _to_3d(c2)
            if not closed and idx == len(eff_segs) - 1:
                bp_next.co = _to_3d(p3)
                bp_next.handle_right = bp_next.co


def sync_svg_extrude(layer) -> None:
    """Apply svg_extrude and svg_bevel to all Curve children of an SVG layer."""
    extrude = max(0.0, float(getattr(layer, "svg_extrude", 0.0)))
    bevel = max(0.0, float(getattr(layer, "svg_bevel", 0.0)))
    targets = get_svg_child_objects(layer)
    if layer.object_ref is not None and getattr(layer.object_ref, "type", "") == "CURVE":
        targets.append(layer.object_ref)
    for obj in targets:
        if getattr(obj, "type", "") != "CURVE" or obj.data is None:
            continue
        is_stroke = bool(obj.get("ml_svg_is_stroke", False))
        if not is_stroke:
            obj.data.extrude = extrude
            obj.data.bevel_depth = bevel


def _create_svg_curve_object(
    coll,
    parent_obj,
    name: str,
    subpaths: list,
    cx: float,
    cy: float,
    scale: float,
    rgba: tuple[float, float, float, float],
    order: int,
    is_stroke: bool = False,
    stroke_width_svg: float = 0.0,
    extrude: float = 0.0,
    bevel: float = 0.0,
) -> bpy.types.Object:
    cdata = bpy.data.curves.new(name=name, type="CURVE")
    cdata.dimensions = "2D"
    cdata.resolution_u = 16
    if is_stroke:
        cdata.fill_mode = "NONE"
        cdata.bevel_depth = max(0.001, stroke_width_svg * scale * 0.5)
        cdata.bevel_resolution = 4
    else:
        cdata.fill_mode = "BOTH"
        cdata.extrude = max(0.0, extrude)
        cdata.bevel_depth = max(0.0, bevel)

    _populate_curve_from_subpaths(cdata, subpaths, cx, cy, scale)

    cobj = bpy.data.objects.new(name, cdata)
    coll.objects.link(cobj)
    cobj.parent = parent_obj
    # Tiny painter's-order Z offset prevents Z-fighting on overlapping SVG shapes
    cobj.location = (0.0, 0.0, order * 0.00025)
    if is_stroke:
        cobj.scale = (1.0, 1.0, 0.0)
    cobj["ml_svg_order"] = int(order)
    cobj["ml_svg_color"] = [float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3])]
    cobj["ml_svg_is_stroke"] = bool(is_stroke)
    return cobj


def import_svg_into_scene(
    scene: bpy.types.Scene,
    filepath: str,
    separate_layers: bool = False,
    fit_fraction: float = 0.55,
    svg_text_override: str | None = None,
    name_override: str | None = None,
) -> tuple[bool, str, list]:
    """Import an SVG file into the active MotionLayers composition.

    Returns (ok, message, created_layers).
    """
    try:
        if svg_text_override is not None:
            doc = parse_svg_string(svg_text_override, name=name_override or "SVG_Logo")
        else:
            if not filepath or not os.path.isfile(filepath):
                return (False, f"SVG file not found: {filepath}", [])
            doc = parse_svg_file(filepath)
    except Exception as exc:
        return (False, f"Failed to parse SVG: {exc}", [])

    shapes = doc.get("shapes", [])
    if not shapes:
        return (False, "SVG contains no visible vector paths or shapes", [])

    from . import effects_engine, layer_manager

    layer_manager.get_or_create_2d_rig(scene)
    cam = layer_manager.get_comp_camera(scene)
    ml = scene.motion_layers
    fw, fh = layer_manager.compute_frustum_dimensions(
        cam,
        ml.comp_plane_distance,
        scene.render.resolution_x,
        scene.render.resolution_y,
    )

    vx, vy, vw, vh = doc["viewbox"]
    doc_cx = vx + vw * 0.5
    doc_cy = vy + vh * 0.5
    target_w = fw * fit_fraction
    target_h = fh * fit_fraction
    scale = min(target_w / max(1e-4, vw), target_h / max(1e-4, vh))

    coll = layer_manager.get_or_create_collection(scene)
    created_layers = []
    logo_name = name_override or doc.get("name") or "SVG_Logo"

    if not separate_layers:
        layer = layer_manager.create_layer(scene, "SVG", name=logo_name, filepath=filepath or "")
        parent_obj = layer.object_ref
        order = 0
        first_color = None
        for sh in shapes:
            if sh["fill"] is not None:
                if first_color is None:
                    first_color = sh["fill"]
                _create_svg_curve_object(
                    coll,
                    parent_obj,
                    f"ML_SVG_{layer.uid}_{order:03d}",
                    sh["subpaths"],
                    doc_cx,
                    doc_cy,
                    scale,
                    sh["fill"],
                    order=order,
                    is_stroke=False,
                    extrude=float(getattr(layer, "svg_extrude", 0.0)),
                    bevel=float(getattr(layer, "svg_bevel", 0.0)),
                )
                order += 1
            if sh["stroke"] is not None:
                if first_color is None:
                    first_color = sh["stroke"]
                _create_svg_curve_object(
                    coll,
                    parent_obj,
                    f"ML_SVG_{layer.uid}_{order:03d}",
                    sh["subpaths"],
                    doc_cx,
                    doc_cy,
                    scale,
                    sh["stroke"],
                    order=order,
                    is_stroke=True,
                    stroke_width_svg=sh["stroke_width"],
                )
                order += 1

        if first_color is not None:
            layer.solid_color = (first_color[0], first_color[1], first_color[2], 1.0)
        effects_engine.rebuild_layer_material(scene, layer)
        layer_manager.sync_all_visibility(scene)
        created_layers.append(layer)
        return (True, f"Imported SVG '{logo_name}' ({order} vector curve{'s' if order != 1 else ''})", created_layers)

    # Separate layers mode: each SVG shape becomes its own independently animatable SVG layer
    for idx, sh in enumerate(shapes):
        # Compute shape's own center so each layer has a natural centered anchor!
        xs, ys = [], []
        for segs, _cl in sh["subpaths"]:
            for p0, c1, c2, p3 in segs:
                for pt in (p0, c1, c2, p3):
                    xs.append(pt[0])
                    ys.append(pt[1])
        if not xs:
            continue
        sh_cx = 0.5 * (min(xs) + max(xs))
        sh_cy = 0.5 * (min(ys) + max(ys))
        pos_x = (sh_cx - doc_cx) * scale
        pos_y = -(sh_cy - doc_cy) * scale

        layer = layer_manager.create_layer(
            scene,
            "SVG",
            name=f"{logo_name} - {sh['name']}",
            filepath=filepath or "",
        )
        parent_obj = layer.object_ref
        order = 0
        first_color = None
        if sh["fill"] is not None:
            first_color = sh["fill"]
            _create_svg_curve_object(
                coll,
                parent_obj,
                f"ML_SVG_{layer.uid}_{order:03d}",
                sh["subpaths"],
                sh_cx,
                sh_cy,
                scale,
                sh["fill"],
                order=order,
                is_stroke=False,
                extrude=float(getattr(layer, "svg_extrude", 0.0)),
                bevel=float(getattr(layer, "svg_bevel", 0.0)),
            )
            order += 1
        if sh["stroke"] is not None:
            if first_color is None:
                first_color = sh["stroke"]
            _create_svg_curve_object(
                coll,
                parent_obj,
                f"ML_SVG_{layer.uid}_{order:03d}",
                sh["subpaths"],
                sh_cx,
                sh_cy,
                scale,
                sh["stroke"],
                order=order,
                is_stroke=True,
                stroke_width_svg=sh["stroke_width"],
            )
            order += 1

        if first_color is not None:
            layer.solid_color = (first_color[0], first_color[1], first_color[2], 1.0)
        layer.position = (pos_x, pos_y, 0.0)
        layer_manager.sync_layer_transform_to_object(scene, layer)
        effects_engine.rebuild_layer_material(scene, layer)
        created_layers.append(layer)

    layer_manager.sync_all_visibility(scene)
    return (True, f"Imported SVG '{logo_name}' as {len(created_layers)} separate vector layers", created_layers)
