# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Dynamic Dockable Panel Layout Engine.

Supports:
  - Combining any panels into tabbed panel groups (drag to tab bar or frame center)
  - Separating tabs into independent split frames (drag to any edge or via panel menu)
  - Moving panels freely across Left, Right, and Bottom dock regions
  - Resizing any internal Horizontal or Vertical split divider
  - Reordering tabs within a frame, closing/reopening panels, and workspace presets
  - Persistent JSON serialization on `scene.motion_layers.panel_layout_json`
"""

import copy
import json
import uuid


# ---------------------------------------------------------------------------
# Panel Registry
# ---------------------------------------------------------------------------

PANEL_SPECS = {
    "PROJECT": {"label": "Project", "default_region": "left"},
    "EFFECT_CONTROLS": {"label": "Effect Controls", "default_region": "left"},
    "PREVIEW": {"label": "Preview", "default_region": "right"},
    "PROPERTIES": {"label": "Properties", "default_region": "right"},
    "ALIGN": {"label": "Align", "default_region": "right"},
    "CHAR": {"label": "Character", "default_region": "right"},
    "INFO": {"label": "Info", "default_region": "right"},
    "EFFECTS_PRESETS": {"label": "Effects & Presets", "default_region": "right"},
    "TIMELINE": {"label": "Timeline", "default_region": "bottom"},
    "RENDER_QUEUE": {"label": "Render Queue", "default_region": "bottom"},
}

PANEL_ORDER = (
    "PROJECT",
    "EFFECT_CONTROLS",
    "PREVIEW",
    "PROPERTIES",
    "ALIGN",
    "CHAR",
    "INFO",
    "EFFECTS_PRESETS",
    "TIMELINE",
    "RENDER_QUEUE",
)

DOCK_REGIONS = ("left", "right", "bottom")

_LAYOUT_CACHE: dict[str, tuple[str, dict]] = {}


def _new_id(prefix: str = "n") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:6]}"


def _frame(tabs: list[str], active: str | None = None, fid: str | None = None) -> dict:
    clean_tabs = [t for t in tabs if t in PANEL_SPECS]
    act = active if (active in clean_tabs) else (clean_tabs[0] if clean_tabs else "")
    return {
        "type": "frame",
        "id": fid or _new_id("f"),
        "tabs": clean_tabs,
        "active": act,
    }


def _split(axis: str, ratio: float, a: dict, b: dict, sid: str | None = None) -> dict:
    return {
        "type": "split",
        "id": sid or _new_id("s"),
        "axis": "H" if axis == "H" else "V",
        "ratio": max(0.08, min(0.92, float(ratio))),
        "a": a,
        "b": b,
    }


# ---------------------------------------------------------------------------
# Workspace Layout Presets
# ---------------------------------------------------------------------------

def make_workspace_layout(ws_id: str = "DEFAULT") -> dict:
    """Build a fresh After Effects / EffectCraft dock tree for the requested workspace."""
    if ws_id == "EFFECTS":
        return {
            "version": 1,
            "left": _frame(["EFFECT_CONTROLS", "PROJECT"], active="EFFECT_CONTROLS", fid="f_left_fx"),
            "right": _split(
                "V", 0.62,
                _frame(["EFFECTS_PRESETS"], active="EFFECTS_PRESETS", fid="f_fx"),
                _frame(["PROPERTIES", "INFO", "PREVIEW"], active="PROPERTIES", fid="f_mid"),
                sid="s_r_fx",
            ),
            "bottom": _frame(["TIMELINE", "RENDER_QUEUE"], active="TIMELINE", fid="f_bot"),
        }

    if ws_id == "ANIMATION":
        return {
            "version": 1,
            "left": _frame(["PROJECT", "EFFECT_CONTROLS"], active="EFFECT_CONTROLS", fid="f_left_anim"),
            "right": _split(
                "V", 0.14,
                _frame(["PREVIEW"], active="PREVIEW", fid="f_prev"),
                _frame(["PROPERTIES", "ALIGN", "INFO", "EFFECTS_PRESETS"], active="PROPERTIES", fid="f_mid"),
                sid="s_r_anim",
            ),
            "bottom": _frame(["TIMELINE", "RENDER_QUEUE"], active="TIMELINE", fid="f_bot"),
        }

    if ws_id == "TEXT":
        return {
            "version": 1,
            "left": _frame(["PROJECT", "EFFECT_CONTROLS"], active="PROJECT", fid="f_left_txt"),
            "right": _split(
                "V", 0.56,
                _frame(["CHAR", "ALIGN"], active="CHAR", fid="f_char"),
                _frame(["PROPERTIES", "EFFECTS_PRESETS", "PREVIEW", "INFO"], active="PROPERTIES", fid="f_mid"),
                sid="s_r_txt",
            ),
            "bottom": _frame(["TIMELINE", "RENDER_QUEUE"], active="TIMELINE", fid="f_bot"),
        }

    # DEFAULT: Authentic EffectCraft 4-column layout
    return {
        "version": 1,
        "left": _split(
            "H", 0.43,
            _frame(["PROJECT"], active="PROJECT", fid="f_proj"),
            _frame(["EFFECT_CONTROLS"], active="EFFECT_CONTROLS", fid="f_ec"),
            sid="s_left",
        ),
        "right": _split(
            "V", 0.125,
            _frame(["PREVIEW"], active="PREVIEW", fid="f_prev"),
            _split(
                "V", 0.46,
                _frame(["PROPERTIES", "ALIGN", "CHAR", "INFO"], active="PROPERTIES", fid="f_mid"),
                _frame(["EFFECTS_PRESETS"], active="EFFECTS_PRESETS", fid="f_fx"),
                sid="s_r2",
            ),
            sid="s_r1",
        ),
        "bottom": _frame(["TIMELINE", "RENDER_QUEUE"], active="TIMELINE", fid="f_bot"),
    }


# ---------------------------------------------------------------------------
# Tree Normalization & Validation
# ---------------------------------------------------------------------------

def _prune_node(node, seen_panels: set[str]):
    """Clean invalid/duplicate panels, collapse empty frames, and enforce valid ratios."""
    if not isinstance(node, dict):
        return None
    ntype = node.get("type")
    if ntype == "frame":
        tabs = []
        for t in node.get("tabs", ()):
            if t in PANEL_SPECS and t not in seen_panels:
                tabs.append(t)
                seen_panels.add(t)
        if not tabs:
            return None
        act = node.get("active", "")
        if act not in tabs:
            act = tabs[0]
        return {
            "type": "frame",
            "id": str(node.get("id") or _new_id("f")),
            "tabs": tabs,
            "active": act,
        }

    if ntype == "split":
        a = _prune_node(node.get("a"), seen_panels)
        b = _prune_node(node.get("b"), seen_panels)
        if a is None and b is None:
            return None
        if a is None:
            return b
        if b is None:
            return a
        axis = "H" if node.get("axis") == "H" else "V"
        ratio = max(0.08, min(0.92, float(node.get("ratio", 0.5))))
        return {
            "type": "split",
            "id": str(node.get("id") or _new_id("s")),
            "axis": axis,
            "ratio": ratio,
            "a": a,
            "b": b,
        }
    return None


def normalize_layout(layout: dict | None) -> dict:
    if not isinstance(layout, dict):
        return make_workspace_layout("DEFAULT")
    seen: set[str] = set()
    out = {"version": 1}
    any_region = False
    for reg in DOCK_REGIONS:
        pruned = _prune_node(layout.get(reg), seen)
        out[reg] = pruned
        if pruned is not None:
            any_region = True
    if not any_region:
        return make_workspace_layout("DEFAULT")
    return out


# ---------------------------------------------------------------------------
# Persistence on Scene (ml.panel_layout_json) + Legacy Property Sync
# ---------------------------------------------------------------------------

def load_layout(scene) -> dict:
    """Return the parsed dock layout tree for `scene`, auto-initializing if empty."""
    ml = getattr(scene, "motion_layers", None)
    if ml is None:
        return make_workspace_layout("DEFAULT")
    raw = str(getattr(ml, "panel_layout_json", "") or "")
    cache_key = getattr(scene, "name", "default")
    if raw:
        cached = _LAYOUT_CACHE.get(cache_key)
        if cached is not None and cached[0] == raw:
            return cached[1]
        try:
            parsed = normalize_layout(json.loads(raw))
        except Exception:
            parsed = make_workspace_layout(getattr(ml, "active_workspace", "DEFAULT"))
        _LAYOUT_CACHE[cache_key] = (raw, parsed)
        return parsed

    parsed = make_workspace_layout(getattr(ml, "active_workspace", "DEFAULT"))
    # Honor legacy active tab fields before user customizes the dock layout
    rmt = getattr(ml, "right_mid_tab", "PROPERTIES")
    _, mid_fr = find_panel(parsed, rmt)
    if mid_fr is not None and rmt in mid_fr["tabs"]:
        mid_fr["active"] = rmt
    tvm = getattr(ml, "timeline_view_mode", "TIMELINE")
    _, bot_fr = find_panel(parsed, tvm)
    if bot_fr is not None and tvm in bot_fr["tabs"]:
        bot_fr["active"] = tvm
    return parsed


def save_layout(scene, layout: dict, sync_flags: bool = True) -> dict:
    """Normalize and persist the dock layout tree onto `scene.motion_layers`."""
    clean = normalize_layout(layout)
    ml = getattr(scene, "motion_layers", None)
    if ml is None:
        return clean
    raw = json.dumps(clean, separators=(",", ":"))
    if hasattr(ml, "panel_layout_json"):
        ml.panel_layout_json = raw
    _LAYOUT_CACHE[getattr(scene, "name", "default")] = (raw, clean)

    if sync_flags:
        # Keep legacy dock visibility and active-tab flags cleanly synchronized
        if clean.get("left") is None and ml.show_left_dock:
            ml.show_left_dock = False
        elif clean.get("left") is not None and not ml.show_left_dock:
            ml.show_left_dock = True

        if clean.get("right") is None and ml.show_right_dock:
            ml.show_right_dock = False
        elif clean.get("right") is not None and not ml.show_right_dock:
            ml.show_right_dock = True

        if clean.get("bottom") is None and ml.show_timeline_overlay:
            ml.show_timeline_overlay = False
        elif clean.get("bottom") is not None and not ml.show_timeline_overlay:
            ml.show_timeline_overlay = True

        # Sync right_mid_tab if any of PROPERTIES/ALIGN/CHAR/INFO is active
        for _reg, fr in iter_frames(clean):
            act = fr.get("active", "")
            if act in ("PROPERTIES", "ALIGN", "CHAR", "INFO") and hasattr(ml, "right_mid_tab"):
                if ml.right_mid_tab != act:
                    ml.right_mid_tab = act
                break

        # Sync timeline_view_mode when TIMELINE & RENDER_QUEUE share a frame
        reg_t, fr_t = find_panel(clean, "TIMELINE")
        reg_r, fr_r = find_panel(clean, "RENDER_QUEUE")
        if fr_t is not None and fr_t is fr_r:
            ml.timeline_view_mode = "RENDER_QUEUE" if fr_t.get("active") == "RENDER_QUEUE" else "TIMELINE"
        elif fr_r is not None and fr_t is None:
            ml.timeline_view_mode = "RENDER_QUEUE"
        elif fr_t is not None and fr_r is None:
            ml.timeline_view_mode = "TIMELINE"

    return clean


def sync_legacy_tab_to_layout(scene, panel_id: str) -> None:
    """When legacy code sets `left_dock_tab`, `right_mid_tab`, or `timeline_view_mode`, activate that tab."""
    layout = copy.deepcopy(load_layout(scene))
    reg, fr = find_panel(layout, panel_id)
    if fr is not None and fr.get("active") != panel_id:
        fr["active"] = panel_id
        save_layout(scene, layout, sync_flags=False)


# ---------------------------------------------------------------------------
# Tree Queries & Mutations (Combine, Separate, Move, Split, Close, Open)
# ---------------------------------------------------------------------------

def iter_frames(layout: dict):
    """Yield `(region_name, frame_dict)` for every frame in the layout."""
    def _walk(reg, node):
        if node is None:
            return
        if node.get("type") == "frame":
            yield reg, node
        elif node.get("type") == "split":
            yield from _walk(reg, node.get("a"))
            yield from _walk(reg, node.get("b"))

    for reg in DOCK_REGIONS:
        yield from _walk(reg, layout.get(reg))


def find_panel(layout: dict, panel_id: str) -> tuple[str | None, dict | None]:
    for reg, fr in iter_frames(layout):
        if panel_id in fr.get("tabs", ()):
            return reg, fr
    return None, None


def find_frame(layout: dict, frame_id: str) -> tuple[str | None, dict | None]:
    for reg, fr in iter_frames(layout):
        if fr.get("id") == frame_id:
            return reg, fr
    return None, None


def is_panel_open(layout: dict, panel_id: str) -> bool:
    _, fr = find_panel(layout, panel_id)
    return fr is not None


def _remove_panel_from_node(node, panel_id: str):
    if node is None:
        return None
    if node.get("type") == "frame":
        tabs = [t for t in node.get("tabs", ()) if t != panel_id]
        if not tabs:
            return None
        act = node.get("active", "")
        if act not in tabs:
            act = tabs[0]
        node["tabs"] = tabs
        node["active"] = act
        return node
    if node.get("type") == "split":
        a = _remove_panel_from_node(node.get("a"), panel_id)
        b = _remove_panel_from_node(node.get("b"), panel_id)
        if a is None and b is None:
            return None
        if a is None:
            return b
        if b is None:
            return a
        node["a"] = a
        node["b"] = b
        return node
    return None


def _remove_panel(layout: dict, panel_id: str) -> None:
    for reg in DOCK_REGIONS:
        layout[reg] = _remove_panel_from_node(layout.get(reg), panel_id)


def _replace_frame_in_node(node, target_frame_id: str, replacement: dict):
    if node is None:
        return None
    if node.get("type") == "frame":
        return replacement if node.get("id") == target_frame_id else node
    if node.get("type") == "split":
        node["a"] = _replace_frame_in_node(node.get("a"), target_frame_id, replacement)
        node["b"] = _replace_frame_in_node(node.get("b"), target_frame_id, replacement)
        return node
    return node


def set_active_tab(layout: dict, frame_id: str, panel_id: str) -> dict:
    out = copy.deepcopy(layout)
    _, fr = find_frame(out, frame_id)
    if fr is not None and panel_id in fr["tabs"]:
        fr["active"] = panel_id
    return out


def close_panel(layout: dict, panel_id: str) -> dict:
    out = copy.deepcopy(layout)
    _remove_panel(out, panel_id)
    return normalize_layout(out)


def open_or_focus_panel(layout: dict, panel_id: str, preferred_region: str | None = None) -> dict:
    """Bring `panel_id` to front if open, or reopen it in its default/preferred region."""
    if panel_id not in PANEL_SPECS:
        return layout
    out = copy.deepcopy(layout)
    reg, fr = find_panel(out, panel_id)
    if fr is not None:
        fr["active"] = panel_id
        return out
    target_reg = preferred_region if preferred_region in DOCK_REGIONS else PANEL_SPECS[panel_id]["default_region"]
    cur = out.get(target_reg)
    if cur is None:
        out[target_reg] = _frame([panel_id], active=panel_id)
    else:
        # Combine into the first frame of that region cleanly
        first_fr = None
        for r, f in iter_frames(out):
            if r == target_reg:
                first_fr = f
                break
        if first_fr is not None:
            first_fr["tabs"].append(panel_id)
            first_fr["active"] = panel_id
        else:
            out[target_reg] = _frame([panel_id], active=panel_id)
    return normalize_layout(out)


def dock_panel(
    layout: dict,
    panel_id: str,
    target_frame_id: str,
    zone: str,
    insert_index: int | None = None,
) -> dict:
    """Combine (`CENTER`) or Split (`TOP`/`BOTTOM`/`LEFT`/`RIGHT`) `panel_id` relative to `target_frame_id`."""
    if panel_id not in PANEL_SPECS:
        return layout
    out = copy.deepcopy(layout)
    src_reg, src_fr = find_panel(out, panel_id)
    dst_reg, dst_fr = find_frame(out, target_frame_id)
    if dst_fr is None:
        return out

    # Guard: dragging a solo tab onto its own frame's edge is a no-op
    if src_fr is not None and src_fr["id"] == dst_fr["id"] and len(src_fr["tabs"]) == 1:
        if zone != "CENTER":
            return out
        return out

    # Reorder within the exact same frame when dropping onto CENTER / tab bar
    if src_fr is not None and src_fr["id"] == dst_fr["id"] and zone == "CENTER":
        tabs = [t for t in dst_fr["tabs"] if t != panel_id]
        if insert_index is None:
            tabs.append(panel_id)
        else:
            idx = max(0, min(len(tabs), int(insert_index)))
            tabs.insert(idx, panel_id)
        dst_fr["tabs"] = tabs
        dst_fr["active"] = panel_id
        return normalize_layout(out)

    # Remove panel from its current frame first
    _remove_panel(out, panel_id)

    # Re-lookup target frame (in case tree pruned around it)
    dst_reg, dst_fr = find_frame(out, target_frame_id)
    if dst_fr is None or dst_reg is None:
        return normalize_layout(out)

    if zone == "CENTER":
        tabs = dst_fr["tabs"]
        if insert_index is None:
            tabs.append(panel_id)
        else:
            idx = max(0, min(len(tabs), int(insert_index)))
            tabs.insert(idx, panel_id)
        dst_fr["active"] = panel_id
        return normalize_layout(out)

    new_fr = _frame([panel_id], active=panel_id)
    if zone == "TOP":
        rep = _split("V", 0.5, new_fr, dst_fr)
    elif zone == "BOTTOM":
        rep = _split("V", 0.5, dst_fr, new_fr)
    elif zone == "LEFT":
        rep = _split("H", 0.5, new_fr, dst_fr)
    else:  # RIGHT
        rep = _split("H", 0.5, dst_fr, new_fr)

    out[dst_reg] = _replace_frame_in_node(out[dst_reg], target_frame_id, rep)
    return normalize_layout(out)


def move_panel_to_region(
    layout: dict,
    panel_id: str,
    region_name: str,
    side: str = "BOTTOM",
    combine: bool = False,
) -> dict:
    """Move `panel_id` to `left`, `right`, or `bottom` dock region (opening it if empty)."""
    if panel_id not in PANEL_SPECS or region_name not in DOCK_REGIONS:
        return layout
    out = copy.deepcopy(layout)
    _remove_panel(out, panel_id)
    cur = out.get(region_name)
    new_fr = _frame([panel_id], active=panel_id)
    if cur is None:
        out[region_name] = new_fr
    elif combine:
        first_fr = None
        for r, f in iter_frames(out):
            if r == region_name:
                first_fr = f
                break
        if first_fr is not None:
            first_fr["tabs"].append(panel_id)
            first_fr["active"] = panel_id
        else:
            out[region_name] = new_fr
    else:
        if side == "TOP":
            out[region_name] = _split("V", 0.42, new_fr, cur)
        elif side == "BOTTOM":
            out[region_name] = _split("V", 0.58, cur, new_fr)
        elif side == "LEFT":
            out[region_name] = _split("H", 0.42, new_fr, cur)
        else:  # RIGHT
            out[region_name] = _split("H", 0.58, cur, new_fr)
    return normalize_layout(out)


def separate_panel(layout: dict, panel_id: str, direction: str = "BOTTOM") -> dict:
    """Separate a tabbed panel out of its current group into its own adjacent split frame."""
    reg, fr = find_panel(layout, panel_id)
    if fr is None or len(fr["tabs"]) <= 1:
        return layout
    return dock_panel(layout, panel_id, fr["id"], zone=direction)


def update_split_ratio(layout: dict, split_id: str, new_ratio: float) -> dict:
    out = copy.deepcopy(layout)
    clamped = max(0.08, min(0.92, float(new_ratio)))

    def _walk(node):
        if node is None or node.get("type") != "split":
            return False
        if node.get("id") == split_id:
            node["ratio"] = clamped
            return True
        return _walk(node.get("a")) or _walk(node.get("b"))

    for reg in DOCK_REGIONS:
        if _walk(out.get(reg)):
            break
    return out


# ---------------------------------------------------------------------------
# Geometry Solver (Computes Exact Frame Rects & Internal Splitters)
# ---------------------------------------------------------------------------

def compute_region_geometry(
    node: dict | None,
    rect: tuple[float, float, float, float],
    region_name: str,
    frames_out: list[dict],
    splitters_out: list[dict],
) -> None:
    """Recursively lay out a dock region's split tree into concrete frame rects and draggable splitters."""
    if node is None:
        return
    x, y, w, h = rect
    if w <= 2.0 or h <= 2.0:
        return

    ntype = node.get("type")
    if ntype == "frame":
        frames_out.append({
            "region": region_name,
            "id": node["id"],
            "tabs": list(node["tabs"]),
            "active": node["active"],
            "rect": (x, y, w, h),
        })
        return

    if ntype == "split":
        axis = node.get("axis", "V")
        ratio = max(0.08, min(0.92, float(node.get("ratio", 0.5))))
        if axis == "H":
            min_a = min(130.0, w * 0.35)
            min_b = min(130.0, w * 0.35)
            wa = max(min_a, min(w - min_b, w * ratio))
            wb = max(1.0, w - wa)
            rect_a = (x, y, wa, h)
            rect_b = (x + wa, y, wb, h)
            splitters_out.append({
                "region": region_name,
                "id": node["id"],
                "axis": "H",
                "rect": (x + wa - 3.0, y, 6.0, h),
                "parent_rect": rect,
            })
        else:
            # Vertical split: `a` is TOP, `b` is BOTTOM (Blender Y-up coords)
            a_is_preview = (
                node.get("a", {}).get("type") == "frame"
                and node["a"].get("tabs") == ["PREVIEW"]
            )
            min_a = 84.0 if a_is_preview else min(86.0, h * 0.32)
            min_b = min(86.0, h * 0.32)
            ha = max(min_a, min(h - min_b, h * ratio))
            hb = max(1.0, h - ha)
            rect_a = (x, y + hb, w, ha)
            rect_b = (x, y, w, hb)
            splitters_out.append({
                "region": region_name,
                "id": node["id"],
                "axis": "V",
                "rect": (x, y + hb - 3.0, w, 6.0),
                "parent_rect": rect,
            })

        compute_region_geometry(node.get("a"), rect_a, region_name, frames_out, splitters_out)
        compute_region_geometry(node.get("b"), rect_b, region_name, frames_out, splitters_out)


