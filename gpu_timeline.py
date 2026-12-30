# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Interactive GPU Layer Timeline (OpenGL & Vulkan safe via gpu + blf).

Features:
  - Resizable bottom dock with Timeline action bar (F9 Ease, Split, Dup, Del, Zoom, Fit)
  - Authentic columns: Eye, Solo, Lock, Color Label, #, Twirl, Name, fx, 3D Cube, Blend Mode, Track Matte, Parent
  - Clicking Mode / Matte / Parent opens crisp floating AE dropdown menus
  - Expandable Transform & Trim rows with Stopwatch, < ◆ > keyframe stepper, and live blue scrub values
  - Right timeline tracks: Frame Ruler, Blue CTI Playhead, Draggable Work Area handles,
    Draggable/Trimmable Layer Duration Bars, and Draggable Real Blender Keyframe Diamonds!
"""

import math
import time
import bpy
import gpu

from . import ae_studio_ui, animation, effects_engine, layer_manager
from .ae_studio_ui import (
    AE_AMBER_MASK,
    AE_BG_BTN,
    AE_BG_DARK,
    AE_BG_HEADER,
    AE_BG_HOVER,
    AE_BG_PANEL,
    AE_BLUE,
    AE_BLUE_BRIGHT,
    AE_BLUE_DIM,
    AE_BLUE_TEXT,
    AE_BORDER,
    AE_BORDER_SUB,
    AE_PURPLE_FX,
    AE_TEXT,
    AE_TEXT_DIM,
    draw_caret_down,
    draw_chevron_icon,
    draw_close_icon,
    draw_comp_icon,
    draw_cube_icon,
    draw_eye_icon,
    draw_keyframe_diamond,
    draw_layer_type_icon,
    draw_line,
    draw_link_icon,
    draw_lock_icon,
    draw_poly,
    draw_polyline,
    draw_rect,
    draw_rect_outline,
    draw_rounded_rect,
    draw_rounded_rect_outline,
    draw_solo_icon,
    draw_stopwatch_icon,
    draw_text,
    draw_triangle,
)
from .properties import LABEL_COLOR_ITEMS, LABEL_COLOR_RGBA


COL_ROW_EVEN = (0.114, 0.118, 0.128, 1.0)
COL_ROW_ODD = (0.102, 0.106, 0.116, 1.0)
COL_ROW_ACTIVE = (0.185, 0.215, 0.265, 1.0)
COL_PROP_ROW = (0.092, 0.096, 0.106, 1.0)
COL_ACCENT_SOLO = (0.98, 0.78, 0.22, 1.0)
COL_KEYFRAME = (0.85, 0.89, 0.96, 1.0)
COL_KEYFRAME_EASED = (0.98, 0.82, 0.26, 1.0)
COL_KEYFRAME_ACTIVE = (0.30, 0.72, 1.0, 1.0)
COL_WORKAREA = (0.24, 0.26, 0.30, 0.95)
COL_RAM_GREEN = (0.22, 0.75, 0.39, 0.95)

ROW_H = 26
PROP_ROW_H = 22
TAB_STRIP_H = 22  # Top Timeline Comp Tabs strip ('≡ Timeline | Comp 1')
BAR_H = 34        # Stacked Big Blue Timecode + quick switches strip
HEADER_H = 38     # Column headers, Comp Range bar, AE time ruler & Work Area bar
FOOTER_H = 22     # Bottom 'Toggle Switches / Modes' & Zoom footer
SPLITTER_H = 5
LEFT_PANEL_W = 500

BLEND_SHORT = {
    "NORMAL": "Normal",
    "MULTIPLY": "Multiply",
    "SCREEN": "Screen",
    "ADD": "Add",
    "OVERLAY": "Overlay",
    "SOFT_LIGHT": "Soft Lt",
    "HARD_LIGHT": "Hard Lt",
    "DARKEN": "Darken",
    "LIGHTEN": "Lighten",
    "COLOR_DODGE": "Dodge",
    "COLOR_BURN": "Burn",
    "DIFFERENCE": "Diff",
    "EXCLUSION": "Excl",
    "COLOR": "Color",
}

MATTE_SHORT = {
    "NONE": "None",
    "ALPHA": "Alpha",
    "ALPHA_INV": "!Alpha",
    "LUMA": "Luma",
    "LUMA_INV": "!Luma",
}

_TIMELINE_EXPANDED_EFFECTS: set[str] = set()

TYPE_BADGE = {
    "TEXT": "T",
    "SHAPE": "S",
    "SOLID": "#",
    "IMAGE": "I",
    "VIDEO": "V",
    "NULL": "N",
    "ADJUSTMENT": "A",
    "REFLECTIVE_FLOOR": "F",
    "PRECOMP": "C",
}

LABEL_ORDER = [item[0] for item in LABEL_COLOR_ITEMS]


# ---------------------------------------------------------------------------
# Timeline Layout & Coordinate Math
# ---------------------------------------------------------------------------

class TimelineLayout:
    """Computes exact pixel rects and frame-to-X transforms for the EffectCraft/AE GPU timeline."""

    def __init__(
        self,
        region_w: int,
        region_h: int,
        scene: bpy.types.Scene,
        frame_rect: tuple[float, float, float, float] | None = None,
        include_tab_strip: bool = True,
    ):
        ml = scene.motion_layers
        full_w = max(320.0, float(region_w))
        self.region_h = max(240, int(region_h))
        self.include_tab_strip = bool(include_tab_strip)

        if frame_rect is not None:
            fx, fy, fw, fh = frame_rect
            self.origin_x = float(fx)
            self.origin_y = float(fy)
            self.region_w = int(max(160.0, float(fw)))
            self.dock_h = int(max(72.0, float(fh)))
        else:
            self.origin_x = 0.0
            self.origin_y = 0.0
            # Fit flush to the left of the full-height Right Dock (exact EffectCraft layout!)
            right_w = min(float(ml.right_dock_width), full_w * 0.34) if ml.show_right_dock else 0.0
            self.region_w = int(max(240.0, full_w - right_w))
            self.dock_h = int(ae_studio_ui.get_timeline_height(self.region_h, ml))

        self.left_w = min(LEFT_PANEL_W, int(self.region_w * 0.50))
        self.track_x = self.left_w
        self.track_w = max(60, self.region_w - self.left_w)

        if self.include_tab_strip:
            self.tab_y = self.dock_h - SPLITTER_H - TAB_STRIP_H
        else:
            self.tab_y = self.dock_h
        self.bar_y = self.tab_y - BAR_H
        self.header_y = self.bar_y - HEADER_H
        self.body_top = self.header_y
        self.footer_y = 0

        self.f_start = int(scene.frame_start)
        self.f_end = max(self.f_start + 1, int(scene.frame_end))
        self.zoom = max(0.2, float(ml.timeline_zoom))
        self.scroll_x = float(ml.timeline_scroll_x)
        self.scroll_y = max(0.0, float(ml.timeline_scroll_y))

        base_span = max(10.0, float(self.f_end - self.f_start + 1))
        self.vis_span = base_span / self.zoom
        self.vis_start = self.f_start + self.scroll_x

        self.rows = self._build_rows(scene)
        self.content_h = sum(r["h"] for r in self.rows)
        body_h = max(1.0, float(self.body_top - FOOTER_H))
        self.max_scroll = max(0.0, self.content_h - body_h)
        if self.scroll_y > self.max_scroll:
            delta = self.scroll_y - self.max_scroll
            self.scroll_y = self.max_scroll
            for r in self.rows:
                r["y_bot"] -= delta
                r["y_top"] -= delta

    def frame_to_x(self, frame: float) -> float:
        t = (frame - self.vis_start) / max(1.0, self.vis_span)
        return self.track_x + t * self.track_w

    def x_to_frame(self, x: float) -> int:
        t = (x - self.track_x) / max(1.0, float(self.track_w))
        return int(round(self.vis_start + t * self.vis_span))

    def _build_rows(self, scene: bpy.types.Scene) -> list[dict]:
        ml = scene.motion_layers
        rows = []
        y_cursor = self.body_top + self.scroll_y

        for idx, layer in enumerate(ml.layers):
            y_top = y_cursor
            y_bot = y_top - ROW_H
            rows.append({
                "kind": "LAYER",
                "layer_index": idx,
                "y_bot": y_bot,
                "y_top": y_top,
                "h": ROW_H,
            })
            y_cursor = y_bot

            if layer.expanded:
                anim_only = bool(getattr(layer, "show_animated_only", False))
                added_fx_or_ta = False

                # 0. Masks group ('v Masks' -> 'Mask 1' -> Mask Path / Position / Size / Rotation / Feather / Opacity / Expansion)
                masks_coll = getattr(layer, "masks", None)
                show_m_group = bool(getattr(layer, "show_masks", False)) or (masks_coll is not None and len(masks_coll) > 0)
                if show_m_group:
                    from . import masks_engine
                    m_entries = []
                    for m_idx, m in enumerate(masks_coll or ()):
                        m_anim_params = animation.get_animated_mask_params(scene, idx, m_idx)
                        if anim_only and not m_anim_params:
                            continue
                        is_m_open = bool(m.expanded) or (anim_only and bool(m_anim_params))
                        shown_m_specs = []
                        if anim_only:
                            shown_m_specs = [sp for sp in masks_engine.MASK_PARAM_SPECS if sp[1] in m_anim_params]
                        elif is_m_open:
                            for sp in masks_engine.MASK_PARAM_SPECS:
                                if sp[1] in ("position", "size", "rotation") and m.shape_type == "CUSTOM" and sp[1] not in m_anim_params:
                                    continue
                                shown_m_specs.append(sp)
                        m_entries.append((m_idx, m, is_m_open, shown_m_specs))

                    if m_entries or (bool(getattr(layer, "show_masks", False)) and not anim_only):
                        added_fx_or_ta = True
                        my_top = y_cursor
                        my_bot = my_top - 20
                        rows.append({
                            "kind": "MASKS_HDR",
                            "layer_index": idx,
                            "y_bot": my_bot,
                            "y_top": my_top,
                            "h": 20,
                        })
                        y_cursor = my_bot
                        for m_idx, m, is_open, shown_specs in m_entries:
                            mi_top = y_cursor
                            mi_bot = mi_top - 20
                            rows.append({
                                "kind": "MASK_ITEM",
                                "layer_index": idx,
                                "mask_index": m_idx,
                                "is_open": is_open,
                                "y_bot": mi_bot,
                                "y_top": mi_top,
                                "h": 20,
                            })
                            y_cursor = mi_bot
                            for p_label, p_attr, p_kind, p_step, p_min, p_max, p_fmt in shown_specs:
                                py_top = y_cursor
                                py_bot = py_top - PROP_ROW_H
                                rows.append({
                                    "kind": "MASK_PROP",
                                    "target_kind": "MASK",
                                    "layer_index": idx,
                                    "effect_index": m_idx,
                                    "prop_name": p_attr,
                                    "data_path": animation.mask_prop_subpath(m_idx, p_attr),
                                    "label": p_label,
                                    "param_kind": p_kind,
                                    "step": p_step,
                                    "min_val": p_min,
                                    "max_val": p_max,
                                    "fmt": p_fmt,
                                    "y_bot": py_bot,
                                    "y_top": py_top,
                                    "h": PROP_ROW_H,
                                })
                                y_cursor = py_bot

                # 1. Effects group ('v Effects' -> 'fx EffectName' -> animated / expanded EFFECT_PROP rows)
                if len(layer.effects) > 0:
                    fx_entries = []
                    for e_idx, eff in enumerate(layer.effects):
                        anim_params = animation.get_animated_effect_params(scene, idx, e_idx)
                        if anim_only and not anim_params:
                            continue
                        is_tl_open = (eff.uid in _TIMELINE_EXPANDED_EFFECTS)
                        specs = [sp for sp in ae_studio_ui._get_effect_param_specs(eff.effect_type) if sp[2] != "MODE_TOGGLE"]
                        shown_specs = []
                        if anim_only:
                            shown_specs = [sp for sp in specs if sp[1] in anim_params]
                        elif is_tl_open:
                            shown_specs = list(specs)
                        elif anim_params:
                            shown_specs = [sp for sp in specs if sp[1] in anim_params]
                        fx_entries.append((e_idx, eff, is_tl_open or bool(shown_specs), shown_specs))

                    if fx_entries:
                        added_fx_or_ta = True
                        ey_top = y_cursor
                        ey_bot = ey_top - 20
                        rows.append({
                            "kind": "EFFECTS_HDR",
                            "layer_index": idx,
                            "y_bot": ey_bot,
                            "y_top": ey_top,
                            "h": 20,
                        })
                        y_cursor = ey_bot
                        for e_idx, eff, is_open, shown_specs in fx_entries:
                            ef_top = y_cursor
                            ef_bot = ef_top - 20
                            rows.append({
                                "kind": "EFFECT_ITEM",
                                "layer_index": idx,
                                "effect_index": e_idx,
                                "is_open": is_open,
                                "y_bot": ef_bot,
                                "y_top": ef_top,
                                "h": 20,
                            })
                            y_cursor = ef_bot
                            for p_label, p_attr, p_kind, p_step, p_min, p_max in shown_specs:
                                py_top = y_cursor
                                py_bot = py_top - PROP_ROW_H
                                rows.append({
                                    "kind": "EFFECT_PROP",
                                    "target_kind": "EFFECT",
                                    "layer_index": idx,
                                    "effect_index": e_idx,
                                    "prop_name": p_attr,
                                    "data_path": animation.effect_prop_subpath(e_idx, p_attr),
                                    "label": p_label,
                                    "param_kind": p_kind,
                                    "step": p_step,
                                    "min_val": p_min,
                                    "max_val": p_max,
                                    "fmt": "{:.2f}",
                                    "y_bot": py_bot,
                                    "y_top": py_top,
                                    "h": PROP_ROW_H,
                                })
                                y_cursor = py_bot

                # 2. Text Animator parameters (all controls exposed when enabled; animated-only on U reveal!)
                if layer.layer_type == "TEXT":
                    ta_anim_params = animation.get_animated_text_anim_params(scene, idx)
                    ta_enabled = bool(getattr(layer.text_animator, "enabled", False))
                    show_ta = (ta_enabled and not anim_only) or bool(ta_anim_params)
                    if show_ta:
                        added_fx_or_ta = True
                        ty_top = y_cursor
                        ty_bot = ty_top - 20
                        rows.append({
                            "kind": "TEXT_ANIM_HDR",
                            "layer_index": idx,
                            "y_bot": ty_bot,
                            "y_top": ty_top,
                            "h": 20,
                        })
                        y_cursor = ty_bot
                        for p_lbl, p_attr, p_kind, p_step, p_min, p_max, p_fmt in ae_studio_ui.TEXT_ANIM_PARAM_SPECS:
                            if anim_only and p_attr not in ta_anim_params:
                                continue
                            py_top = y_cursor
                            py_bot = py_top - PROP_ROW_H
                            rows.append({
                                "kind": "TEXT_ANIM_PROP",
                                "target_kind": "TEXT_ANIM",
                                "layer_index": idx,
                                "effect_index": -1,
                                "prop_name": p_attr,
                                "data_path": animation.text_anim_prop_subpath(p_attr),
                                "label": p_lbl,
                                "param_kind": "FLOAT",
                                "step": p_step,
                                "min_val": p_min,
                                "max_val": p_max,
                                "fmt": p_fmt,
                                "y_bot": py_bot,
                                "y_top": py_top,
                                "h": PROP_ROW_H,
                            })
                            y_cursor = py_bot

                # 3. Transform properties
                prop_specs = []
                if layer.show_anchor:
                    prop_specs.append(("anchor_point", "Anchor Point"))
                if layer.show_position:
                    prop_specs.append(("position", "Position"))
                if layer.show_scale:
                    prop_specs.append(("scale", "Scale"))
                if layer.show_rotation:
                    prop_specs.append(("rotation", "Rotation"))
                if layer.show_opacity:
                    prop_specs.append(("opacity", "Opacity"))
                if layer.show_trim and layer.layer_type == "SHAPE":
                    prop_specs.append(("trim_end", "Stroke Trim"))
                if getattr(layer, "show_write_on", False) and layer.layer_type == "GREASE_PENCIL":
                    prop_specs.append(("gp_write_on_start", "Write-On Start"))
                    prop_specs.append(("gp_write_on_end", "Write-On End"))
                if not prop_specs and not anim_only and not added_fx_or_ta:
                    prop_specs = [
                        ("position", "Position"),
                        ("scale", "Scale"),
                        ("rotation", "Rotation"),
                        ("opacity", "Opacity"),
                    ]

                if len(prop_specs) > 1:
                    hy_top = y_cursor
                    hy_bot = hy_top - 20
                    rows.append({
                        "kind": "TRANSFORM_HDR",
                        "layer_index": idx,
                        "y_bot": hy_bot,
                        "y_top": hy_top,
                        "h": 20,
                    })
                    y_cursor = hy_bot

                for prop_name, label in prop_specs:
                    py_top = y_cursor
                    py_bot = py_top - PROP_ROW_H
                    rows.append({
                        "kind": "PROP",
                        "target_kind": "LAYER",
                        "layer_index": idx,
                        "effect_index": -1,
                        "prop_name": prop_name,
                        "data_path": prop_name,
                        "label": label,
                        "param_kind": "FLOAT",
                        "y_bot": py_bot,
                        "y_top": py_top,
                        "h": PROP_ROW_H,
                    })
                    y_cursor = py_bot

        return rows


# ---------------------------------------------------------------------------
# Main Timeline Draw Pass
# ---------------------------------------------------------------------------

def _draw_timeline_contents(
    scene,
    layout: TimelineLayout,
    drag_state: dict,
    ui_state: ae_studio_ui.StudioUIState | None = None,
) -> None:
    ml = scene.motion_layers
    body_h = max(1.0, float(layout.body_top - FOOTER_H))

    # 1. Scrolled Layer & Property Rows — strictly GPU scissor-clipped to [FOOTER_H, layout.body_top]
    #    and drawn BEFORE top/bottom chrome so scrolling can NEVER bleed onto or glitch the top bar!
    with ae_studio_ui.push_scissor(0.0, FOOTER_H, layout.region_w, body_h):
        if len(ml.layers) == 0:
            draw_text(20, layout.body_top - 30, "Empty Composition — Click '+Text', '+Shape', '+Solid' above or press Ctrl+Y / Ctrl+Alt+Y", size=10, color=AE_TEXT_DIM)
        else:
            for row in layout.rows:
                if row["y_top"] <= FOOTER_H or row["y_bot"] >= layout.body_top:
                    continue
                rk = row["kind"]
                if rk == "LAYER":
                    _draw_layer_row(scene, layout, row)
                elif rk == "MASKS_HDR":
                    _draw_masks_hdr_row(scene, layout, row)
                elif rk == "MASK_ITEM":
                    _draw_mask_item_row(scene, layout, row)
                elif rk == "EFFECTS_HDR":
                    _draw_effects_hdr_row(scene, layout, row)
                elif rk == "EFFECT_ITEM":
                    _draw_effect_item_row(scene, layout, row)
                elif rk == "TEXT_ANIM_HDR":
                    _draw_text_anim_hdr_row(scene, layout, row)
                elif rk == "TRANSFORM_HDR":
                    _draw_transform_hdr_row(scene, layout, row)
                else:
                    _draw_prop_row(scene, layout, row, ui_state)

        # Vertical reorder indicator line (clipped cleanly inside the scrollable row area)
        if drag_state.get("mode") == "REORDER":
            src_idx = drag_state.get("layer_index", -1)
            target_idx = drag_state.get("target_index", -1)
            for row in layout.rows:
                if row["kind"] == "LAYER" and row["layer_index"] == target_idx:
                    line_y = row["y_bot"] - 1 if target_idx > src_idx else row["y_top"] - 1
                    draw_rect(0, line_y, layout.region_w, 3, AE_BLUE_BRIGHT)
                    break

        # AE-style Box Select marquee rectangle for multi-keyframe selection
        if drag_state.get("mode") == "BOX_SELECT" and drag_state.get("moved"):
            bx0 = min(drag_state["start_x"], drag_state["cur_x"])
            bx1 = max(drag_state["start_x"], drag_state["cur_x"])
            by0 = min(drag_state["start_y"], drag_state["cur_y"])
            by1 = max(drag_state["start_y"], drag_state["cur_y"])
            bw_m = max(1.0, bx1 - bx0)
            bh_m = max(1.0, by1 - by0)
            draw_rect(bx0, by0, bw_m, bh_m, (0.22, 0.56, 0.98, 0.16))
            draw_rect_outline(bx0, by0, bw_m, bh_m, (0.36, 0.76, 1.0, 0.92))

        # Comp Frame Range Indicator: darken out-of-range track regions (< frame_start or > frame_end)
        rng_x0 = layout.frame_to_x(layout.f_start)
        rng_x1 = layout.frame_to_x(layout.f_end)
        body_h_rng = max(0.0, layout.body_top - FOOTER_H)
        if body_h_rng > 0.0:
            if rng_x0 > layout.track_x:
                w_pre = min(rng_x0, float(layout.region_w)) - layout.track_x
                if w_pre > 0.5:
                    draw_rect(layout.track_x, FOOTER_H, w_pre, body_h_rng, (0.025, 0.028, 0.035, 0.56))
            if rng_x1 < layout.region_w:
                x_post = max(float(layout.track_x), rng_x1)
                w_post = float(layout.region_w) - x_post
                if w_post > 0.5:
                    draw_rect(x_post, FOOTER_H, w_post, body_h_rng, (0.025, 0.028, 0.035, 0.56))
            if layout.track_x <= rng_x0 <= layout.region_w:
                draw_line(rng_x0, FOOTER_H, rng_x0, layout.body_top, (0.36, 0.72, 0.88, 0.70))
            if layout.track_x <= rng_x1 <= layout.region_w:
                draw_line(rng_x1, FOOTER_H, rng_x1, layout.body_top, (0.96, 0.56, 0.22, 0.92))
                draw_line(rng_x1 + 1.0, FOOTER_H, rng_x1 + 1.0, layout.body_top, (0.96, 0.56, 0.22, 0.35))

    # 2. Opaque Top Timeline Action Bar (Stacked Big Blue Timecode + Quick Controls) — always crisp on top!
    _draw_timeline_action_bar(scene, layout, ui_state)

    # 3. Opaque Column Headers Bar + AE Time Ruler — always crisp on top of scrolled rows!
    draw_rect(0, layout.header_y, layout.region_w, HEADER_H, AE_BG_HEADER)
    draw_line(0, layout.header_y, layout.region_w, layout.header_y, AE_BORDER)

    # Authentic After Effects vector column header icons (Eye, Solo, Lock, fx, 3D Cube)
    hdr_cy = layout.header_y + HEADER_H * 0.5
    draw_eye_icon(16.5, hdr_cy, True)
    draw_solo_icon(37.0, hdr_cy, False)
    draw_lock_icon(55.0, hdr_cy, False)
    if layout.left_w - 190 > 84:
        draw_cube_icon(layout.left_w - 190, hdr_cy, False)

    col_labels = [
        (84, "#  Layer Name"),
        (layout.left_w - 224, "fx"),
        (layout.left_w - 170, "Mode"),
        (layout.left_w - 114, "Track Matte"),
        (layout.left_w - 58, "Parent"),
    ]
    for cx, lbl in col_labels:
        if cx < layout.left_w - 10:
            draw_text(cx, layout.header_y + 9, lbl[:11], size=8, color=AE_TEXT_DIM)

    _draw_ruler_and_work_area(scene, layout, ui_state)

    # Crisp After Effects vertical column dividers inside left layer panel
    for div_x in (64, layout.left_w - 232, layout.left_w - 176, layout.left_w - 120, layout.left_w - 62):
        if 0 < div_x < layout.left_w:
            draw_line(div_x, FOOTER_H, div_x, layout.header_y + HEADER_H, (0.06, 0.06, 0.07, 0.85))
    draw_line(layout.left_w, FOOTER_H, layout.left_w, layout.tab_y, AE_BORDER)

    # 4. Classic After Effects Blue CTI (Current Time Indicator) Pentagonal Shield + Glow
    from . import ram_cache
    px = layout.frame_to_x(ram_cache.get_display_frame(scene))
    if layout.track_x <= px <= layout.region_w:
        frame_w = layout.track_w / max(1.0, layout.vis_span)
        if frame_w >= 4.0:
            draw_rect(px, FOOTER_H, min(frame_w, layout.region_w - px), layout.body_top - FOOTER_H, (0.18, 0.55, 0.94, 0.11))
        cti_top = layout.header_y + 26
        draw_line(px - 1, FOOTER_H, px - 1, cti_top - 11, (0.18, 0.55, 0.94, 0.25))
        draw_line(px, FOOTER_H, px, cti_top - 9, AE_BLUE_BRIGHT)
        draw_line(px + 1, FOOTER_H, px + 1, cti_top - 11, (0.18, 0.55, 0.94, 0.35))
        shield = (
            (px - 6.0, cti_top),
            (px + 6.0, cti_top),
            (px + 6.0, cti_top - 6.5),
            (px, cti_top - 12.0),
            (px - 6.0, cti_top - 6.5),
        )
        draw_poly(shield, AE_BLUE)
        draw_polyline(shield, (0.76, 0.92, 1.0, 0.95), closed=True)

    # 5. Opaque Bottom EffectCraft Timeline Footer Bar ('Toggle Switches / Modes' + Zoom controls)
    _draw_timeline_footer(scene, layout)


def draw_timeline_panel(
    context,
    scene,
    body_rect: tuple[float, float, float, float],
    drag_state: dict,
    ui_state: ae_studio_ui.StudioUIState | None = None,
) -> None:
    """Draw the Interactive Layer Timeline inside any dynamic AE dock frame body."""
    fx, fy, fw, fh = body_rect
    if fw < 80 or fh < 40:
        return
    layout = TimelineLayout(int(fw), int(fh), scene, frame_rect=body_rect, include_tab_strip=False)
    prev_hx = ui_state.hover_x if ui_state is not None else -1.0
    prev_hy = ui_state.hover_y if ui_state is not None else -1.0
    if ui_state is not None:
        ui_state.hover_x = prev_hx - fx
        ui_state.hover_y = prev_hy - fy
    try:
        with ae_studio_ui.push_draw_origin(fx, fy):
            draw_rect(0, 0, layout.region_w, layout.dock_h, AE_BG_PANEL)
            _draw_timeline_contents(scene, layout, drag_state, ui_state)
    finally:
        if ui_state is not None:
            ui_state.hover_x = prev_hx
            ui_state.hover_y = prev_hy


def draw_render_queue_panel(
    context,
    scene,
    body_rect: tuple[float, float, float, float],
    ui_state: ae_studio_ui.StudioUIState | None = None,
) -> None:
    """Draw the After Effects Render Queue inside any dynamic AE dock frame body."""
    fx, fy, fw, fh = body_rect
    if fw < 80 or fh < 40:
        return
    layout = TimelineLayout(int(fw), int(fh), scene, frame_rect=body_rect, include_tab_strip=False)
    prev_hx = ui_state.hover_x if ui_state is not None else -1.0
    prev_hy = ui_state.hover_y if ui_state is not None else -1.0
    if ui_state is not None:
        ui_state.hover_x = prev_hx - fx
        ui_state.hover_y = prev_hy - fy
    try:
        with ae_studio_ui.push_draw_origin(fx, fy):
            draw_rect(0, 0, layout.region_w, layout.dock_h, AE_BG_PANEL)
            _draw_render_queue_view(scene, layout, ui_state)
    finally:
        if ui_state is not None:
            ui_state.hover_x = prev_hx
            ui_state.hover_y = prev_hy


def draw_timeline(context, region, drag_state: dict, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers") or region is None:
        return
    ml = scene.motion_layers
    if not ml.show_timeline_overlay:
        return

    s = ae_studio_ui.get_ui_scale()
    layout = TimelineLayout(region.width / s, region.height / s, scene)
    if layout.dock_h <= 0:
        return
    gpu.state.blend_set("ALPHA")

    # 1. Dock Background & Top Resizable Splitter
    draw_rect(0, 0, layout.region_w, layout.dock_h, AE_BG_PANEL)
    draw_rect(0, layout.dock_h - SPLITTER_H, layout.region_w, SPLITTER_H, AE_BG_DARK)
    draw_line(0, layout.dock_h - 1, layout.region_w, layout.dock_h - 1, AE_BORDER)
    draw_line(layout.region_w - 1, 0, layout.region_w - 1, layout.dock_h, AE_BORDER)

    # 2. Top Timeline Tab Bar ('≡ Timeline | Comp 1 | Comp 2 | Render Queue')
    _draw_timeline_tab_strip(scene, layout, ui_state)

    if getattr(ml, "timeline_view_mode", "TIMELINE") == "RENDER_QUEUE":
        _draw_render_queue_view(scene, layout, ui_state)
        gpu.state.blend_set("NONE")
        return

    _draw_timeline_contents(scene, layout, drag_state, ui_state)
    gpu.state.blend_set("NONE")


def _iter_timeline_tabs(scene, layout: TimelineLayout) -> list[dict]:
    """Compute exact tab strip geometry for Comp tabs + Render Queue tab (shared by draw & hit-test)."""
    from . import comp_manager
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", ())
    rq_cnt = len(rq) if rq is not None else 0
    rq_lbl = f"Render Queue ({rq_cnt})" if rq_cnt > 0 else "Render Queue"
    rq_w = max(100.0, min(148.0, len(rq_lbl) * 6.0 + 26.0))

    tabs = []
    comps = comp_manager.list_compositions(scene)
    tx = 80.0
    max_comp_right = max(180.0, layout.region_w - rq_w - 14.0)
    for sc in comps:
        lbl = sc.name[:14]
        tw = max(72.0, min(140.0, len(lbl) * 6.4 + 28.0))
        if tx + tw > max_comp_right:
            break
        tabs.append({"kind": "COMP", "scene": sc, "x": tx, "w": tw, "label": lbl})
        tx += tw

    if tx + rq_w <= layout.region_w - 4:
        tabs.append({"kind": "RENDER_QUEUE", "scene": None, "x": tx, "w": rq_w, "label": rq_lbl})
    return tabs


def _draw_timeline_tab_strip(scene, layout: TimelineLayout, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    y = layout.tab_y
    ml = scene.motion_layers
    in_rq = (getattr(ml, "timeline_view_mode", "TIMELINE") == "RENDER_QUEUE")
    draw_rect(0, y, layout.region_w, TAB_STRIP_H, AE_BG_DARK)
    draw_line(0, y, layout.region_w, y, AE_BORDER)

    # '≡ Timeline' label tab
    ae_studio_ui.draw_hamburger_icon(7, y + 8, AE_TEXT_DIM)
    draw_text(20, y + 6, "Timeline", size=8, color=AE_TEXT_DIM)
    draw_line(78, y, 78, y + TAB_STRIP_H, AE_BORDER)

    # Clickable Comp tabs + Render Queue tab
    for tab in _iter_timeline_tabs(scene, layout):
        tx, tw, lbl = tab["x"], tab["w"], tab["label"]
        is_cur = (in_rq if tab["kind"] == "RENDER_QUEUE" else (not in_rq and tab["scene"] == scene))
        if is_cur:
            draw_rect(tx, y, tw, TAB_STRIP_H, AE_BG_PANEL)
            draw_rect(tx, y + TAB_STRIP_H - 2, tw, 2, AE_BLUE)
        draw_line(tx + tw, y, tx + tw, y + TAB_STRIP_H, AE_BORDER)
        if tab["kind"] == "RENDER_QUEUE":
            badge_col = AE_BLUE if is_cur else COL_RAM_GREEN
            draw_rect(tx + 7, y + 7, 7, 7, badge_col)
        else:
            draw_rect(tx + 7, y + 6, 7, 9, (0.68, 0.68, 0.68, 1.0) if is_cur else AE_TEXT_DIM)
        draw_text(tx + 18, y + 6, lbl, size=8, color=AE_TEXT if is_cur else AE_TEXT_DIM)


# ---------------------------------------------------------------------------
# After Effects-Style Render Queue Tab (Ctrl+M)
# ---------------------------------------------------------------------------

RQ_ROW_H = 26

_RQ_FMT_LABELS = {
    "BLENDER": "Blender Out",
    "MP4": "MP4 H.264",
    "PRORES_MOV": "ProRes MOV",
    "PNG_SEQ": "PNG Seq",
    "EXR_SEQ": "EXR 16-bit",
    "PNG_FRAME": "PNG Frame",
}

_RQ_STATUS_COLORS = {
    "QUEUED": AE_BLUE_TEXT,
    "RENDERING": (0.96, 0.72, 0.24, 1.0),
    "DONE": COL_RAM_GREEN,
    "ERROR": (0.94, 0.36, 0.36, 1.0),
}


def _rq_columns(w: float) -> dict:
    col_chk = 10.0
    col_comp = 40.0
    col_fmt = max(155.0, min(225.0, w * 0.21))
    col_alpha = col_fmt + 88.0
    col_res = col_alpha + 54.0
    col_rng = col_res + 132.0
    col_del = max(col_rng + 150.0, w - 34.0)
    col_st = max(col_rng + 92.0, col_del - 74.0)
    col_out = col_rng + 84.0
    return {
        "chk": col_chk,
        "comp": col_comp,
        "fmt": col_fmt,
        "alpha": col_alpha,
        "res": col_res,
        "rng": col_rng,
        "out": col_out,
        "st": col_st,
        "del": col_del,
    }


def _rq_action_buttons(layout: TimelineLayout) -> dict:
    y = layout.bar_y + 6
    h = 22.0
    render_x = max(180.0, layout.region_w - 86.0)
    clear_x = render_x - 78.0
    add_x = clear_x - 104.0
    frame_x = add_x - 82.0
    settings_x = frame_x - 122.0
    return {
        "render": (render_x, y, 78.0, h),
        "clear": (clear_x, y, 72.0, h),
        "add": (add_x, y, 98.0, h),
        "frame": (frame_x, y, 76.0, h),
        "settings": (settings_x, y, 116.0, h),
    }


def _draw_render_queue_view(scene, layout: TimelineLayout, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    from . import exporter
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", ())
    n_items = len(rq) if rq is not None else 0
    n_queued = sum(1 for it in rq if getattr(it, "enabled", True) and getattr(it, "status", "QUEUED") != "DONE") if n_items else 0
    cols = _rq_columns(layout.region_w)
    body_h = max(1.0, float(layout.body_top - FOOTER_H))

    # 1. Scrolled Queued Composition Rows — strictly GPU scissor-clipped to [FOOTER_H, layout.body_top]
    with ae_studio_ui.push_scissor(0.0, FOOTER_H, layout.region_w, body_h):
        if n_items == 0:
            draw_text(
                18,
                layout.body_top - 30,
                "Render Queue is empty — press Ctrl+M to queue this Comp, or click 'Blender Settings...' to configure Engine, Codec & Output.",
                size=9,
                color=AE_TEXT_DIM,
            )
        else:
            max_rq_scroll = max(0.0, n_items * RQ_ROW_H - body_h)
            scroll_y = max(0.0, min(max_rq_scroll, float(getattr(ml, "timeline_scroll_y", 0.0))))
            y_cur = layout.body_top + scroll_y
            scenes_map = getattr(bpy.data, "scenes", None)
            for i, item in enumerate(rq):
                y_top = y_cur
                y_bot = y_cur - RQ_ROW_H
                y_cur = y_bot
                if y_top <= FOOTER_H or y_bot >= layout.body_top:
                    continue

                is_act = (i == getattr(ml, "active_render_queue_index", 0))
                bg = COL_ROW_ACTIVE if is_act else (COL_ROW_EVEN if i % 2 == 0 else COL_ROW_ODD)
                draw_rect(0, y_bot, layout.region_w, RQ_ROW_H, bg)
                draw_line(0, y_bot, layout.region_w, y_bot, (0.07, 0.07, 0.07, 0.9))

                # Enabled checkbox
                chk_y = y_bot + 6
                draw_rect(cols["chk"], chk_y, 14, 14, AE_BLUE if item.enabled else AE_BG_DARK)
                draw_rect_outline(cols["chk"], chk_y, 14, 14, AE_BLUE if item.enabled else AE_BORDER_SUB)
                if item.enabled:
                    draw_text(cols["chk"] + 3, chk_y + 3, "x", size=8, color=(1.0, 1.0, 1.0, 1.0))

                # Composition Name
                max_comp_chars = max(8, int((cols["fmt"] - cols["comp"] - 8) / 5.8))
                draw_text(cols["comp"], y_bot + 8, item.comp_name[:max_comp_chars], size=9, color=AE_TEXT if item.enabled else AE_TEXT_DIM)

                # Output Module pill (clickable to cycle Blender Out / MP4 / ProRes / PNG / EXR / Frame)
                fmt_lbl = _RQ_FMT_LABELS.get(item.output_format, item.output_format)
                draw_rect(cols["fmt"], y_bot + 4, 82, 18, (0.14, 0.24, 0.36, 1.0) if item.output_format == "BLENDER" else AE_BG_HEADER)
                draw_rect_outline(cols["fmt"], y_bot + 4, 82, 18, AE_BLUE if item.output_format == "BLENDER" else AE_BORDER_SUB)
                draw_text(cols["fmt"] + 5, y_bot + 8, fmt_lbl[:11], size=8, color=AE_BLUE_TEXT)

                # Alpha pill (clickable to toggle RGB / RGBA)
                a_lbl = "RGBA" if item.transparent else "RGB"
                draw_rect(cols["alpha"], y_bot + 4, 46, 18, (0.14, 0.30, 0.48, 1.0) if item.transparent else AE_BG_HEADER)
                draw_rect_outline(cols["alpha"], y_bot + 4, 46, 18, AE_BLUE if item.transparent else AE_BORDER_SUB)
                draw_text(cols["alpha"] + 7, y_bot + 8, a_lbl, size=8, color=AE_TEXT if item.transparent else AE_TEXT_DIM)

                # Render Settings (clickable blue link -> opens Blender's full Render & Output Settings!)
                target_sc = scenes_map.get(item.comp_name) if scenes_map is not None else (scene if item.comp_name == scene.name else None)
                if target_sc is not None:
                    eng_ov = getattr(item, "render_engine_override", "SCENE")
                    r_sc = int(getattr(item, "render_scale", 100))
                    if eng_ov == "SCENE":
                        spec_txt = f"{exporter.describe_scene_render_summary(target_sc)} ({r_sc}%)"
                    else:
                        spec_txt = f"{eng_ov.title()} · {target_sc.render.resolution_x}x{target_sc.render.resolution_y} ({r_sc}%)"
                    rng_txt = f"Work F{target_sc.frame_preview_start}-{target_sc.frame_preview_end}" if item.use_work_area else f"Full F{target_sc.frame_start}-{target_sc.frame_end}"
                else:
                    spec_txt = "Missing Comp"
                    rng_txt = "Work Area" if item.use_work_area else "Full Comp"
                draw_text(cols["res"], y_bot + 8, spec_txt[:22], size=8, color=AE_BLUE_TEXT if target_sc else AE_TEXT_DIM)

                # Range pill (clickable to toggle Full Comp vs Work Area)
                draw_rect(cols["rng"], y_bot + 4, 78, 18, AE_BG_HEADER)
                draw_rect_outline(cols["rng"], y_bot + 4, 78, 18, AE_BORDER_SUB)
                draw_text(cols["rng"] + 5, y_bot + 8, rng_txt[:13], size=8, color=AE_TEXT)

                # Output Path (clickable to edit Output Module & Path dialog)
                out_w = max(40.0, cols["st"] - cols["out"] - 8.0)
                if out_w >= 48.0:
                    max_ch = max(6, int(out_w / 5.4))
                    p_txt = item.output_path
                    if len(p_txt) > max_ch:
                        p_txt = "..." + p_txt[-(max_ch - 3):]
                    draw_text(cols["out"], y_bot + 8, p_txt, size=8, color=AE_BLUE_TEXT)

                # Status badge
                st_col = _RQ_STATUS_COLORS.get(item.status, AE_TEXT_DIM)
                draw_text(cols["st"], y_bot + 8, item.status.title(), size=8, color=st_col)

                # Remove button
                draw_rect(cols["del"], y_bot + 4, 22, 18, AE_BG_HEADER)
                draw_rect_outline(cols["del"], y_bot + 4, 22, 18, AE_BORDER_SUB)
                draw_text(cols["del"] + 7, y_bot + 8, "x", size=8, color=AE_TEXT_DIM)

    # 2. Opaque Top Action Bar (strictly ON TOP of scrolled rows!)
    y_bar = layout.bar_y
    draw_rect(0, y_bar, layout.region_w, BAR_H, AE_BG_PANEL)
    draw_line(0, y_bar, layout.region_w, y_bar, AE_BORDER)
    summary = exporter.describe_scene_render_summary(scene)
    draw_text(12, y_bar + 12, "Render Queue", size=11, color=AE_TEXT)
    if layout.region_w > 660:
        draw_text(112, y_bar + 12, f"{n_queued} queued · {summary[:24]}", size=8, color=AE_TEXT_DIM)

    btns = _rq_action_buttons(layout)
    sx, sy, sw, sh = btns["settings"]
    if sx > 220:
        draw_rect(sx, sy, sw, sh, (0.14, 0.22, 0.34, 1.0))
        draw_rect_outline(sx, sy, sw, sh, AE_BLUE)
        draw_text(sx + 8, sy + 6, "Blender Settings...", size=8, color=AE_BLUE_TEXT)

    fx, fy, fw, fh = btns["frame"]
    if fx > 190:
        draw_rect(fx, fy, fw, fh, AE_BG_HEADER)
        draw_rect_outline(fx, fy, fw, fh, AE_BORDER_SUB)
        draw_text(fx + 9, fy + 6, "Frame (F12)", size=8, color=AE_TEXT)

    ax, ay, aw, ah = btns["add"]
    if ax > 160:
        draw_rect(ax, ay, aw, ah, AE_BG_HEADER)
        draw_rect_outline(ax, ay, aw, ah, AE_BORDER_SUB)
        draw_text(ax + 7, ay + 6, "+ Queue Comp", size=8, color=AE_TEXT)

    cx, cy, cw, ch = btns["clear"]
    if cx > 130:
        draw_rect(cx, cy, cw, ch, AE_BG_HEADER)
        draw_rect_outline(cx, cy, cw, ch, AE_BORDER_SUB)
        draw_text(cx + 8, cy + 6, "Clear Done", size=8, color=AE_TEXT_DIM)

    rx, ry_b, rw, rh = btns["render"]
    can_render = n_queued > 0
    draw_rect(rx, ry_b, rw, rh, AE_BLUE if can_render else AE_BG_HEADER)
    draw_rect_outline(rx, ry_b, rw, rh, AE_BLUE if can_render else AE_BORDER_SUB)
    draw_text(rx + 18, ry_b + 6, "Render", size=9, color=(1.0, 1.0, 1.0, 1.0) if can_render else AE_TEXT_DIM)

    # 3. Opaque Column Headers Bar (strictly ON TOP of scrolled rows!)
    y_hdr = layout.header_y
    draw_rect(0, y_hdr, layout.region_w, HEADER_H, AE_BG_HEADER)
    draw_line(0, y_hdr, layout.region_w, y_hdr, AE_BORDER)
    for key, lbl in (
        ("chk", "On"),
        ("comp", "Composition"),
        ("fmt", "Output Module"),
        ("alpha", "Alpha"),
        ("res", "Render Settings (Click)"),
        ("rng", "Range"),
        ("out", "Output To (Click to Edit)"),
        ("st", "Status"),
        ("del", ""),
    ):
        cx_c = cols[key]
        if cx_c < layout.region_w - 8:
            draw_text(cx_c, y_hdr + 9, lbl, size=8, color=AE_TEXT_DIM)

    # 4. Opaque Footer Bar
    draw_rect(0, 0, layout.region_w, FOOTER_H, AE_BG_DARK)
    draw_line(0, FOOTER_H, layout.region_w, FOOTER_H, AE_BORDER)
    draw_text(10, 6, "Ctrl+M: Queue Comp · F12: Render Frame · Ctrl+F12: Render Anim · Click Render Settings for full Blender controls", size=8, color=AE_TEXT_DIM)


_PENDING_RENDER_SETTINGS_COMP: str | None = None


def _handle_render_queue_event(context, event, rx: float, ry: float, layout: TimelineLayout, ui_state: ae_studio_ui.StudioUIState) -> bool:
    """Process mouse & wheel interactions inside the Render Queue panel."""
    global _PENDING_RENDER_SETTINGS_COMP
    from . import exporter
    scene = context.scene
    ml = scene.motion_layers
    rq = getattr(ml, "render_queue", None)

    if event.type in ("WHEELUPMOUSE", "WHEELDOWNMOUSE"):
        direction = 1 if event.type == "WHEELUPMOUSE" else -1
        n_items = len(rq) if rq is not None else 0
        max_rq_scroll = max(0.0, n_items * RQ_ROW_H - max(1.0, float(layout.body_top - FOOTER_H)))
        ml.timeline_scroll_y = max(0.0, min(max_rq_scroll, ml.timeline_scroll_y - direction * 24.0))
        return True

    # Open modal Render Settings dialog on mouse RELEASE so the release event cannot
    # accidentally click the dialog's OK button when clamped near the bottom of the screen!
    if event.type == "LEFTMOUSE" and event.value == "RELEASE" and _PENDING_RENDER_SETTINGS_COMP is not None:
        target_comp = _PENDING_RENDER_SETTINGS_COMP
        _PENDING_RENDER_SETTINGS_COMP = None
        try:
            bpy.ops.motion_layers.blender_render_settings("INVOKE_DEFAULT", comp_name=target_comp)
        except Exception as exc:
            if ui_state is not None:
                ui_state.set_status(f"Render Settings: {exc}")
        return True

    if event.type != "LEFTMOUSE" or event.value != "PRESS":
        return True

    # Footer bar absorbs clicks quietly
    if 0 <= ry < FOOTER_H:
        return True

    # Action bar buttons (Blender Settings... | Frame F12 | + Queue Comp | Clear Done | Render)
    if layout.bar_y <= ry < layout.tab_y:
        btns = _rq_action_buttons(layout)
        for bid, (bx, by, bw, bh) in btns.items():
            if bx <= rx <= bx + bw and by <= ry <= by + bh:
                if bid == "settings":
                    _PENDING_RENDER_SETTINGS_COMP = scene.name
                elif bid == "frame":
                    _ok, msg = exporter.render_composition(scene, mode="FRAME", interactive=True)
                    if ui_state is not None:
                        ui_state.set_status(msg)
                elif bid == "add":
                    _it, msg = exporter.add_comp_to_render_queue(scene, open_queue=True)
                    if ui_state is not None:
                        ui_state.set_status(msg)
                elif bid == "clear":
                    cnt = exporter.clear_done_render_queue(scene)
                    if ui_state is not None:
                        ui_state.set_status(f"Cleared {cnt} finished item(s) from Render Queue")
                elif bid == "render":
                    _ok, _err, msg = exporter.render_all_queued(context, scene)
                    if ui_state is not None:
                        ui_state.set_status(msg)
                return True
        return True

    # Row clicks
    if rq is not None and FOOTER_H <= ry < layout.body_top:
        scroll_y = float(getattr(ml, "timeline_scroll_y", 0.0))
        y_cur = layout.body_top + scroll_y
        cols = _rq_columns(layout.region_w)
        for i, item in enumerate(rq):
            y_top = y_cur
            y_bot = y_cur - RQ_ROW_H
            y_cur = y_bot
            if not (y_bot <= ry <= y_top):
                continue
            ml.active_render_queue_index = i
            if cols["chk"] - 4 <= rx <= cols["chk"] + 22:
                item.enabled = not item.enabled
                exporter.sync_render_queue_across_scenes(scene)
            elif cols["fmt"] <= rx <= cols["fmt"] + 84:
                nxt = exporter.cycle_render_queue_format(scene, i)
                if ui_state is not None:
                    ui_state.set_status(f"'{item.comp_name}' Output Module -> {_RQ_FMT_LABELS.get(nxt, nxt)}")
            elif cols["alpha"] <= rx <= cols["alpha"] + 48:
                item.transparent = not item.transparent
                if item.status in ("DONE", "ERROR"):
                    item.status = "QUEUED"
                exporter.sync_render_queue_across_scenes(scene)
                if ui_state is not None:
                    ui_state.set_status(f"'{item.comp_name}' Alpha -> {'RGBA (Transparent)' if item.transparent else 'RGB'}")
            elif cols["res"] <= rx < cols["rng"]:
                _PENDING_RENDER_SETTINGS_COMP = item.comp_name
            elif cols["rng"] <= rx <= cols["rng"] + 80:
                item.use_work_area = not item.use_work_area
                if item.status in ("DONE", "ERROR"):
                    item.status = "QUEUED"
                exporter.sync_render_queue_across_scenes(scene)
            elif cols["del"] <= rx <= cols["del"] + 24:
                exporter.remove_render_queue_item(scene, i)
                if ui_state is not None:
                    ui_state.set_status("Removed item from Render Queue")
            elif cols["st"] <= rx < cols["del"]:
                if item.status in ("DONE", "ERROR"):
                    item.status = "QUEUED"
                    item.status_message = ""
                    exporter.sync_render_queue_across_scenes(scene)
                    if ui_state is not None:
                        ui_state.set_status(f"Reset '{item.comp_name}' -> Queued")
            elif cols["out"] <= rx < cols["st"]:
                try:
                    bpy.ops.motion_layers.render_queue_edit_item("INVOKE_DEFAULT", item_index=i)
                except Exception:
                    pass
            return True
    return True


def _draw_timeline_footer(scene, layout: TimelineLayout) -> None:
    draw_rect(0, 0, layout.region_w, FOOTER_H, AE_BG_DARK)
    draw_line(0, FOOTER_H, layout.region_w, FOOTER_H, AE_BORDER)
    draw_line(layout.left_w, 0, layout.left_w, FOOTER_H, AE_BORDER)
    # Left: 'Toggle Switches / Modes' button
    draw_text(10, 6, "Toggle Switches / Modes", size=8, color=AE_TEXT_DIM)
    # Right: rounded zoom controls
    rx = layout.region_w - 8
    for lbl, bw in (("Fit", 28), ("+", 20), ("-", 20)):
        rx -= bw + 4
        draw_rounded_rect(rx, 3, bw, FOOTER_H - 6, 3.0, AE_BG_BTN)
        draw_rounded_rect_outline(rx, 3, bw, FOOTER_H - 6, 3.0, AE_BORDER_SUB)
        draw_text(rx + 6, 6, lbl, size=8, color=AE_TEXT)


def _draw_masks_hdr_row(scene, layout: TimelineLayout, row: dict) -> None:
    y_bot = row["y_bot"]
    h = row["h"]
    mid_y = y_bot + h * 0.5
    draw_rect(0, y_bot, layout.region_w, h, (0.098, 0.102, 0.114, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.145, 0.16, 0.8))
    draw_chevron_icon(90.0, mid_y, True, col=AE_AMBER_MASK, size=2.8)
    draw_text(98, y_bot + 4.5, "Masks", size=8, color=AE_AMBER_MASK)
    # Quick mask creation pills on the right side of the Masks header
    bx = layout.left_w - 148
    for lbl, bw in (("+Rect", 42), ("+Ellip", 44), ("+Path", 44)):
        if bx > 152:
            draw_rounded_rect(bx, y_bot + 2, bw, h - 4, 2.5, AE_BG_BTN)
            draw_rounded_rect_outline(bx, y_bot + 2, bw, h - 4, 2.5, AE_BORDER_SUB)
            draw_text(bx + 5, y_bot + 4, lbl, size=8, color=AE_BLUE_TEXT)
        bx += bw + 4


def _draw_mask_item_row(scene, layout: TimelineLayout, row: dict) -> None:
    from . import masks_engine
    ml = scene.motion_layers
    layer = ml.layers[row["layer_index"]]
    m_idx = row["mask_index"]
    if not (0 <= m_idx < len(layer.masks)):
        return
    m = layer.masks[m_idx]
    y_bot = row["y_bot"]
    h = row["h"]
    mid_y = y_bot + h * 0.5
    is_sel = (row["layer_index"] == ml.active_layer_index and m_idx == layer.active_mask_index)
    draw_rect(0, y_bot, layout.region_w, h, (0.14, 0.16, 0.21, 1.0) if is_sel else (0.104, 0.108, 0.118, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.145, 0.16, 0.7))
    draw_chevron_icon(91.0, mid_y, bool(row.get("is_open")), col=AE_TEXT_DIM, size=2.8)
    mc = tuple(m.color)
    draw_rounded_rect(100, y_bot + 4, 10, h - 8, 2.0, (mc[0], mc[1], mc[2], 1.0) if m.enabled else (0.3, 0.3, 0.3, 1.0))
    tag = "Path" if m.shape_type == "CUSTOM" else m.shape_type.title()[:5]
    draw_text(115, y_bot + 4.5, f"{m.name} ({tag})"[:22], size=8, color=AE_TEXT if m.enabled else AE_TEXT_DIM)

    # Mode pill (Add / Sub / Int / None), Invert toggle, Convert-to-Path, Close (X)
    mode_x = layout.left_w - 134
    mode_lbl = masks_engine.MASK_MODE_SHORT.get(m.mode, "Add")
    draw_rounded_rect(mode_x, y_bot + 2, 38, h - 4, 2.5, AE_BG_BTN)
    draw_rounded_rect_outline(mode_x, y_bot + 2, 38, h - 4, 2.5, AE_BORDER_SUB)
    draw_text(mode_x + 5, y_bot + 4, mode_lbl, size=8, color=AE_TEXT if m.mode != "NONE" else AE_TEXT_DIM)

    inv_x = layout.left_w - 92
    draw_rounded_rect(inv_x, y_bot + 2, 30, h - 4, 2.5, AE_BLUE if m.inverted else AE_BG_BTN)
    draw_rounded_rect_outline(inv_x, y_bot + 2, 30, h - 4, 2.5, AE_BLUE_BRIGHT if m.inverted else AE_BORDER_SUB)
    draw_text(inv_x + 5, y_bot + 4, "Inv", size=8, color=(1.0, 1.0, 1.0, 1.0) if m.inverted else AE_TEXT_DIM)

    cvt_x = layout.left_w - 58
    if m.shape_type != "CUSTOM":
        draw_rounded_rect(cvt_x, y_bot + 2, 32, h - 4, 2.5, AE_BG_BTN)
        draw_rounded_rect_outline(cvt_x, y_bot + 2, 32, h - 4, 2.5, AE_BORDER_SUB)
        draw_text(cvt_x + 3, y_bot + 4, "Path", size=8, color=AE_BLUE_TEXT)

    del_x = layout.left_w - 22
    draw_rounded_rect(del_x, y_bot + 2, 16, h - 4, 2.5, AE_BG_BTN)
    draw_rounded_rect_outline(del_x, y_bot + 2, 16, h - 4, 2.5, AE_BORDER_SUB)
    draw_close_icon(del_x + 8.0, mid_y, AE_TEXT_DIM, r=2.6)


def _draw_effects_hdr_row(scene, layout: TimelineLayout, row: dict) -> None:
    y_bot = row["y_bot"]
    h = row["h"]
    draw_rect(0, y_bot, layout.region_w, h, (0.098, 0.102, 0.112, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.145, 0.16, 0.8))
    draw_chevron_icon(90.0, y_bot + h * 0.5, True, col=AE_PURPLE_FX, size=2.8)
    draw_text(98, y_bot + 4.5, "Effects", size=8, color=AE_TEXT)


def _draw_effect_item_row(scene, layout: TimelineLayout, row: dict) -> None:
    ml = scene.motion_layers
    layer = ml.layers[row["layer_index"]]
    eff = layer.effects[row["effect_index"]]
    y_bot = row["y_bot"]
    h = row["h"]
    mid_y = y_bot + h * 0.5
    draw_rect(0, y_bot, layout.region_w, h, (0.104, 0.108, 0.118, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.135, 0.14, 0.15, 0.7))
    draw_chevron_icon(91.0, mid_y, bool(row.get("is_open")), col=AE_TEXT_DIM, size=2.8)
    draw_rounded_rect(98, y_bot + 3, 16, h - 6, 2.5, (0.28, 0.18, 0.42, 0.95) if eff.enabled else (0.16, 0.17, 0.20, 1.0))
    draw_text(101, y_bot + 4.5, "fx", size=8, color=AE_PURPLE_FX if eff.enabled else AE_TEXT_DIM)
    draw_text(119, y_bot + 4.5, eff.name[:22], size=8, color=AE_TEXT if eff.enabled else AE_TEXT_DIM)


def _draw_text_anim_hdr_row(scene, layout: TimelineLayout, row: dict) -> None:
    y_bot = row["y_bot"]
    h = row["h"]
    draw_rect(0, y_bot, layout.region_w, h, (0.098, 0.102, 0.112, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.145, 0.16, 0.8))
    draw_chevron_icon(90.0, y_bot + h * 0.5, True, col=AE_PURPLE_FX, size=2.8)
    draw_text(98, y_bot + 4.5, "Text Animator", size=8, color=AE_PURPLE_FX)


def _draw_transform_hdr_row(scene, layout: TimelineLayout, row: dict) -> None:
    y_bot = row["y_bot"]
    h = row["h"]
    draw_rect(0, y_bot, layout.region_w, h, (0.098, 0.102, 0.112, 1.0))
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.145, 0.16, 0.8))
    draw_chevron_icon(90.0, y_bot + h * 0.5, True, col=AE_TEXT_DIM, size=2.8)
    draw_text(98, y_bot + 4.5, "Transform", size=8, color=AE_TEXT)
    rx = layout.left_w - 52
    draw_text(rx + 4, y_bot + 4.5, "Reset", size=8, color=AE_BLUE_TEXT)


_TL_PROP_PILLS = (
    (316, 26, "All", "ALL", None),
    (345, 20, "A", "A", "show_anchor"),
    (368, 20, "P", "P", "show_position"),
    (391, 20, "S", "S", "show_scale"),
    (414, 20, "R", "R", "show_rotation"),
    (437, 20, "T", "T", "show_opacity"),
    (460, 20, "M", "M", "show_masks"),
    (483, 20, "U", "U", None),
)

_LAST_ROW_CLICK = {"time": 0.0, "layer_index": -1}


def _draw_timeline_action_bar(scene, layout: TimelineLayout, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    y = layout.bar_y
    ml = scene.motion_layers
    draw_rect(0, y, layout.region_w, BAR_H, AE_BG_PANEL)
    draw_line(0, y, layout.region_w, y, AE_BORDER)

    # Authentic EffectCraft / AE Stacked Big Blue Timecode (0:00:00:00 over 00001 (30 fps))
    tc = ae_studio_ui.format_time_display(scene)
    if getattr(ml, "time_display_frames", False):
        sub_tc = f"{ae_studio_ui.format_timecode(scene.frame_current, scene.render.fps)} ({scene.render.fps} fps)"
    else:
        sub_tc = f"{scene.frame_current:05d} ({scene.render.fps} fps)"
    tc_hov = (
        ui_state is not None
        and ui_state.floating_menu is None
        and 4 <= ui_state.hover_x <= 134
        and y <= ui_state.hover_y <= y + BAR_H
    )
    if tc_hov:
        draw_rounded_rect(4, y + 2, 130, BAR_H - 4, 3.0, AE_BG_HOVER)
    draw_text(10, y + 16, tc, size=12, color=(0.56, 0.86, 1.0, 1.0) if tc_hov else AE_BLUE_TEXT)
    draw_text(10, y + 3, sub_tc, size=8, color=AE_TEXT_DIM)

    # Quick Layer / Keyframe action buttons (rounded with subtle sheen & hover)
    btns = [
        (140, 36, "F9"),
        (180, 36, "Split"),
        (220, 34, "Dup"),
        (258, 32, "Del"),
    ]
    for bx, bw, lbl in btns:
        if bx + bw > layout.left_w - 6:
            break
        hov = (
            ui_state is not None
            and ui_state.floating_menu is None
            and bx <= ui_state.hover_x <= bx + bw
            and y + 7 <= ui_state.hover_y <= y + 27
        )
        draw_rounded_rect(bx, y + 7, bw, 20, 3.0, AE_BG_HOVER if hov else AE_BG_BTN)
        draw_rounded_rect_outline(bx, y + 7, bw, 20, 3.0, (0.34, 0.36, 0.42, 0.95) if hov else AE_BORDER_SUB)
        draw_text(bx + 6, y + 12, lbl, size=8, color=(1.0, 1.0, 1.0, 1.0) if hov else AE_TEXT)

    # Transform & Mask property quick-toggle pills (All | A | P | S | R | T | M | U)
    active_layer = layer_manager.get_active_layer(scene)
    for bx, bw, lbl, key, attr in _TL_PROP_PILLS:
        if bx + bw > layout.left_w - 6:
            break
        is_on = False
        if active_layer is not None and active_layer.expanded:
            if key == "ALL":
                is_on = (not getattr(active_layer, "show_animated_only", False)) and all(
                    getattr(active_layer, a) for a in ("show_anchor", "show_position", "show_scale", "show_rotation", "show_opacity")
                )
            elif key == "U":
                is_on = bool(getattr(active_layer, "show_animated_only", False))
            elif attr is not None:
                is_on = bool(getattr(active_layer, attr))
        hov = (
            ui_state is not None
            and ui_state.floating_menu is None
            and bx <= ui_state.hover_x <= bx + bw
            and y + 7 <= ui_state.hover_y <= y + 27
        )
        bg = AE_BLUE if is_on else (AE_BG_HOVER if hov else AE_BG_BTN)
        fg = (1.0, 1.0, 1.0, 1.0) if (is_on or hov) else AE_TEXT_DIM
        draw_rounded_rect(bx, y + 7, bw, 20, 3.0, bg)
        draw_rounded_rect_outline(bx, y + 7, bw, 20, 3.0, AE_BLUE_BRIGHT if is_on else AE_BORDER_SUB)
        draw_text(bx + 5, y + 12, lbl, size=8, color=fg)

    # Right side of Action Bar: compact Comp icon + name, resolution & active frame range
    draw_comp_icon(layout.track_x + 12, y + BAR_H * 0.5, AE_TEXT_DIM)
    n_comp_f = max(1, layout.f_end - layout.f_start + 1)
    draw_text(
        layout.track_x + 22,
        y + 12,
        f"{scene.name[:16]}  ·  {scene.render.resolution_x}x{scene.render.resolution_y}  ·  F{layout.f_start}–F{layout.f_end} ({n_comp_f}f)",
        size=8,
        color=AE_TEXT_DIM,
    )


def _draw_ruler_and_work_area(scene: bpy.types.Scene, layout: TimelineLayout, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    hy = layout.header_y
    ml = scene.motion_layers
    show_frames = bool(getattr(ml, "time_display_frames", False))

    # Three distinct AE-style horizontal bands inside HEADER_H (38px):
    #   Top    (hy+27..hy+37, 10px): Comp Frame Range slider (frame_start..frame_end)
    #   Middle (hy+11..hy+26, 15px): Time Ruler ticks & frame/timecode labels
    #   Bottom (hy+0 ..hy+10, 10px): Active Preview / Work Area slider + green RAM cache bar
    top_y = hy + 27.0
    top_h = 10.0
    bot_y = hy + 0.5
    bot_h = 9.5

    draw_rect(layout.track_x, top_y - 0.5, layout.track_w, top_h + 1.0, (0.075, 0.078, 0.088, 1.0))
    draw_line(layout.track_x, top_y - 0.5, layout.region_w, top_y - 0.5, (0.18, 0.19, 0.22, 0.95))
    draw_rect(layout.track_x, hy, layout.track_w, 11.0, (0.082, 0.086, 0.096, 1.0))
    draw_line(layout.track_x, hy + 11.0, layout.region_w, hy + 11.0, (0.20, 0.21, 0.24, 0.95))

    # Darken out-of-range ruler regions (< frame_start or > frame_end)
    rx_start = layout.frame_to_x(layout.f_start)
    rx_end = layout.frame_to_x(layout.f_end)
    if rx_start > layout.track_x:
        w_pre = min(rx_start, float(layout.region_w)) - layout.track_x
        if w_pre > 0.5:
            draw_rect(layout.track_x, hy, w_pre, HEADER_H, (0.03, 0.032, 0.04, 0.58))
    if rx_end < layout.region_w:
        x_post = max(float(layout.track_x), rx_end)
        w_post = float(layout.region_w) - x_post
        if w_post > 0.5:
            draw_rect(x_post, hy, w_post, HEADER_H, (0.03, 0.032, 0.04, 0.58))

    # --- BAND 1 (TOP): Comp Frame Range Slider (wider 14px grabbable brackets) ---
    hov_top = (
        ui_state is not None
        and ui_state.floating_menu is None
        and top_y - 1.0 <= ui_state.hover_y <= hy + HEADER_H
    )
    hw_comp = 14.0
    cx0 = max(float(layout.track_x), min(float(layout.region_w) - hw_comp, rx_start))
    cx1 = max(cx0 + hw_comp, min(float(layout.region_w), rx_end))
    if cx1 > cx0:
        draw_rounded_rect(cx0, top_y, cx1 - cx0, top_h, 2.0, (0.21, 0.23, 0.27, 0.95))
        draw_rounded_rect_outline(cx0, top_y, cx1 - cx0, top_h, 2.0, (0.36, 0.40, 0.46, 0.90))
    if layout.track_x - 2.0 <= rx_start <= layout.region_w:
        hov_cl = hov_top and (cx0 - 2.0 <= ui_state.hover_x <= cx0 + hw_comp + 2.0)
        lcol = (0.48, 0.84, 1.0, 1.0) if hov_cl else (0.30, 0.64, 0.84, 0.96)
        draw_rounded_rect(cx0, top_y, hw_comp, top_h, 2.0, lcol)
        draw_line(cx0 + 5.0, top_y + 2.0, cx0 + 5.0, top_y + top_h - 2.0, (0.08, 0.14, 0.20, 0.85))
        draw_line(cx0 + 8.5, top_y + 2.0, cx0 + 8.5, top_y + top_h - 2.0, (0.08, 0.14, 0.20, 0.85))
    if layout.track_x <= rx_end <= layout.region_w + 2.0:
        ex_cap = max(float(layout.track_x), cx1 - hw_comp)
        hov_cr = hov_top and (ex_cap - 2.0 <= ui_state.hover_x <= ex_cap + hw_comp + 2.0)
        rcol = (1.0, 0.72, 0.36, 1.0) if hov_cr else (0.92, 0.54, 0.20, 0.96)
        draw_rounded_rect(ex_cap, top_y, hw_comp, top_h, 2.0, rcol)
        draw_line(ex_cap + 5.0, top_y + 2.0, ex_cap + 5.0, top_y + top_h - 2.0, (0.22, 0.10, 0.04, 0.88))
        draw_line(ex_cap + 8.5, top_y + 2.0, ex_cap + 8.5, top_y + top_h - 2.0, (0.22, 0.10, 0.04, 0.88))

    # --- BAND 3 (BOTTOM): Active Preview / Work Area Slider (distinct AE blue brackets + green RAM bar!) ---
    from . import ram_cache
    w_start = scene.frame_preview_start if scene.use_preview_range else scene.frame_start
    w_end = scene.frame_preview_end if scene.use_preview_range else scene.frame_end
    hw_work = 10.0
    wx0 = max(float(layout.track_x), min(float(layout.region_w) - hw_work, layout.frame_to_x(w_start)))
    wx1 = max(wx0 + hw_work, min(float(layout.region_w), layout.frame_to_x(w_end)))
    hov_bot = (
        ui_state is not None
        and ui_state.floating_menu is None
        and hy <= ui_state.hover_y <= hy + 11.0
    )
    if wx1 > wx0:
        hov_wm = hov_bot and (wx0 + hw_work < ui_state.hover_x < wx1 - hw_work)
        wbar_col = (0.22, 0.36, 0.56, 0.92) if hov_wm else COL_WORKAREA
        draw_rounded_rect(wx0, bot_y, wx1 - wx0, bot_h - 2.0, 1.5, wbar_col)
        # Uncached dark trough under the green RAM preview strip
        draw_rect(wx0, hy + 8.2, wx1 - wx0, 2.2, (0.055, 0.068, 0.060, 0.95))
        # Left & Right AE Blue Work Area brackets (always grabbable!)
        hov_wl = hov_bot and (wx0 - 2.0 <= ui_state.hover_x <= wx0 + hw_work + 2.0)
        hov_wr = hov_bot and (wx1 - hw_work - 2.0 <= ui_state.hover_x <= wx1 + 2.0)
        draw_rounded_rect(wx0, bot_y, hw_work, bot_h - 1.5, 1.5, AE_BLUE_BRIGHT if hov_wl else AE_BLUE)
        draw_rounded_rect(wx1 - hw_work, bot_y, hw_work, bot_h - 1.5, 1.5, AE_BLUE_BRIGHT if hov_wr else AE_BLUE)
        draw_line(wx0 + 4.5, bot_y + 1.8, wx0 + 4.5, bot_y + bot_h - 3.2, (0.76, 0.92, 1.0, 0.85))
        draw_line(wx1 - 5.5, bot_y + 1.8, wx1 - 5.5, bot_y + bot_h - 3.2, (0.76, 0.92, 1.0, 0.85))

    # Bright AE green bar on every genuinely cached frame span
    frame_px = max(2.0, layout.track_w / max(1.0, layout.vis_span))
    for r0, r1 in ram_cache.get_cached_frame_runs(scene):
        gx0 = max(layout.track_x, layout.frame_to_x(r0))
        gx1 = min(layout.region_w, layout.frame_to_x(r1) + frame_px)
        if gx1 > gx0:
            draw_rect(gx0, hy + 8.2, gx1 - gx0, 2.2, COL_RAM_GREEN)

    # Active caching progress tick (bright cyan-green) while progressive RAM Preview is caching
    c_stats = ram_cache.get_cache_stats(scene)
    if c_stats["is_caching"] and c_stats["caching_frame"] >= 0:
        cx_c = layout.frame_to_x(c_stats["caching_frame"])
        if layout.track_x <= cx_c <= layout.region_w:
            draw_rect(cx_c, hy + 7.2, max(3.0, frame_px), 3.2, (0.35, 0.96, 0.65, 1.0))

    # --- BAND 2 (MIDDLE): Major + Minor Frame/Timecode tick marks ---
    px_per_frame = layout.track_w / max(1.0, layout.vis_span)
    step = None
    for cand in (1, 2, 5, 10, 15, 20, 25, 30, 50, 60, 100, 120, 250, 500, 1000):
        if cand * px_per_frame >= 54:
            step = cand
            break
    if step is None:
        step = max(1, int(math.ceil(54.0 / max(1e-4, px_per_frame))))

    sub_div = 5 if step % 5 == 0 else (4 if step % 4 == 0 else (2 if step % 2 == 0 else 1))
    minor_step = step // sub_div if sub_div > 1 else 0

    first_tick = int(math.floor(layout.vis_start / step)) * step
    last_tick = int(math.ceil(layout.vis_start + layout.vis_span)) + step
    fps = getattr(scene.render, "fps", 30)
    for f in range(first_tick, last_tick + 1, step):
        tx = layout.frame_to_x(f)
        if layout.track_x + 1 <= tx <= layout.region_w - 2:
            in_rng = (layout.f_start <= f <= layout.f_end)
            tick_col = (0.40, 0.40, 0.40, 0.85) if in_rng else (0.24, 0.24, 0.26, 0.55)
            lbl_col = AE_TEXT_DIM if in_rng else (0.36, 0.37, 0.40, 0.65)
            draw_line(tx, hy + 11, tx, hy + 18, tick_col)
            draw_line(tx, FOOTER_H, tx, hy, (0.145, 0.145, 0.145, 0.55 if in_rng else 0.28))
            lbl = ae_studio_ui.format_ruler_tick(f, fps, show_frames=show_frames)
            draw_text(tx + 3, hy + 14.5, lbl, size=8, color=lbl_col)
        if minor_step > 0 and minor_step * px_per_frame >= 6.0:
            for k in range(1, sub_div):
                mx = layout.frame_to_x(f + k * minor_step)
                if layout.track_x + 1 <= mx <= layout.region_w - 2:
                    draw_line(mx, hy + 11, mx, hy + 14.5, (0.28, 0.28, 0.28, 0.75))

    # Crisp Comp Start & Comp End boundary hairlines across the ruler
    if layout.track_x <= rx_start <= layout.region_w:
        draw_line(rx_start, hy, rx_start, hy + HEADER_H, (0.36, 0.72, 0.88, 0.80))
    if layout.track_x <= rx_end <= layout.region_w:
        draw_line(rx_end, hy, rx_end, hy + HEADER_H, (0.96, 0.56, 0.22, 0.92))

    # Hover preview hairline + time pill when cursor is over the middle ruler band
    if (
        ui_state is not None
        and ui_state.floating_menu is None
        and layout.track_x <= ui_state.hover_x <= layout.region_w
        and hy + 11.0 <= ui_state.hover_y < top_y
    ):
        hx = ui_state.hover_x
        hf = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(hx)))
        draw_line(hx, FOOTER_H, hx, top_y, (0.55, 0.78, 1.0, 0.45))
        htxt = ae_studio_ui.format_time_display(scene, hf)
        pw = max(46.0, len(htxt) * 6.2 + 10.0)
        px_pill = min(layout.region_w - pw - 2, hx + 6)
        draw_rect(px_pill, hy + 11, pw, 14, (0.07, 0.10, 0.16, 0.94))
        draw_rect_outline(px_pill, hy + 11, pw, 14, AE_BLUE)
        draw_text(px_pill + 5, hy + 14, htxt, size=8, color=(0.85, 0.94, 1.0, 1.0))


def _draw_layer_row(scene: bpy.types.Scene, layout: TimelineLayout, row: dict) -> None:
    ml = scene.motion_layers
    idx = row["layer_index"]
    layer = ml.layers[idx]
    y_bot = row["y_bot"]
    h = row["h"]

    is_active = (idx == ml.active_layer_index)
    is_selected = is_active or (idx in _SELECTED_LAYERS)
    bg = COL_ROW_ACTIVE if is_selected else (COL_ROW_EVEN if idx % 2 == 0 else COL_ROW_ODD)
    draw_rect(0, y_bot, layout.region_w, h, bg)
    if is_selected:
        draw_rect(0, y_bot, 2.5, h, AE_BLUE_BRIGHT if is_active else AE_BLUE)
    draw_line(0, y_bot, layout.region_w, y_bot, (0.145, 0.155, 0.185, 0.85))

    cy = y_bot + 7
    mid_y = y_bot + h * 0.5

    # Crisp vector Eye, Solo, and Lock switches
    draw_eye_icon(16.5, mid_y, bool(layer.visible))
    draw_solo_icon(37.0, mid_y, bool(layer.solo))
    draw_lock_icon(55.0, mid_y, bool(layer.locked))

    # Rounded Color Label square (clickable to cycle label color!)
    lbl_rgba = LABEL_COLOR_RGBA.get(layer.label_color, AE_BLUE)
    draw_rounded_rect(68, y_bot + 5, 11, h - 10, 2.0, lbl_rgba)

    # Crisp filled vector twirl-down chevron
    draw_chevron_icon(86.5, mid_y, bool(layer.expanded), col=AE_TEXT if is_active else AE_TEXT_DIM, size=3.2)

    # Authentic vector Layer-Type Icon + # + Name
    draw_rounded_rect(96, y_bot + 4.5, 16, h - 9, 2.5, (0.155, 0.165, 0.195, 1.0))
    icon_col = tuple(layer.solid_color[:3]) + (1.0,) if layer.layer_type == "SOLID" else lbl_rgba
    draw_layer_type_icon(layer.layer_type, 104.0, mid_y, icon_col)

    name_max = max(8, int((layout.left_w - 350) / 6.3))
    disp_name = layer.name[:name_max] + (".." if len(layer.name) > name_max else "")
    draw_text(117, cy, f"{idx + 1}  {disp_name}", size=10, color=(0.98, 0.99, 1.0, 1.0) if (is_active and layer.visible) else (AE_TEXT if layer.visible else AE_TEXT_DIM))

    # fx switch pill
    fx_x = layout.left_w - 228
    has_fx = len(layer.effects) > 0
    fx_on = has_fx and layer.effects_enabled
    draw_rounded_rect(fx_x, y_bot + 4, 22, h - 8, 3.0, AE_PURPLE_FX if fx_on else (0.16, 0.17, 0.20, 1.0))
    draw_text(fx_x + 4.5, cy, "fx", size=9, color=(0.05, 0.05, 0.08, 1.0) if fx_on else AE_TEXT_DIM)

    # 3D Cube Switch (crisp isometric cube!)
    c3d_x = layout.left_w - 202
    draw_rounded_rect(c3d_x, y_bot + 4, 24, h - 8, 3.0, (0.10, 0.26, 0.31, 1.0) if layer.is_3d else (0.16, 0.17, 0.20, 1.0))
    if layer.is_3d:
        draw_rounded_rect_outline(c3d_x, y_bot + 4, 24, h - 8, 3.0, (0.18, 0.72, 0.80, 0.85))
    draw_cube_icon(c3d_x + 12.0, mid_y, bool(layer.is_3d))

    # Blend Mode dropdown pill
    bm_x = layout.left_w - 172
    draw_rounded_rect(bm_x, y_bot + 4, 52, h - 8, 2.5, (0.155, 0.165, 0.195, 1.0))
    draw_rounded_rect_outline(bm_x, y_bot + 4, 52, h - 8, 2.5, AE_BORDER_SUB)
    draw_text(bm_x + 4, cy, BLEND_SHORT.get(layer.blend_mode, "Normal")[:6], size=8, color=AE_TEXT)
    draw_caret_down(bm_x + 45.5, mid_y - 0.5, AE_TEXT_DIM, size=2.2)

    # Track Matte dropdown pill
    tm_x = layout.left_w - 116
    tm_on = layer.track_matte_type != "NONE"
    draw_rounded_rect(tm_x, y_bot + 4, 54, h - 8, 2.5, (0.26, 0.22, 0.44, 1.0) if tm_on else (0.155, 0.165, 0.195, 1.0))
    draw_rounded_rect_outline(tm_x, y_bot + 4, 54, h - 8, 2.5, AE_PURPLE_FX if tm_on else AE_BORDER_SUB)
    draw_text(tm_x + 4, cy, MATTE_SHORT.get(layer.track_matte_type, "None")[:7], size=8, color=AE_TEXT if tm_on else AE_TEXT_DIM)

    # Parent picker pill
    par_x = layout.left_w - 58
    par_name = layer.parent_object.name.replace("ML_", "")[:7] if layer.parent_object else "None"
    draw_rounded_rect(par_x, y_bot + 4, 52, h - 8, 2.5, (0.14, 0.22, 0.34, 1.0) if layer.parent_object else (0.155, 0.165, 0.195, 1.0))
    draw_rounded_rect_outline(par_x, y_bot + 4, 52, h - 8, 2.5, AE_BLUE_DIM if layer.parent_object else AE_BORDER_SUB)
    draw_text(par_x + 4, cy, par_name, size=8, color=AE_BLUE_TEXT if layer.parent_object else AE_TEXT_DIM)

    # Right Track Rounded Beveled Layer Duration Bar
    bx0 = max(layout.track_x, layout.frame_to_x(layer.in_frame))
    bx1 = min(layout.region_w, layout.frame_to_x(layer.out_frame))
    if bx1 > bx0 + 2:
        bw_bar = bx1 - bx0
        bar_col = (lbl_rgba[0] * 0.66, lbl_rgba[1] * 0.66, lbl_rgba[2] * 0.66, 0.90 if layer.visible else 0.30)
        draw_rounded_rect(bx0, y_bot + 3, bw_bar, h - 6, 3.0, bar_col)
        # Bright In/Out end-cap trim handles
        draw_rounded_rect(bx0, y_bot + 3, min(5.0, bw_bar), h - 6, 2.0, lbl_rgba)
        draw_rounded_rect(max(bx0, bx1 - 5.0), y_bot + 3, min(5.0, bw_bar), h - 6, 2.0, lbl_rgba)
        if bw_bar > 54:
            draw_text(bx0 + 9, cy, layer.name[:22], size=9, color=(0.04, 0.05, 0.07, 0.94))
        if is_active:
            draw_rounded_rect_outline(bx0, y_bot + 3, bw_bar, h - 6, 3.0, (0.95, 0.98, 1.0, 0.92))

    # Summary keyframe diamonds on layer row
    for kf in animation.get_layer_keyframe_frames(scene, idx):
        kx = layout.frame_to_x(kf)
        if layout.track_x <= kx <= layout.region_w:
            draw_keyframe_diamond(kx, mid_y, 3.8, kf == scene.frame_current, eased=True)


_PROP_SPECS = {
    "position": (0.03, None, None, "{:.2f}"),
    "anchor_point": (0.03, None, None, "{:.2f}"),
    "scale": (0.5, 0.0, 2000.0, "{:.0f}"),
    "rotation": (0.5, -3600.0, 3600.0, "{:.1f}\u00b0"),
    "opacity": (0.5, 0.0, 100.0, "{:.0f}%"),
    "trim_end": (0.5, 0.0, 100.0, "{:.0f}%"),
    "gp_write_on_start": (0.5, 0.0, 100.0, "{:.0f}%"),
    "gp_write_on_end": (0.5, 0.0, 100.0, "{:.0f}%"),
}


def get_prop_value_layout(layout: TimelineLayout, layer, row: dict) -> tuple[tuple | None, list[dict]]:
    """Compute exact (link_rect, value_boxes) for a timeline property row (shared by draw & hit-test)."""
    prop_name = row["prop_name"]
    tk = row.get("target_kind", "LAYER")
    y_bot = float(row["y_bot"])
    h = float(row["h"])
    by = y_bot + 2.0
    bh = max(14.0, h - 4.0)
    gap = 3.0

    area_w = min(228.0, max(168.0, float(layout.left_w - 200)))
    area_x = float(layout.left_w) - area_w - 8.0

    link_rect = None
    boxes_x = area_x
    boxes_w = area_w
    if tk == "LAYER" and prop_name == "scale":
        link_w = 20.0
        link_rect = (area_x, by, link_w, bh)
        boxes_x = area_x + link_w + gap
        boxes_w = area_w - link_w - gap

    if tk == "LAYER":
        step, mn, mx, fmt = _PROP_SPECS.get(prop_name, (0.1, None, None, "{:.2f}"))
        axes = ae_studio_ui.get_prop_axes(prop_name, layer.is_3d)
    elif tk == "MASK" and row.get("param_kind") == "VEC2":
        step = float(row.get("step", 0.005))
        mn = row.get("min_val")
        mx = row.get("max_val")
        fmt = row.get("fmt", "{:.2f}")
        axes = [0, 1]
    else:
        step = float(row.get("step", 0.05))
        mn = row.get("min_val")
        mx = row.get("max_val")
        fmt = row.get("fmt", "{:.2f}")
        axes = []

    boxes = []
    if axes:
        n = len(axes)
        if n == 1:
            bw = min(100.0, boxes_w)
            bx0 = area_x + area_w - bw
            boxes.append({
                "rect": (bx0, by, bw, bh),
                "vec_index": axes[0],
                "vec_axes": axes,
                "fmt": fmt,
                "step": step,
                "min_val": mn,
                "max_val": mx,
            })
        else:
            bw = (boxes_w - gap * (n - 1)) / n
            for i_ax, ax in enumerate(axes):
                bx = boxes_x + i_ax * (bw + gap)
                boxes.append({
                    "rect": (bx, by, bw, bh),
                    "vec_index": ax,
                    "vec_axes": axes,
                    "fmt": fmt,
                    "step": step,
                    "min_val": mn,
                    "max_val": mx,
                })
    else:
        bw = min(100.0, boxes_w)
        bx0 = area_x + area_w - bw
        boxes.append({
            "rect": (bx0, by, bw, bh),
            "vec_index": -1,
            "vec_axes": [],
            "fmt": fmt,
            "step": step,
            "min_val": mn,
            "max_val": mx,
        })
    return link_rect, boxes


def _draw_prop_row(scene: bpy.types.Scene, layout: TimelineLayout, row: dict, ui_state: ae_studio_ui.StudioUIState | None = None) -> None:
    ml = scene.motion_layers
    idx = row["layer_index"]
    layer = ml.layers[idx]
    prop_name = row["prop_name"]
    tk = row.get("target_kind", "LAYER")
    e_idx = row.get("effect_index", -1)
    dp = row.get("data_path", prop_name)
    y_bot = row["y_bot"]
    h = row["h"]
    mid_y = y_bot + h * 0.5

    draw_rect(0, y_bot, layout.region_w, h, COL_PROP_ROW)
    draw_line(0, y_bot, layout.region_w, y_bot, (0.14, 0.148, 0.172, 0.65))

    is_anim = animation.has_property_keyframes(scene, idx, dp)
    is_at = animation.has_keyframe_at_frame(scene, idx, dp, scene.frame_current)

    # Crisp vector AE Keyframe navigator (< ◆ >)
    nav_col = AE_TEXT if is_anim else (0.36, 0.39, 0.45, 0.85)
    draw_triangle((48.5, mid_y + 3.0), (48.5, mid_y - 3.0), (44.0, mid_y), nav_col)
    draw_keyframe_diamond(60.0, mid_y, 3.8, is_at, eased=False)
    draw_triangle((71.5, mid_y + 3.0), (71.5, mid_y - 3.0), (76.0, mid_y), nav_col)

    # Circular glowing Stopwatch icon
    draw_stopwatch_icon(94, mid_y, is_anim)

    # Property label (slightly indented for nested Effect / Mask / Text Animator params)
    lbl_x = 114 if tk in ("EFFECT", "MASK", "TEXT_ANIM") else 108
    draw_text(lbl_x, y_bot + 6, row["label"][:18], size=10 if tk == "LAYER" else 9, color=AE_TEXT if is_anim else AE_TEXT_DIM)

    # Read target value from Layer, Effect, Mask, or Text Animator
    if tk == "EFFECT":
        if not (0 <= e_idx < len(layer.effects)):
            return
        val = getattr(layer.effects[e_idx], prop_name)
    elif tk == "MASK":
        if not (0 <= e_idx < len(layer.masks)):
            return
        val = getattr(layer.masks[e_idx], prop_name)
    elif tk == "TEXT_ANIM":
        val = getattr(layer.text_animator, prop_name)
    else:
        val = getattr(layer, prop_name)

    link_rect, boxes = get_prop_value_layout(layout, layer, row)
    if link_rect is not None:
        lx, ly, lw_b, lh_b = link_rect
        linked = bool(layer.scale_linked)
        draw_rounded_rect(lx, ly, lw_b, lh_b, 2.5, AE_BLUE if linked else AE_BG_BTN)
        draw_rounded_rect_outline(lx, ly, lw_b, lh_b, 2.5, AE_BLUE_BRIGHT if linked else AE_BORDER_SUB)
        draw_link_icon(lx + lw_b * 0.5, ly + lh_b * 0.5, linked)

    if row.get("param_kind") == "COLOR":
        if boxes:
            bx, by, bw, bh = boxes[0]["rect"]
            col = tuple(val)
            draw_rounded_rect(bx + bw - 48, by + 2, 46, max(10, bh - 4), 2.5, (col[0], col[1], col[2], 1.0))
            draw_rounded_rect_outline(bx + bw - 48, by + 2, 46, max(10, bh - 4), 2.5, AE_BORDER_SUB)
    elif row.get("param_kind") == "PATH":
        if boxes and tk == "MASK" and 0 <= e_idx < len(layer.masks):
            from . import masks_engine
            m = layer.masks[e_idx]
            lbl_txt = f"Key {len(masks_engine.parse_path_points(m))} pts" if m.shape_type == "CUSTOM" else "Key Path"
            bx, by, bw, bh = boxes[0]["rect"]
            draw_rounded_rect(bx, by + 1, bw, max(12, bh - 2), 2.5, (0.16, 0.24, 0.34, 1.0) if is_at else AE_BG_BTN)
            draw_rounded_rect_outline(bx, by + 1, bw, max(12, bh - 2), 2.5, AE_BLUE_BRIGHT if is_at else AE_BORDER_SUB)
            draw_text(bx + 6, by + 4, lbl_txt, size=8, color=AE_BLUE_TEXT)
    else:
        for box in boxes:
            bx, by, bw, bh = box["rect"]
            vi = box["vec_index"]
            fval = float(val[vi]) if vi >= 0 else float(val)
            ae_studio_ui.draw_scrub_field_visual(
                ui_state, bx, by, bw, bh, fval,
                fmt=box["fmt"], target_kind=tk, prop_name=prop_name,
                vec_index=vi, effect_index=e_idx, layer_index=idx,
            )

    # Individual Draggable Beveled Keyframe Diamonds on right track
    for kf in animation.get_layer_keyframe_frames(scene, idx, dp):
        kx = layout.frame_to_x(kf)
        if layout.track_x <= kx <= layout.region_w:
            is_sel = (idx, dp, int(kf)) in _SELECTED_KEYFRAMES
            is_cur = (kf == scene.frame_current)
            if is_sel:
                draw_keyframe_diamond(kx, mid_y, 5.8, True, eased=False)
            else:
                draw_keyframe_diamond(kx, mid_y, 4.8, is_cur, eased=not is_cur)


# ---------------------------------------------------------------------------
# Multi-Keyframe Selection, Box Select, Move, Ease & Universal Delete Helpers
# ---------------------------------------------------------------------------

_SELECTED_KEYFRAMES: set[tuple[int, str, int]] = set()
_SELECTED_LAYERS: set[int] = set()
_SELECTED_TIMELINE_ITEM: dict = {}


def get_selected_keyframes() -> set[tuple[int, str, int]]:
    return set(_SELECTED_KEYFRAMES)


def clear_keyframe_selection() -> None:
    _SELECTED_KEYFRAMES.clear()


def get_selected_layers() -> set[int]:
    return set(_SELECTED_LAYERS)


def clear_layer_selection() -> None:
    _SELECTED_LAYERS.clear()


def get_selected_timeline_item() -> dict:
    return dict(_SELECTED_TIMELINE_ITEM)


def clear_timeline_selection() -> None:
    _SELECTED_KEYFRAMES.clear()
    _SELECTED_LAYERS.clear()
    _SELECTED_TIMELINE_ITEM.clear()


def _collect_keyframes_in_rect(scene, layout: TimelineLayout, x0: float, y0: float, x1: float, y1: float) -> set[tuple[int, str, int]]:
    """Return all (layer_index, data_subpath, frame) keyframes whose diamond falls inside [x0..x1] x [y0..y1]."""
    rx0, rx1 = min(x0, x1) - 6.0, max(x0, x1) + 6.0
    ry0, ry1 = min(y0, y1) - 4.0, max(y0, y1) + 4.0
    hits: set[tuple[int, str, int]] = set()
    for row in layout.rows:
        rk = row["kind"]
        if rk in ("LAYER", "MASKS_HDR", "MASK_ITEM", "EFFECTS_HDR", "EFFECT_ITEM", "TEXT_ANIM_HDR", "TRANSFORM_HDR"):
            continue
        mid_y = (row["y_bot"] + row["y_top"]) * 0.5
        if not (ry0 <= mid_y <= ry1):
            continue
        idx = row["layer_index"]
        dp = row.get("data_subpath", row.get("prop_name", ""))
        if not dp:
            continue
        for kf in animation.get_layer_keyframe_frames(scene, idx, dp):
            kx = layout.frame_to_x(kf)
            if rx0 <= kx <= rx1:
                hits.add((idx, dp, int(kf)))
    return hits


def _collect_layers_in_rect(scene, layout: TimelineLayout, x0: float, y0: float, x1: float, y1: float) -> set[int]:
    """Return all layer indices whose row (left panel) or layer bar (right track) intersects [x0..x1] x [y0..y1]."""
    rx0, rx1 = min(x0, x1), max(x0, x1)
    ry0, ry1 = min(y0, y1), max(y0, y1)
    ml = scene.motion_layers
    hits: set[int] = set()
    for row in layout.rows:
        if row["kind"] != "LAYER":
            continue
        if row["y_top"] < ry0 or row["y_bot"] > ry1:
            continue
        idx = row["layer_index"]
        if not (0 <= idx < len(ml.layers)):
            continue
        # Marquee overlapping the left layer-list panel selects the layer row directly
        if rx0 < layout.left_w:
            hits.add(idx)
            continue
        # Marquee in the right track area selects any layer whose duration bar overlaps [rx0..rx1]
        layer = ml.layers[idx]
        bx0 = layout.frame_to_x(layer.in_frame)
        bx1 = layout.frame_to_x(layer.out_frame)
        if bx1 >= rx0 and bx0 <= rx1:
            hits.add(idx)
    return hits


def _move_keyframe_frame(scene, layer_index: int, prop_name: str, old_frame: int, new_frame: int) -> None:
    if old_frame == new_frame:
        return
    # Keep Mask Path JSON keyframes synced when dragging a Mask Path diamond!
    if prop_name.startswith("masks[") and prop_name.endswith("].path_key_value"):
        try:
            m_idx = int(prop_name.split("[", 1)[1].split("]", 1)[0])
            ml = scene.motion_layers
            if 0 <= layer_index < len(ml.layers) and 0 <= m_idx < len(ml.layers[layer_index].masks):
                from . import masks_engine
                masks_engine.move_path_keyframe(ml.layers[layer_index].masks[m_idx], old_frame, new_frame)
        except Exception:
            pass
    fcs = animation.get_property_fcurves(scene, layer_index, prop_name)
    for fc in fcs:
        for kp in fc.keyframe_points:
            if abs(kp.co.x - old_frame) < 0.3:
                dx = new_frame - kp.co.x
                kp.co.x = float(new_frame)
                kp.handle_left = (kp.handle_left[0] + dx, kp.handle_left[1])
                kp.handle_right = (kp.handle_right[0] + dx, kp.handle_right[1])
        try:
            fc.update()
        except Exception:
            pass


def _move_selected_keyframes_by_delta(scene, delta_f: int) -> int:
    """Shift all selected keyframes by delta_f frames without adjacent-keyframe collisions."""
    if delta_f == 0 or not _SELECTED_KEYFRAMES:
        return 0
    # Clamp delta so no selected keyframe goes below frame_start
    min_f = min(f for _li, _dp, f in _SELECTED_KEYFRAMES)
    max_f = max(f for _li, _dp, f in _SELECTED_KEYFRAMES)
    f_start = int(getattr(scene, "frame_start", 1))
    f_end = int(getattr(scene, "frame_end", 250))
    if min_f + delta_f < f_start:
        delta_f = f_start - min_f
    if max_f + delta_f > f_end:
        delta_f = f_end - max_f
    if delta_f == 0:
        return 0

    # Sort descending when shifting right (+), ascending when shifting left (-) to prevent overlap!
    ordered = sorted(_SELECTED_KEYFRAMES, key=lambda item: item[2], reverse=(delta_f > 0))
    updated: set[tuple[int, str, int]] = set()
    for li, dp, old_f in ordered:
        new_f = old_f + delta_f
        _move_keyframe_frame(scene, li, dp, old_f, new_f)
        updated.add((li, dp, new_f))
    _SELECTED_KEYFRAMES.clear()
    _SELECTED_KEYFRAMES.update(updated)
    return delta_f


def delete_selected_keyframes(scene) -> int:
    """Delete all currently selected timeline keyframes (F-Curves + Mask Path JSON)."""
    if scene is None or not _SELECTED_KEYFRAMES:
        return 0
    deleted = 0
    ml = getattr(scene, "motion_layers", None)
    for li, dp, kf in sorted(_SELECTED_KEYFRAMES, key=lambda item: item[2], reverse=True):
        ok = False
        if dp.startswith("masks[") and dp.endswith("].path_key_value") and ml is not None:
            try:
                m_idx = int(dp.split("[", 1)[1].split("]", 1)[0])
                if 0 <= li < len(ml.layers) and 0 <= m_idx < len(ml.layers[li].masks):
                    from . import masks_engine
                    ok = masks_engine.delete_path_keyframe(scene, li, m_idx, kf)
            except Exception:
                ok = False
        else:
            ok = animation.delete_layer_keyframe_at_frame(scene, li, dp, kf)
        if ok:
            deleted += 1
    _SELECTED_KEYFRAMES.clear()
    return deleted


def ease_selected_keyframes(scene, influence: float = 0.38) -> int:
    """Apply Easy Ease (F9) to only the currently selected keyframes."""
    if scene is None or not _SELECTED_KEYFRAMES:
        return 0
    eased = 0
    by_prop: dict[tuple[int, str], set[int]] = {}
    for li, dp, kf in _SELECTED_KEYFRAMES:
        by_prop.setdefault((li, dp), set()).add(int(kf))
    for (li, dp), target_frames in by_prop.items():
        fcs = animation.get_property_fcurves(scene, li, dp)
        for fc in fcs:
            pts = fc.keyframe_points
            for ki, kp in enumerate(pts):
                if int(round(kp.co.x)) not in target_frames:
                    continue
                kp.interpolation = "BEZIER"
                kp.handle_left_type = "FREE"
                kp.handle_right_type = "FREE"
                prev_x = pts[ki - 1].co.x if ki > 0 else kp.co.x - 10.0
                next_x = pts[ki + 1].co.x if ki + 1 < len(pts) else kp.co.x + 10.0
                kp.handle_left = (kp.co.x - (kp.co.x - prev_x) * influence, kp.co.y)
                kp.handle_right = (kp.co.x + (next_x - kp.co.x) * influence, kp.co.y)
                eased += 1
            try:
                fc.update()
            except Exception:
                pass
    return eased


# ---------------------------------------------------------------------------
# Interactive Timeline Mouse / Drag / Wheel Handler (Window-Relative Coords!)
# ---------------------------------------------------------------------------

def _resolve_timeline_target(scene, lw: float, lh: float, rx: float, ry: float, drag_state: dict):
    """Resolve `(layout, local_rx, local_ry, panel_mode)` for whichever frame hosts Timeline or Render Queue."""
    if drag_state.get("mode") and "_frame_rect" in drag_state:
        fr_rect = drag_state["_frame_rect"]
        inc_tab = bool(drag_state.get("_include_tab", False))
        layout = TimelineLayout(lw, lh, scene, frame_rect=fr_rect, include_tab_strip=inc_tab)
        return layout, rx - layout.origin_x, ry - layout.origin_y, drag_state.get("_panel_mode", "TIMELINE")

    rects = ae_studio_ui.StudioRects(lw, lh, scene)
    tab_h = float(ae_studio_ui.TAB_H)
    for fr in rects.frames:
        act = fr["active"]
        if act not in ("TIMELINE", "RENDER_QUEUE"):
            continue
        fx, fy, fw, fh = fr["rect"]
        body_h = max(1.0, fh - tab_h)
        if fx <= rx <= fx + fw and fy <= ry <= fy + body_h:
            body_rect = (fx, fy, fw, body_h)
            layout = TimelineLayout(lw, lh, scene, frame_rect=body_rect, include_tab_strip=False)
            return layout, rx - fx, ry - fy, act

    # Legacy fallback (e.g., direct test click on bottom tab strip / splitter without Studio Chrome)
    ml = scene.motion_layers
    if ml.show_timeline_overlay:
        layout = TimelineLayout(lw, lh, scene, include_tab_strip=True)
        if 0.0 <= rx <= layout.region_w and 0.0 <= ry <= layout.dock_h:
            mode = "RENDER_QUEUE" if getattr(ml, "timeline_view_mode", "TIMELINE") == "RENDER_QUEUE" else "TIMELINE"
            return layout, rx, ry, mode
    return None, rx, ry, ""


def handle_timeline_event(context, event, rx: float, ry: float, region, drag_state: dict, ui_state: ae_studio_ui.StudioUIState) -> bool:
    """Process mouse/wheel events inside whichever dynamic dock frame hosts Timeline or Render Queue."""
    etype = getattr(event, "type", "")
    if etype.startswith("TIMER"):
        return False
    # Never swallow keyboard shortcuts when hovering over the Timeline!
    if not drag_state.get("mode") and etype not in ae_studio_ui._MOUSE_EVENTS:
        return False
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers") or region is None:
        return False
    ml = scene.motion_layers

    s = ae_studio_ui.get_ui_scale()
    lw, lh = region.width / s, region.height / s
    layout, lrx, lry, panel_mode = _resolve_timeline_target(scene, lw, lh, rx, ry, drag_state)
    if layout is None:
        return False

    # Continue active drag cleanly even if mouse leaves frame
    active_mode = drag_state.get("mode")
    if active_mode:
        if event.type in ("LEFTMOUSE", "MIDDLEMOUSE") and event.value == "RELEASE":
            if active_mode == "REORDER":
                src = drag_state.get("layer_index", -1)
                dst = drag_state.get("target_index", -1)
                if src >= 0 and dst >= 0 and src != dst:
                    layer_manager.reorder_layer(scene, src, dst)
            elif active_mode == "BOX_SELECT":
                if not drag_state.get("moved"):
                    # Simple click on empty space: clear selection (unless Shift) & snap CTI if on track!
                    if not drag_state.get("additive"):
                        _SELECTED_KEYFRAMES.clear()
                        _SELECTED_LAYERS.clear()
                    if lrx >= layout.track_x:
                        f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(lrx)))
                        scene.frame_set(f)
                elif ui_state is not None:
                    kf_cnt = len(_SELECTED_KEYFRAMES)
                    ly_cnt = len(_SELECTED_LAYERS)
                    if kf_cnt > 0:
                        ui_state.set_status(f"Selected {kf_cnt} keyframe(s) — drag to move, F9 Easy Ease, Del to delete")
                    elif ly_cnt > 0:
                        ui_state.set_status(f"Selected {ly_cnt} layer(s) — drag bars to move, Del to delete")
                    else:
                        ui_state.set_status("Cleared selection")
            drag_state.clear()
            return True

        if event.type == "MOUSEMOVE":
            if active_mode == "RESIZE_DOCK":
                ml.timeline_height_ratio = max(0.18, min(0.62, ry / max(1.0, float(lh))))
            elif active_mode == "SCRUB":
                f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(lrx)))
                scene.frame_set(f)
            elif active_mode == "TC_SCRUB":
                df = int(round((lrx - drag_state["start_mx"]) * 0.35))
                f = max(scene.frame_start, min(scene.frame_end, drag_state["orig_frame"] + df))
                if f != scene.frame_current:
                    scene.frame_set(f)
            elif active_mode == "PAN":
                dx = lrx - drag_state["start_mx"]
                df = -dx * (layout.vis_span / max(1.0, float(layout.track_w)))
                ml.timeline_scroll_x = drag_state["orig_scroll_x"] + df
            elif active_mode == "COMP_START":
                vis_s = float(drag_state.get("orig_vis_start", layout.vis_start))
                vis_sp = max(1.0, float(drag_state.get("orig_vis_span", layout.vis_span)))
                t_f = (lrx - layout.track_x) / max(1.0, float(layout.track_w))
                f = max(0, min(scene.frame_end - 1, int(round(vis_s + t_f * vis_sp))))
                scene.frame_start = f
                if scene.frame_current < f:
                    scene.frame_set(f)
                if ui_state is not None:
                    ui_state.set_status(f"Comp Frame Range: F{scene.frame_start}–F{scene.frame_end} ({scene.frame_end - scene.frame_start + 1}f)")
            elif active_mode == "COMP_END":
                vis_s = float(drag_state.get("orig_vis_start", layout.vis_start))
                vis_sp = max(1.0, float(drag_state.get("orig_vis_span", layout.vis_span)))
                t_f = (lrx - layout.track_x) / max(1.0, float(layout.track_w))
                f = max(scene.frame_start + 1, int(round(vis_s + t_f * vis_sp)))
                scene.frame_end = f
                if scene.frame_current > f:
                    scene.frame_set(f)
                if scene.use_preview_range and scene.frame_preview_end > f:
                    scene.frame_preview_end = f
                if ui_state is not None:
                    ui_state.set_status(f"Comp Frame Range: F{scene.frame_start}–F{scene.frame_end} ({scene.frame_end - scene.frame_start + 1}f)")
            elif active_mode == "WORK_START":
                scene.use_preview_range = True
                f = max(scene.frame_start, min(scene.frame_preview_end - 1, layout.x_to_frame(lrx)))
                scene.frame_preview_start = f
            elif active_mode == "WORK_END":
                scene.use_preview_range = True
                f = min(scene.frame_end, max(scene.frame_preview_start + 1, layout.x_to_frame(lrx)))
                scene.frame_preview_end = f
                if ui_state is not None:
                    ui_state.set_status(f"Preview Work Area: F{scene.frame_preview_start}–F{scene.frame_preview_end}")
            elif active_mode == "WORK_MOVE":
                scene.use_preview_range = True
                df = layout.x_to_frame(lrx) - int(drag_state.get("start_frame", 0))
                o0 = int(drag_state.get("orig_w0", scene.frame_start))
                o1 = int(drag_state.get("orig_w1", scene.frame_end))
                span_w = max(1, o1 - o0)
                n0 = max(scene.frame_start, min(scene.frame_end - span_w, o0 + df))
                scene.frame_preview_start = n0
                scene.frame_preview_end = n0 + span_w
                if ui_state is not None:
                    ui_state.set_status(f"Preview Work Area: F{scene.frame_preview_start}–F{scene.frame_preview_end}")
            elif active_mode == "BOX_SELECT":
                drag_state["cur_x"] = lrx
                drag_state["cur_y"] = lry
                if not drag_state.get("moved"):
                    if math.hypot(lrx - drag_state["start_x"], lry - drag_state["start_y"]) > 3.0:
                        drag_state["moved"] = True
                if drag_state.get("moved"):
                    kf_hits = _collect_keyframes_in_rect(
                        scene, layout,
                        drag_state["start_x"], drag_state["start_y"],
                        lrx, lry,
                    )
                    ly_hits = _collect_layers_in_rect(
                        scene, layout,
                        drag_state["start_x"], drag_state["start_y"],
                        lrx, lry,
                    )
                    additive = bool(drag_state.get("additive"))
                    base_kf = drag_state.get("orig_sel", set()) if additive else set()
                    base_ly = drag_state.get("orig_layers", set()) if additive else set()
                    _SELECTED_KEYFRAMES.clear()
                    _SELECTED_KEYFRAMES.update(base_kf | kf_hits)
                    if not kf_hits:
                        _SELECTED_LAYERS.clear()
                        _SELECTED_LAYERS.update(base_ly | ly_hits)
                        if _SELECTED_LAYERS:
                            ml.active_layer_index = min(_SELECTED_LAYERS)
                    elif not additive:
                        _SELECTED_LAYERS.clear()
            elif active_mode == "KEYFRAME_DRAG":
                new_f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(lrx)))
                old_f = drag_state["cur_frame"]
                if new_f != old_f:
                    delta_f = new_f - old_f
                    if _SELECTED_KEYFRAMES and (drag_state["layer_index"], drag_state["prop_name"], old_f) in _SELECTED_KEYFRAMES:
                        applied = _move_selected_keyframes_by_delta(scene, delta_f)
                        if applied != 0:
                            drag_state["cur_frame"] = old_f + applied
                            scene.frame_set(old_f + applied)
                    else:
                        _move_keyframe_frame(scene, drag_state["layer_index"], drag_state["prop_name"], old_f, new_f)
                        drag_state["cur_frame"] = new_f
                        scene.frame_set(new_f)
            elif active_mode in ("BAR_MOVE", "BAR_TRIM_IN", "BAR_TRIM_OUT"):
                idx = drag_state["layer_index"]
                df = layout.x_to_frame(lrx) - drag_state["start_frame"]
                multi_orig = drag_state.get("multi_orig") if active_mode == "BAR_MOVE" else None
                if multi_orig:
                    for li, (oi, oo) in multi_orig.items():
                        if 0 <= li < len(ml.layers):
                            ml.layers[li].in_frame = oi + df
                            ml.layers[li].out_frame = oo + df
                    layer_manager.sync_all_visibility(scene)
                    effects_engine.sync_adjustment_compositor_for_frame(scene, scene.frame_current)
                elif 0 <= idx < len(ml.layers):
                    layer = ml.layers[idx]
                    if active_mode == "BAR_MOVE":
                        layer.in_frame = drag_state["orig_in"] + df
                        layer.out_frame = drag_state["orig_out"] + df
                    elif active_mode == "BAR_TRIM_IN":
                        layer.in_frame = min(drag_state["orig_out"] - 1, drag_state["orig_in"] + df)
                    elif active_mode == "BAR_TRIM_OUT":
                        layer.out_frame = max(drag_state["orig_in"] + 1, drag_state["orig_out"] + df)
                    layer_manager.sync_all_visibility(scene)
                    effects_engine.sync_adjustment_compositor_for_frame(scene, scene.frame_current)
            elif active_mode == "REORDER":
                for row in layout.rows:
                    if row["kind"] == "LAYER" and row["y_bot"] <= lry <= row["y_top"]:
                        drag_state["target_index"] = row["layer_index"]
                        break
            return True
        return True

    # From here onward use frame-local coordinates (rx, ry) and save frame metadata when starting any drag
    rx, ry = lrx, lry
    _frame_meta = {
        "_frame_rect": (layout.origin_x, layout.origin_y, float(layout.region_w), float(layout.dock_h)),
        "_include_tab": layout.include_tab_strip,
        "_panel_mode": panel_mode,
    }
    in_rq = (panel_mode == "RENDER_QUEUE")

    # Right-click in Timeline opens the AE New Layer / Layer Actions context menu!
    if not in_rq and event.type == "RIGHTMOUSE" and event.value == "PRESS":
        for row in layout.rows:
            if row["kind"] == "LAYER" and row["y_bot"] <= ry <= row["y_top"]:
                r_idx = row["layer_index"]
                if 0 <= r_idx < len(ml.layers):
                    ml.active_layer_index = r_idx
                    if r_idx not in _SELECTED_LAYERS:
                        _SELECTED_LAYERS.clear()
                        _SELECTED_LAYERS.add(r_idx)
                break
        if ui_state is not None:
            win_rx = min(rx + layout.origin_x, max(8.0, float(lw) - 270.0))
            win_ry = min(float(lh) - 12.0, max(ry + layout.origin_y, 310.0))
            ae_studio_ui.open_top_menu(context, "TIMELINE_CTX", win_rx, win_ry, ui_state)
        return True

    # Scroll & Zoom
    if event.type in ("WHEELUPMOUSE", "WHEELDOWNMOUSE"):
        if in_rq:
            return _handle_render_queue_event(context, event, rx, ry, layout, ui_state)
        direction = 1 if event.type == "WHEELUPMOUSE" else -1
        if event.ctrl or rx >= layout.track_x:
            factor = 1.18 if direction > 0 else (1.0 / 1.18)
            ml.timeline_zoom = max(0.2, min(10.0, ml.timeline_zoom * factor))
        else:
            ml.timeline_scroll_y = max(0.0, min(layout.max_scroll, ml.timeline_scroll_y - direction * 24.0))
        return True

    # Middle-mouse horizontal pan (Timeline only)
    if not in_rq and event.type == "MIDDLEMOUSE" and event.value == "PRESS" and rx >= layout.track_x:
        drag_state.update({**_frame_meta, "mode": "PAN", "start_mx": rx, "orig_scroll_x": ml.timeline_scroll_x})
        return True

    # Open deferred Render Queue 'Blender Settings...' dialog cleanly on LEFTMOUSE RELEASE
    if event.type == "LEFTMOUSE" and event.value == "RELEASE" and _PENDING_RENDER_SETTINGS_COMP is not None:
        return _handle_render_queue_event(context, event, rx, ry, layout, ui_state)

    if event.type == "LEFTMOUSE" and event.value == "PRESS":
        if ui_state is not None and ui_state.num_edit is not None:
            ae_studio_ui.commit_num_edit(scene, ui_state)

        # 1. Top resizable splitter (legacy standalone mode)
        if layout.include_tab_strip and ry >= layout.dock_h - SPLITTER_H - 2:
            drag_state.update({**_frame_meta, "mode": "RESIZE_DOCK"})
            return True

        # 1b. Top Timeline Tab Strip (legacy standalone mode)
        if layout.include_tab_strip and layout.tab_y <= ry < layout.dock_h - SPLITTER_H:
            from . import comp_manager, panel_layout
            for tab in _iter_timeline_tabs(scene, layout):
                if tab["x"] <= rx <= tab["x"] + tab["w"]:
                    if tab["kind"] == "RENDER_QUEUE":
                        ml.timeline_view_mode = "RENDER_QUEUE"
                        panel_layout.sync_legacy_tab_to_layout(scene, "RENDER_QUEUE")
                        if ui_state is not None:
                            ui_state.set_status("Render Queue (Ctrl+M to add current Comp)")
                    else:
                        ml.timeline_view_mode = "TIMELINE"
                        panel_layout.sync_legacy_tab_to_layout(scene, "TIMELINE")
                        sc = tab["scene"]
                        if sc is not None and sc != scene:
                            comp_manager.switch_composition(context, sc)
                            sc.motion_layers.timeline_view_mode = "TIMELINE"
                            if ui_state is not None:
                                ui_state.set_status(f"Switched Comp -> {sc.name}")
                    return True
            return True

        # 1c. Render Queue view handles all clicks below the tab strip when active!
        if in_rq:
            return _handle_render_queue_event(context, event, rx, ry, layout, ui_state)

        # 1d. Bottom EffectCraft Timeline Footer Bar ('Toggle Switches / Modes' + Zoom controls)
        if 0 <= ry < FOOTER_H:
            if rx < layout.left_w:
                ml.show_timeline_modes = not getattr(ml, "show_timeline_modes", True)
                if ui_state is not None:
                    ui_state.set_status("Timeline -> Modes & Switches Toggled")
                return True
            bx_cur = layout.region_w - 8
            for lbl, bw in (("Fit", 28), ("+", 20), ("-", 20)):
                bx_cur -= bw + 4
                if bx_cur <= rx <= bx_cur + bw:
                    if lbl == "Fit":
                        ml.timeline_zoom = 1.0
                        ml.timeline_scroll_x = 0.0
                    elif lbl == "+":
                        ml.timeline_zoom = min(10.0, ml.timeline_zoom * 1.25)
                    else:
                        ml.timeline_zoom = max(0.2, ml.timeline_zoom / 1.25)
                    return True
            return True

        # 2. Timeline Action Bar clicks (Big Blue Timecode + Buttons + Right Track click-to-snap!)
        if layout.bar_y <= ry < layout.tab_y:
            # Big Blue Timecode: Ctrl+Click (or Cmd+Click) toggles Timecode <-> Frames; drag scrubs!
            if 4 <= rx <= 134:
                if getattr(event, "ctrl", False) or getattr(event, "oskey", False):
                    ml.time_display_frames = not getattr(ml, "time_display_frames", False)
                    if ui_state is not None:
                        ui_state.set_status(f"Time Display -> {'Frames' if ml.time_display_frames else 'Timecode (SMPTE)'}")
                else:
                    drag_state.update({
                        **_frame_meta,
                        "mode": "TC_SCRUB",
                        "start_mx": rx,
                        "orig_frame": int(scene.frame_current),
                    })
                    if ui_state is not None:
                        ui_state.set_status("Drag timecode to scrub · Ctrl+Click to switch Timecode / Frames")
                return True

            if 140 <= rx <= 176 and 176 <= layout.left_w - 6:
                cnt = animation.apply_easy_ease(scene, ml.active_layer_index)
                ui_state.set_status(f"Easy Eased {cnt} keyframe(s)")
                return True
            elif 180 <= rx <= 216 and 216 <= layout.left_w - 6:
                layer_manager.split_layer_at_frame(scene, ml.active_layer_index)
                return True
            elif 220 <= rx <= 254 and 254 <= layout.left_w - 6:
                layer_manager.duplicate_layer(scene, ml.active_layer_index)
                return True
            elif 258 <= rx <= 290 and 290 <= layout.left_w - 6:
                sel_l = sorted(_SELECTED_LAYERS, reverse=True)
                if len(sel_l) > 1:
                    cnt = 0
                    for li in sel_l:
                        if 0 <= li < len(ml.layers) and layer_manager.delete_layer(scene, li):
                            cnt += 1
                    clear_timeline_selection()
                    if ui_state is not None:
                        ui_state.set_status(f"Deleted {cnt} layers")
                elif 0 <= ml.active_layer_index < len(ml.layers):
                    layer_manager.delete_layer(scene, ml.active_layer_index)
                    clear_timeline_selection()
                return True

            # Transform reveal pills: All | A | P | S | R | T | U
            for bx, bw, _lbl, key, attr in _TL_PROP_PILLS:
                if bx + bw <= layout.left_w - 6 and bx <= rx <= bx + bw:
                    act_layer = layer_manager.get_active_layer(scene)
                    if act_layer is None:
                        return True
                    if key == "ALL":
                        act_layer.expanded = True
                        act_layer.show_animated_only = False
                        act_layer.show_anchor = True
                        act_layer.show_position = True
                        act_layer.show_scale = True
                        act_layer.show_rotation = True
                        act_layer.show_opacity = True
                        act_layer.show_trim = (act_layer.layer_type == "SHAPE")
                        act_layer.show_write_on = (act_layer.layer_type == "GREASE_PENCIL")
                        ui_state.set_status(f"{act_layer.name}: All Transform properties")
                    elif key == "M":
                        bpy.ops.motion_layers.reveal_property(prop_key="M")
                    elif key == "U":
                        bpy.ops.motion_layers.reveal_property(prop_key="U")
                    elif attr is not None:
                        act_layer.show_animated_only = False
                        if not act_layer.expanded:
                            act_layer.expanded = True
                            for a in ("show_anchor", "show_position", "show_scale", "show_rotation", "show_opacity", "show_masks"):
                                setattr(act_layer, a, False)
                            setattr(act_layer, attr, True)
                        else:
                            new_val = not getattr(act_layer, attr)
                            setattr(act_layer, attr, new_val)
                            if not any(getattr(act_layer, a) for a in ("show_anchor", "show_position", "show_scale", "show_rotation", "show_opacity", "show_masks")):
                                act_layer.expanded = False
                    return True

            # Clicking anywhere in the right side of the Timeline action bar snaps CTI immediately!
            if rx >= layout.track_x:
                f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(rx)))
                scene.frame_set(f)
                drag_state.update({**_frame_meta, "mode": "SCRUB"})
            return True

        # 3. Three Distinct AE Ruler Bands:
        #    Top    (header_y+26 .. bar_y):   Comp Frame Range slider (COMP_START / COMP_END)
        #    Middle (header_y+11 .. +26):     Time Ruler ticks & CTI scrub
        #    Bottom (header_y    .. +11):     Active Preview / Work Area slider (WORK_START / WORK_END / WORK_MOVE)
        if layout.header_y <= ry < layout.bar_y and rx >= layout.track_x:
            hw_comp = 14.0
            rx_start = layout.frame_to_x(layout.f_start)
            rx_end = layout.frame_to_x(layout.f_end)
            cx0 = max(float(layout.track_x), min(float(layout.region_w) - hw_comp, rx_start))
            cx1 = max(cx0 + hw_comp, min(float(layout.region_w), rx_end))
            ex_cap = max(float(layout.track_x), cx1 - hw_comp)

            w_start = scene.frame_preview_start if scene.use_preview_range else scene.frame_start
            w_end = scene.frame_preview_end if scene.use_preview_range else scene.frame_end
            hw_work = 10.0
            wx0 = max(float(layout.track_x), min(float(layout.region_w) - hw_work, layout.frame_to_x(w_start)))
            wx1 = max(wx0 + hw_work, min(float(layout.region_w), layout.frame_to_x(w_end)))

            if ry >= layout.header_y + 26:
                # Top Band: Comp Frame Range slider (left teal cap / right amber cap)
                if cx0 - 3.0 <= rx <= cx0 + hw_comp + 3.0:
                    drag_state.update({
                        **_frame_meta,
                        "mode": "COMP_START",
                        "orig_vis_start": layout.vis_start,
                        "orig_vis_span": layout.vis_span,
                    })
                elif ex_cap - 3.0 <= rx <= ex_cap + hw_comp + 3.0:
                    drag_state.update({
                        **_frame_meta,
                        "mode": "COMP_END",
                        "orig_vis_start": layout.vis_start,
                        "orig_vis_span": layout.vis_span,
                    })
                else:
                    f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(rx)))
                    scene.frame_set(f)
                    drag_state.update({**_frame_meta, "mode": "SCRUB"})
            elif ry <= layout.header_y + 11:
                # Bottom Band: Active Preview / Work Area slider (blue brackets + draggable middle bar)
                if wx0 - 4.0 <= rx <= wx0 + hw_work + 2.0:
                    drag_state.update({**_frame_meta, "mode": "WORK_START"})
                elif wx1 - hw_work - 2.0 <= rx <= wx1 + 4.0:
                    drag_state.update({**_frame_meta, "mode": "WORK_END"})
                elif wx0 + hw_work + 2.0 < rx < wx1 - hw_work - 2.0:
                    drag_state.update({
                        **_frame_meta,
                        "mode": "WORK_MOVE",
                        "start_frame": layout.x_to_frame(rx),
                        "orig_w0": int(w_start),
                        "orig_w1": int(w_end),
                    })
                else:
                    f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(rx)))
                    scene.frame_set(f)
                    drag_state.update({**_frame_meta, "mode": "SCRUB"})
            else:
                # Middle Band: Time Ruler -> snap & scrub CTI
                f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(rx)))
                scene.frame_set(f)
                drag_state.update({**_frame_meta, "mode": "SCRUB"})
            return True

        # 4. Hit-test Layer & Property Rows
        for row in layout.rows:
            if not (row["y_bot"] <= ry <= row["y_top"]):
                continue
            idx = row["layer_index"]
            layer = ml.layers[idx]

            if row["kind"] == "MASKS_HDR":
                ml.active_layer_index = idx
                if rx < layout.left_w:
                    from . import masks_engine
                    bx = layout.left_w - 148
                    for shape_t, bw in (("RECT", 42), ("ELLIPSE", 44), ("CUSTOM", 44)):
                        if bx <= rx <= bx + bw:
                            m = masks_engine.add_mask(scene, layer, shape_type=shape_t)
                            if ui_state is not None:
                                ui_state.set_status(f"Added {shape_t.title()} '{m.name}' to '{layer.name}'")
                            return True
                        bx += bw + 4
                return True

            if row["kind"] == "MASK_ITEM":
                ml.active_layer_index = idx
                m_idx = row.get("mask_index", -1)
                _SELECTED_KEYFRAMES.clear()
                _SELECTED_TIMELINE_ITEM.clear()
                if 0 <= m_idx < len(layer.masks):
                    _SELECTED_TIMELINE_ITEM.update({"kind": "MASK", "layer_index": idx, "mask_index": m_idx})
                if 0 <= m_idx < len(layer.masks) and rx < layout.left_w:
                    from . import masks_engine
                    m = layer.masks[m_idx]
                    layer.active_mask_index = m_idx
                    mode_x = layout.left_w - 134
                    inv_x = layout.left_w - 92
                    cvt_x = layout.left_w - 58
                    del_x = layout.left_w - 22
                    if 98 <= rx <= 112:
                        m.enabled = not m.enabled
                        masks_engine.sync_layer_masks_live(scene, layer)
                    elif mode_x <= rx <= mode_x + 38:
                        cur_mi = masks_engine.MASK_MODE_ORDER.index(m.mode) if m.mode in masks_engine.MASK_MODE_ORDER else 0
                        m.mode = masks_engine.MASK_MODE_ORDER[(cur_mi + 1) % len(masks_engine.MASK_MODE_ORDER)]
                        masks_engine.sync_layer_masks_live(scene, layer)
                        if ui_state is not None:
                            ui_state.set_status(f"{m.name} Mode -> {m.mode.title()}")
                    elif inv_x <= rx <= inv_x + 30:
                        m.inverted = not m.inverted
                        masks_engine.sync_layer_masks_live(scene, layer)
                        if ui_state is not None:
                            ui_state.set_status(f"{m.name} Inverted -> {'ON' if m.inverted else 'OFF'}")
                    elif m.shape_type != "CUSTOM" and cvt_x <= rx <= cvt_x + 32:
                        masks_engine.convert_mask_to_custom(scene, layer, m_idx)
                        if ui_state is not None:
                            ui_state.set_status(f"Converted '{m.name}' to editable Freeform Path")
                    elif del_x <= rx <= del_x + 18:
                        masks_engine.remove_mask(scene, layer, m_idx)
                        _SELECTED_TIMELINE_ITEM.clear()
                        if ui_state is not None:
                            ui_state.set_status(f"Removed mask from '{layer.name}'")
                    else:
                        m.expanded = not m.expanded
                        layer.show_animated_only = False
                return True

            if row["kind"] in ("EFFECTS_HDR", "TEXT_ANIM_HDR"):
                ml.active_layer_index = idx
                _SELECTED_TIMELINE_ITEM.clear()
                return True

            if row["kind"] == "EFFECT_ITEM":
                ml.active_layer_index = idx
                eidx = row.get("effect_index", -1)
                _SELECTED_KEYFRAMES.clear()
                _SELECTED_TIMELINE_ITEM.clear()
                if 0 <= eidx < len(layer.effects):
                    _SELECTED_TIMELINE_ITEM.update({"kind": "EFFECT", "layer_index": idx, "effect_index": eidx})
                if 0 <= eidx < len(layer.effects) and rx < layout.left_w:
                    eff = layer.effects[eidx]
                    if 98 <= rx <= 116:
                        eff.enabled = not eff.enabled
                        effects_engine.rebuild_layer_material(scene, layer)
                        if ui_state is not None:
                            ui_state.set_status(f"{eff.name} -> {'ON' if eff.enabled else 'OFF'}")
                    else:
                        if eff.uid in _TIMELINE_EXPANDED_EFFECTS:
                            _TIMELINE_EXPANDED_EFFECTS.discard(eff.uid)
                        else:
                            _TIMELINE_EXPANDED_EFFECTS.add(eff.uid)
                            layer.show_animated_only = False
                return True

            if row["kind"] == "TRANSFORM_HDR":
                if layout.left_w - 60 <= rx <= layout.left_w - 10:
                    ae_studio_ui.reset_layer_transform(scene, idx)
                    if ui_state is not None:
                        ui_state.set_status(f"{layer.name}: Transform Reset")
                elif 80 <= rx <= 170:
                    layer.expanded = False
                    layer.show_animated_only = False
                return True

            if row["kind"] in ("PROP", "EFFECT_PROP", "MASK_PROP", "TEXT_ANIM_PROP"):
                pname = row["prop_name"]
                dp = row.get("data_path", pname)
                tk = row.get("target_kind", "LAYER")
                e_idx = row.get("effect_index", -1)
                is_mask_path = (tk == "MASK" and row.get("param_kind") == "PATH")
                if 40 <= rx <= 53:
                    animation.jump_to_adjacent_keyframe(scene, -1)
                    return True
                if 54 <= rx <= 66:
                    cur = scene.frame_current
                    if is_mask_path:
                        from . import masks_engine
                        if animation.has_keyframe_at_frame(scene, idx, dp, cur):
                            masks_engine.delete_path_keyframe(scene, idx, e_idx, cur)
                        else:
                            masks_engine.set_path_keyframe(scene, idx, e_idx, cur)
                    elif animation.has_keyframe_at_frame(scene, idx, dp, cur):
                        animation.delete_layer_keyframe_at_frame(scene, idx, dp, cur)
                    else:
                        animation.insert_layer_keyframe(scene, idx, dp, cur)
                    return True
                if 67 <= rx <= 80:
                    animation.jump_to_adjacent_keyframe(scene, 1)
                    return True
                if 84 <= rx <= 104:
                    if is_mask_path:
                        from . import masks_engine
                        on = masks_engine.toggle_path_stopwatch(scene, idx, e_idx)
                        if ui_state is not None:
                            ui_state.set_status(f"Mask Path animation {'ON (drag vertices at another frame!)' if on else 'OFF'}")
                    else:
                        animation.toggle_property_stopwatch(scene, idx, dp)
                    return True

                # Hit-test Scale Link toggle & individual value boxes (or color swatch / Mask Path key button!)
                link_rect, boxes = get_prop_value_layout(layout, layer, row)
                if link_rect is not None:
                    lx, ly, lw_b, lh_b = link_rect
                    if lx <= rx <= lx + lw_b and ly <= ry <= ly + lh_b:
                        layer.scale_linked = not layer.scale_linked
                        st = "Linked (Uniform)" if layer.scale_linked else "Unlinked (Independent X/Y/Z)"
                        if ui_state is not None:
                            ui_state.set_status(f"{layer.name}: Scale {st}")
                        return True
                if row.get("param_kind") == "COLOR":
                    if boxes:
                        bx, by, bw, bh = boxes[0]["rect"]
                        if bx + bw - 50 <= rx <= bx + bw and by <= ry <= by + bh:
                            bpy.ops.motion_layers.edit_color_popup(
                                "INVOKE_DEFAULT",
                                layer_index=idx,
                                effect_index=e_idx,
                                prop_name=pname,
                            )
                            return True
                elif is_mask_path:
                    if boxes:
                        bx, by, bw, bh = boxes[0]["rect"]
                        if bx <= rx <= bx + bw and by <= ry <= by + bh:
                            from . import masks_engine
                            masks_engine.set_path_keyframe(scene, idx, e_idx, scene.frame_current)
                            if ui_state is not None:
                                ui_state.set_status(f"Keyframed Mask Path at frame {scene.frame_current}")
                            return True
                else:
                    for box in boxes:
                        bx, by, bw, bh = box["rect"]
                        if bx <= rx <= bx + bw and by <= ry <= by + bh:
                            ae_studio_ui.begin_scrub_drag(
                                scene,
                                ui_state,
                                rx + layout.origin_x,
                                {
                                    "target_kind": tk,
                                    "layer_index": idx,
                                    "effect_index": e_idx,
                                    "prop_name": pname,
                                    "vec_index": box["vec_index"],
                                    "vec_axes": box["vec_axes"],
                                    "step": box["step"],
                                    "min_val": box["min_val"],
                                    "max_val": box["max_val"],
                                },
                            )
                            return True

                if rx >= layout.track_x:
                    # Check if user clicked on a keyframe diamond to select/drag it!
                    for kf in animation.get_layer_keyframe_frames(scene, idx, dp):
                        if abs(rx - layout.frame_to_x(kf)) <= 8:
                            key_id = (idx, dp, int(kf))
                            _SELECTED_TIMELINE_ITEM.clear()
                            if getattr(event, "shift", False):
                                if key_id in _SELECTED_KEYFRAMES:
                                    _SELECTED_KEYFRAMES.discard(key_id)
                                    if ui_state is not None:
                                        ui_state.set_status(f"{len(_SELECTED_KEYFRAMES)} keyframe(s) selected")
                                    return True
                                _SELECTED_KEYFRAMES.add(key_id)
                            elif key_id not in _SELECTED_KEYFRAMES:
                                _SELECTED_KEYFRAMES.clear()
                                _SELECTED_KEYFRAMES.add(key_id)
                            drag_state.update({
                                **_frame_meta,
                                "mode": "KEYFRAME_DRAG",
                                "layer_index": idx,
                                "prop_name": dp,
                                "cur_frame": int(kf),
                            })
                            scene.frame_set(int(kf))
                            return True
                    # Empty property track space: drag to Box Select keyframes & layers (or click to clear & snap CTI!)
                    drag_state.update({
                        **_frame_meta,
                        "mode": "BOX_SELECT",
                        "start_x": rx,
                        "start_y": ry,
                        "cur_x": rx,
                        "cur_y": ry,
                        "moved": False,
                        "additive": bool(getattr(event, "shift", False)),
                        "orig_sel": set(_SELECTED_KEYFRAMES),
                        "orig_layers": set(_SELECTED_LAYERS),
                    })
                return True

            # LAYER ROW clicks
            is_mod_toggle = bool(getattr(event, "shift", False) or getattr(event, "ctrl", False))
            bx0_hit = layout.frame_to_x(layer.in_frame)
            bx1_hit = layout.frame_to_x(layer.out_frame)
            keep_multi_bar = (
                not is_mod_toggle
                and rx >= layout.track_x
                and bx0_hit <= rx <= bx1_hit
                and idx in _SELECTED_LAYERS
                and len(_SELECTED_LAYERS) > 1
            )
            prev_active = ml.active_layer_index
            ml.active_layer_index = idx
            _SELECTED_TIMELINE_ITEM.clear()
            _SELECTED_KEYFRAMES.clear()
            if is_mod_toggle:
                if not _SELECTED_LAYERS and 0 <= prev_active < len(ml.layers):
                    _SELECTED_LAYERS.add(prev_active)
                if idx in _SELECTED_LAYERS and len(_SELECTED_LAYERS) > 1:
                    _SELECTED_LAYERS.discard(idx)
                else:
                    _SELECTED_LAYERS.add(idx)
            elif not keep_multi_bar:
                _SELECTED_LAYERS.clear()
                _SELECTED_LAYERS.add(idx)
            if layer.object_ref is not None:
                try:
                    for o in scene.objects:
                        o.select_set(False)
                    layer.object_ref.select_set(True)
                    context.view_layer.objects.active = layer.object_ref
                except Exception:
                    pass

            if rx < layout.left_w:
                if 8 <= rx <= 25:
                    layer.visible = not layer.visible
                    layer_manager.sync_all_visibility(scene)
                elif 30 <= rx <= 44:
                    layer.solo = not layer.solo
                    layer_manager.sync_all_visibility(scene)
                elif 48 <= rx <= 62:
                    layer.locked = not layer.locked
                    layer_manager.sync_all_visibility(scene)
                elif 66 <= rx <= 80:
                    cur_i = LABEL_ORDER.index(layer.label_color) if layer.label_color in LABEL_ORDER else 0
                    layer.label_color = LABEL_ORDER[(cur_i + 1) % len(LABEL_ORDER)]
                elif 81 <= rx <= 96:
                    layer.show_animated_only = False
                    if layer.expanded:
                        layer.expanded = False
                    else:
                        layer.expanded = True
                        layer.show_anchor = True
                        layer.show_position = True
                        layer.show_scale = True
                        layer.show_rotation = True
                        layer.show_opacity = True
                        layer.show_trim = (layer.layer_type == "SHAPE")
                        layer.show_write_on = (layer.layer_type == "GREASE_PENCIL")
                elif layout.left_w - 230 <= rx <= layout.left_w - 204:
                    layer.effects_enabled = not layer.effects_enabled
                    effects_engine.rebuild_layer_material(scene, layer)
                elif layout.left_w - 203 <= rx <= layout.left_w - 175:
                    layer.is_3d = not layer.is_3d
                    layer_manager.apply_layer_3d_mode(scene, layer)
                    ui_state.set_status(f"{layer.name}: {'3D Scene Layer' if layer.is_3d else '2D Comp Layer'}")
                elif layout.left_w - 174 <= rx <= layout.left_w - 118:
                    ae_studio_ui.open_blend_menu(scene, idx, rx + layout.origin_x, ry + layout.origin_y + 160, ui_state)
                elif layout.left_w - 117 <= rx <= layout.left_w - 60:
                    ae_studio_ui.open_matte_menu(scene, idx, rx + layout.origin_x, ry + layout.origin_y + 115, ui_state)
                elif layout.left_w - 59 <= rx < layout.left_w:
                    ae_studio_ui.open_parent_menu(scene, idx, rx + layout.origin_x - 120, ry + layout.origin_y + 180, ui_state)
                else:
                    now = time.monotonic()
                    is_dbl = (_LAST_ROW_CLICK["layer_index"] == idx and (now - _LAST_ROW_CLICK["time"]) < 0.45)
                    _LAST_ROW_CLICK["time"] = now
                    _LAST_ROW_CLICK["layer_index"] = idx
                    if is_dbl and layer.layer_type == "TEXT":
                        _LAST_ROW_CLICK["time"] = 0.0
                        ae_studio_ui.start_text_edit(scene, ui_state, idx)
                    elif is_dbl and layer.layer_type == "PRECOMP" and layer.precomp_scene is not None:
                        _LAST_ROW_CLICK["time"] = 0.0
                        from . import comp_manager
                        comp_manager.switch_composition(context, layer.precomp_scene)
                        if ui_state is not None:
                            ui_state.set_status(f"Opened Pre-Comp '{layer.precomp_scene.name}'")
                    elif not is_mod_toggle:
                        drag_state.update({**_frame_meta, "mode": "REORDER", "layer_index": idx, "target_index": idx})
                return True

            # Right Track Duration Bar drag/trim (clicking CTI line or Alt+Click scrubs playhead directly!)
            cti_x = layout.frame_to_x(scene.frame_current)
            if getattr(event, "alt", False) or abs(rx - cti_x) <= 6:
                f = max(scene.frame_start, min(scene.frame_end, layout.x_to_frame(rx)))
                scene.frame_set(f)
                drag_state.update({**_frame_meta, "mode": "SCRUB"})
                return True

            bx0 = bx0_hit
            bx1 = bx1_hit
            if abs(rx - bx0) <= 8:
                drag_state.update({
                    **_frame_meta,
                    "mode": "BAR_TRIM_IN",
                    "layer_index": idx,
                    "start_frame": layout.x_to_frame(rx),
                    "orig_in": layer.in_frame,
                    "orig_out": layer.out_frame,
                })
            elif abs(rx - bx1) <= 8:
                drag_state.update({
                    **_frame_meta,
                    "mode": "BAR_TRIM_OUT",
                    "layer_index": idx,
                    "start_frame": layout.x_to_frame(rx),
                    "orig_in": layer.in_frame,
                    "orig_out": layer.out_frame,
                })
            elif bx0 <= rx <= bx1:
                multi_orig = {}
                if len(_SELECTED_LAYERS) > 1 and idx in _SELECTED_LAYERS:
                    for li in _SELECTED_LAYERS:
                        if 0 <= li < len(ml.layers):
                            multi_orig[li] = (ml.layers[li].in_frame, ml.layers[li].out_frame)
                drag_state.update({
                    **_frame_meta,
                    "mode": "BAR_MOVE",
                    "layer_index": idx,
                    "start_frame": layout.x_to_frame(rx),
                    "orig_in": layer.in_frame,
                    "orig_out": layer.out_frame,
                    "multi_orig": multi_orig,
                })
            else:
                drag_state.update({
                    **_frame_meta,
                    "mode": "BOX_SELECT",
                    "start_x": rx,
                    "start_y": ry,
                    "cur_x": rx,
                    "cur_y": ry,
                    "moved": False,
                    "additive": bool(getattr(event, "shift", False)),
                    "orig_sel": set(_SELECTED_KEYFRAMES),
                    "orig_layers": set(_SELECTED_LAYERS),
                })
            return True

        # 5. Empty area below all rows (left layer list OR right track): drag to Box Select layers & keyframes!
        drag_state.update({
            **_frame_meta,
            "mode": "BOX_SELECT",
            "start_x": rx,
            "start_y": ry,
            "cur_x": rx,
            "cur_y": ry,
            "moved": False,
            "additive": bool(getattr(event, "shift", False)),
            "orig_sel": set(_SELECTED_KEYFRAMES),
            "orig_layers": set(_SELECTED_LAYERS),
        })
        return True

    return True
