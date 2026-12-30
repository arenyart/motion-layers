# SPDX-License-Identifier: GPL-3.0-or-later
"""Procedural 2D/3D vector shape generation with live Fill, Stroke, and Stroke Trim."""

import math
import bpy


def generate_shape_points(
    shape_kind: str,
    width: float = 2.0,
    height: float = 1.0,
    corner_radius: float = 0.2,
    polygon_sides: int = 6,
    star_inner_ratio: float = 0.45,
) -> tuple[list[tuple[float, float, float]], bool]:
    """Generate clean 2D contour points in XY plane (Z=0) and whether the contour is cyclic.

    Pure math helper (also unit-testable without Blender GUI).
    """
    hw = max(0.01, width * 0.5)
    hh = max(0.01, height * 0.5)

    if shape_kind == "RECT":
        pts = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
        return pts, True

    if shape_kind == "ROUNDED_RECT":
        r = min(max(0.0, corner_radius), hw * 0.98, hh * 0.98)
        if r <= 1e-4:
            return generate_shape_points("RECT", width, height)
        segs = 8
        pts: list[tuple[float, float, float]] = []
        corners = [
            (hw - r, -hh + r, -math.pi * 0.5, 0.0),
            (hw - r, hh - r, 0.0, math.pi * 0.5),
            (-hw + r, hh - r, math.pi * 0.5, math.pi),
            (-hw + r, -hh + r, math.pi, math.pi * 1.5),
        ]
        for cx, cy, a0, a1 in corners:
            for i in range(segs + 1):
                t = i / segs
                ang = a0 + (a1 - a0) * t
                pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r, 0.0))
        return pts, True

    if shape_kind in ("ELLIPSE", "RING"):
        segs = 64
        pts = []
        for i in range(segs):
            ang = (2.0 * math.pi * i) / segs
            pts.append((math.cos(ang) * hw, math.sin(ang) * hh, 0.0))
        return pts, True

    if shape_kind == "POLYGON":
        sides = max(3, int(polygon_sides))
        pts = []
        for i in range(sides):
            ang = math.pi * 0.5 + (2.0 * math.pi * i) / sides
            pts.append((math.cos(ang) * hw, math.sin(ang) * hh, 0.0))
        return pts, True

    if shape_kind == "STAR":
        points_n = max(3, int(polygon_sides))
        inner = max(0.1, min(0.95, star_inner_ratio))
        pts = []
        for i in range(points_n * 2):
            ang = math.pi * 0.5 + (math.pi * i) / points_n
            rad = 1.0 if i % 2 == 0 else inner
            pts.append((math.cos(ang) * hw * rad, math.sin(ang) * hh * rad, 0.0))
        return pts, True

    if shape_kind == "LINE":
        segs = 32
        pts = [(-hw + (2.0 * hw * i) / segs, 0.0, 0.0) for i in range(segs + 1)]
        return pts, False

    if shape_kind == "ARROW":
        shaft_h = hh * 0.35
        head_x = hw * 0.35
        pts = [
            (-hw, -shaft_h, 0.0),
            (head_x, -shaft_h, 0.0),
            (head_x, -hh, 0.0),
            (hw, 0.0, 0.0),
            (head_x, hh, 0.0),
            (head_x, shaft_h, 0.0),
            (-hw, shaft_h, 0.0),
        ]
        return pts, True

    return generate_shape_points("RECT", width, height)


_KAPPA = 0.5522847498307936