# ---------------------------------------------------------------------------
# AE-Style Drag-and-Drop Drop Zone Hit-Testing
# ---------------------------------------------------------------------------

def compute_drop_target(
    rx: float,
    ry: float,
    frames: list[dict],
    viewer_rect: tuple[float, float, float, float],
    dragging_panel_id: str,
    tab_h: float = 24.0,
) -> dict | None:
    """Compute the active AE-style blue drop zone under `(rx, ry)` during a panel tab drag."""
    if not dragging_panel_id:
        return None

    # 1. Check existing frames first (Tab Bar -> Combine/Reorder; Center -> Combine; Edges -> Split!)
    for fr in frames:
        fx, fy, fw, fh = fr["rect"]
        if not (fx <= rx <= fx + fw and fy <= ry <= fy + fh):
            continue

        is_self_solo = (len(fr["tabs"]) == 1 and fr["tabs"][0] == dragging_panel_id)

        # Tab bar area at top of frame -> Combine / Reorder at exact tab slot
        if ry >= fy + fh - tab_h - 4.0:
            if is_self_solo:
                return None
            n_tabs = max(1, len(fr["tabs"]))
            slot_w = min(130.0, fw / n_tabs)
            ins_idx = int(max(0, min(n_tabs, round((rx - fx) / max(1.0, slot_w)))))
            return {
                "kind": "FRAME",
                "region": fr["region"],
                "frame_id": fr["id"],
                "zone": "CENTER",
                "insert_index": ins_idx,
                "highlight_rect": (fx, fy + fh - tab_h, fw, tab_h),
                "frame_rect": fr["rect"],
                "label": "Combine / Reorder Tab",
            }

        rel_x = (rx - fx) / max(1.0, fw)
        rel_y = (ry - fy) / max(1.0, fh - tab_h)

        # Edge thresholds (24% from each edge triggers an AE split!)
        edge = 0.24
        if not is_self_solo:
            if rel_y >= 1.0 - edge:
                return {
                    "kind": "FRAME",
                    "region": fr["region"],
                    "frame_id": fr["id"],
                    "zone": "TOP",
                    "insert_index": None,
                    "highlight_rect": (fx, fy + fh * 0.5, fw, fh * 0.5),
                    "frame_rect": fr["rect"],
                    "label": "Split Above",
                }
            if rel_y <= edge:
                return {
                    "kind": "FRAME",
                    "region": fr["region"],
                    "frame_id": fr["id"],
                    "zone": "BOTTOM",
                    "insert_index": None,
                    "highlight_rect": (fx, fy, fw, fh * 0.5),
                    "frame_rect": fr["rect"],
                    "label": "Split Below",
                }
            if rel_x <= edge:
                return {
                    "kind": "FRAME",
                    "region": fr["region"],
                    "frame_id": fr["id"],
                    "zone": "LEFT",
                    "insert_index": None,
                    "highlight_rect": (fx, fy, fw * 0.5, fh),
                    "frame_rect": fr["rect"],
                    "label": "Split Left",
                }
            if rel_x >= 1.0 - edge:
                return {
                    "kind": "FRAME",
                    "region": fr["region"],
                    "frame_id": fr["id"],
                    "zone": "RIGHT",
                    "insert_index": None,
                    "highlight_rect": (fx + fw * 0.5, fy, fw * 0.5, fh),
                    "frame_rect": fr["rect"],
                    "label": "Split Right",
                }

        if is_self_solo:
            return None

        return {
            "kind": "FRAME",
            "region": fr["region"],
            "frame_id": fr["id"],
            "zone": "CENTER",
            "insert_index": None,
            "highlight_rect": (fx, fy, fw, fh),
            "frame_rect": fr["rect"],
            "label": "Combine as Tab",
        }

    # 2. Check Composition Viewer outer edges -> Dock into Left / Right / Bottom Region (reopens closed docks!)
    vx, vy, vw, vh = viewer_rect
    if vw > 40 and vh > 40 and vx <= rx <= vx + vw and vy <= ry <= vy + vh:
        margin_x = min(64.0, vw * 0.18)
        margin_y = min(56.0, vh * 0.18)
        if rx <= vx + margin_x:
            return {
                "kind": "REGION",
                "region": "left",
                "side": "RIGHT",
                "highlight_rect": (vx, vy, min(140.0, vw * 0.30), vh),
                "label": "Dock to Left Region",
            }
        if rx >= vx + vw - margin_x:
            w_hl = min(140.0, vw * 0.30)
            return {
                "kind": "REGION",
                "region": "right",
                "side": "LEFT",
                "highlight_rect": (vx + vw - w_hl, vy, w_hl, vh),
                "label": "Dock to Right Region",
            }
        if ry <= vy + margin_y:
            return {
                "kind": "REGION",
                "region": "bottom",
                "side": "TOP",
                "highlight_rect": (vx, vy, vw, min(110.0, vh * 0.30)),
                "label": "Dock to Bottom Region",
            }

    return None