def generate_shape_bezier_points(
    shape_kind: str,
    width: float = 2.0,
    height: float = 1.0,
    corner_radius: float = 0.2,
    polygon_sides: int = 6,
    star_inner_ratio: float = 0.45,
) -> tuple[list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], str]], bool]:
    """Generate exact cubic Bezier control points [(co, handle_left, handle_right, handle_type), ...] and cyclic flag."""
    hw = max(0.01, width * 0.5)
    hh = max(0.01, height * 0.5)

    if shape_kind in ("ELLIPSE", "RING"):
        kx = hw * _KAPPA
        ky = hh * _KAPPA
        bpts = [
            ((hw, 0.0, 0.0), (hw, -ky, 0.0), (hw, ky, 0.0), "FREE"),
            ((0.0, hh, 0.0), (kx, hh, 0.0), (-kx, hh, 0.0), "FREE"),
            ((-hw, 0.0, 0.0), (-hw, ky, 0.0), (-hw, -ky, 0.0), "FREE"),
            ((0.0, -hh, 0.0), (-kx, -hh, 0.0), (kx, -hh, 0.0), "FREE"),
        ]
        return bpts, True

    if shape_kind == "ROUNDED_RECT":
        r = min(max(0.0, corner_radius), hw * 0.999, hh * 0.999)
        if r <= 1e-4:
            return generate_shape_bezier_points("RECT", width, height)
        kr = r * _KAPPA
        bpts = [
            # Bottom-right corner arc
            ((hw - r, -hh, 0.0), (hw - r, -hh, 0.0), (hw - r + kr, -hh, 0.0), "FREE"),
            ((hw, -hh + r, 0.0), (hw, -hh + r - kr, 0.0), (hw, -hh + r, 0.0), "FREE"),
            # Top-right corner arc
            ((hw, hh - r, 0.0), (hw, hh - r, 0.0), (hw, hh - r + kr, 0.0), "FREE"),
            ((hw - r, hh, 0.0), (hw - r + kr, hh, 0.0), (hw - r, hh, 0.0), "FREE"),
            # Top-left corner arc
            ((-hw + r, hh, 0.0), (-hw + r, hh, 0.0), (-hw + r - kr, hh, 0.0), "FREE"),
            ((-hw, hh - r, 0.0), (-hw, hh - r + kr, 0.0), (-hw, hh - r, 0.0), "FREE"),
            # Bottom-left corner arc
            ((-hw, -hh + r, 0.0), (-hw, -hh + r, 0.0), (-hw, -hh + r - kr, 0.0), "FREE"),
            ((-hw + r, -hh, 0.0), (-hw + r - kr, -hh, 0.0), (-hw + r, -hh, 0.0), "FREE"),
        ]
        return bpts, True

    if shape_kind == "LINE":
        p0 = (-hw, 0.0, 0.0)
        p1 = (hw, 0.0, 0.0)
        return [(p0, p0, p0, "VECTOR"), (p1, p1, p1, "VECTOR")], False

    pts, cyclic = generate_shape_points(
        shape_kind=shape_kind,
        width=width,
        height=height,
        corner_radius=corner_radius,
        polygon_sides=polygon_sides,
        star_inner_ratio=star_inner_ratio,
    )
    return [(pt, pt, pt, "VECTOR") for pt in pts], cyclic


def apply_trim_offset(pts: list, cyclic: bool, offset_deg: float) -> list:
    """Rotate cyclic contour starting vertex according to trim_offset degrees."""
    if not cyclic or len(pts) < 3 or abs(offset_deg) < 1e-4:
        return pts
    shift = int(round((offset_deg / 360.0) * len(pts))) % len(pts)
    return pts[shift:] + pts[:shift]


def _write_bezier_spline(curve_data: bpy.types.Curve, bpts: list, cyclic: bool, closed_seam: bool = False):
    curve_data.splines.clear()
    spline = curve_data.splines.new("BEZIER")
    out_pts = list(bpts)
    if closed_seam and cyclic and len(out_pts) > 1:
        # Duplicate start vertex so bevel_factor_start/end sweeps cleanly 0..100% around closed loops
        out_pts.append(out_pts[0])
        use_cyclic = False
    else:
        use_cyclic = cyclic

    if len(out_pts) > 1:
        spline.bezier_points.add(len(out_pts) - 1)
    for idx, (co, h_left, h_right, h_type) in enumerate(out_pts):
        bp = spline.bezier_points[idx]
        bp.handle_left_type = h_type
        bp.handle_right_type = h_type
        bp.co = co
        bp.handle_left = h_left
        bp.handle_right = h_right
    spline.use_cyclic_u = use_cyclic
    if hasattr(spline, "resolution_u"):
        spline.resolution_u = 24


def build_or_update_shape_objects(scene: bpy.types.Scene, layer, collection: bpy.types.Collection):
    """Create or update both Fill and Stroke Bezier curve objects for a SHAPE layer."""
    bpts, cyclic = generate_shape_bezier_points(
        shape_kind=layer.shape_kind,
        width=layer.shape_width,
        height=layer.shape_height,
        corner_radius=layer.corner_radius,
        polygon_sides=layer.polygon_sides,
        star_inner_ratio=layer.star_inner_ratio,
    )
    shifted_bpts = apply_trim_offset(bpts, cyclic, layer.trim_offset)

    # 1. Primary Fill object (always exists as the layer's main transform holder)
    fill_obj = layer.object_ref
    if fill_obj is None or fill_obj.type != "CURVE":
        curve_data = bpy.data.curves.new(name=f"ML_ShapeFill_{layer.uid}", type="CURVE")
        curve_data.dimensions = "2D"
        fill_obj = bpy.data.objects.new(f"ML_{layer.name}", curve_data)
        collection.objects.link(fill_obj)
        layer.object_ref = fill_obj

    fill_curve = fill_obj.data
    fill_curve.dimensions = "2D"
    fill_curve.resolution_u = 24
    is_fill_valid = layer.fill_enabled and cyclic and layer.shape_kind not in ("LINE", "RING")
    fill_curve.fill_mode = "BOTH" if is_fill_valid else "NONE"
    _write_bezier_spline(fill_curve, bpts, cyclic=cyclic, closed_seam=False)

    # 2. Stroke object (child of fill_obj with live trim start/end via bevel_factor!)
    stroke_obj = layer.stroke_object_ref
    if stroke_obj is None or stroke_obj.type != "CURVE":
        stroke_curve = bpy.data.curves.new(name=f"ML_ShapeStroke_{layer.uid}", type="CURVE")
        stroke_curve.dimensions = "3D"
        stroke_obj = bpy.data.objects.new(f"ML_{layer.name}_Stroke", stroke_curve)
        collection.objects.link(stroke_obj)
        stroke_obj.parent = fill_obj
        stroke_obj.location = (0.0, 0.0, 0.0005)
        layer.stroke_object_ref = stroke_obj

    # Flatten stroke tube to Z = 0 so thick borders never bulge into adjacent 2D layers
    stroke_obj.scale = (1.0, 1.0, 0.0)

    stroke_curve = stroke_obj.data
    stroke_curve.dimensions = "3D"
    stroke_curve.resolution_u = 24
    stroke_curve.fill_mode = "FULL"
    stroke_curve.bevel_depth = max(0.001, layer.stroke_width * 0.5)
    stroke_curve.bevel_resolution = 4
    stroke_curve.use_fill_caps = True
    stroke_curve.bevel_factor_mapping_start = "SPLINE"
    stroke_curve.bevel_factor_mapping_end = "SPLINE"

    t_start = max(0.0, min(1.0, layer.trim_start / 100.0))
    t_end = max(0.0, min(1.0, layer.trim_end / 100.0))
    if t_end < t_start:
        t_start, t_end = t_end, t_start

    stroke_curve.bevel_factor_start = t_start
    stroke_curve.bevel_factor_end = t_end
    _write_bezier_spline(stroke_curve, shifted_bpts, cyclic=cyclic, closed_seam=True)

    # Toggle stroke visibility based on stroke_enabled (or RING/LINE which are stroke-driven)
    show_stroke = layer.stroke_enabled or layer.shape_kind in ("LINE", "RING")
    stroke_obj.hide_viewport = not show_stroke
    stroke_obj.hide_render = not show_stroke

    return fill_obj, stroke_obj
