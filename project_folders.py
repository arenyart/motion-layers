# SPDX-License-Identifier: GPL-3.0-or-later
"""After Effects-style Project Panel Folder & Bin Tree Engine.

Supports:
  - Creating, nesting, renaming, and deleting custom folders in the Project Panel
  - Opening and collapsing BOTH custom folders and built-in bins (Solids, Footage, Layers)
  - Moving Compositions, Layers/Solids/Footage, and subfolders into any folder or back to root
  - Circular-reference protection when nesting folders
  - Persistent JSON storage on `scene.motion_layers.project_tree_json` synced across all Comps
"""

import copy
import json
import uuid
import bpy


BUILTIN_FOLDERS = ("SOLIDS", "FOOTAGE", "LAYERS")

_TREE_CACHE: dict[str, tuple[str, dict]] = {}


def default_project_tree() -> dict:
    return {
        "version": 1,
        "folders": [],
        "collapsed_builtin": [],
        "comp_folders": {},
        "layer_folders": {},
    }


def _normalize_tree(raw: dict | None) -> dict:
    if not isinstance(raw, dict):
        return default_project_tree()

    folders_in = raw.get("folders", ())
    folders = []
    seen_ids: set[str] = set()
    if isinstance(folders_in, list):
        for f in folders_in:
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id") or "").strip()
            if not fid or fid in seen_ids:
                continue
            seen_ids.add(fid)
            folders.append({
                "id": fid,
                "name": str(f.get("name") or "Untitled Folder").strip() or "Untitled Folder",
                "parent": str(f.get("parent") or "").strip(),
                "expanded": bool(f.get("expanded", True)),
            })

    # Fix broken or circular parent pointers
    by_id = {f["id"]: f for f in folders}
    for f in folders:
        p = f["parent"]
        if p and (p not in by_id or p == f["id"]):
            f["parent"] = ""
        else:
            # Guard against cycles
            vis = {f["id"]}
            cur = p
            while cur:
                if cur in vis or cur not in by_id:
                    f["parent"] = ""
                    break
                vis.add(cur)
                cur = by_id[cur]["parent"]

    cb_in = raw.get("collapsed_builtin", ())
    collapsed_builtin = []
    if isinstance(cb_in, (list, tuple, set)):
        for k in cb_in:
            if k in BUILTIN_FOLDERS and k not in collapsed_builtin:
                collapsed_builtin.append(k)

    comp_folders = {}
    cf_in = raw.get("comp_folders", {})
    if isinstance(cf_in, dict):
        for cname, fid in cf_in.items():
            if isinstance(cname, str) and fid in by_id:
                comp_folders[cname] = fid

    layer_folders = {}
    lf_in = raw.get("layer_folders", {})
    if isinstance(lf_in, dict):
        for luid, fid in lf_in.items():
            if isinstance(luid, str) and fid in by_id:
                layer_folders[luid] = fid

    return {
        "version": 1,
        "folders": folders,
        "collapsed_builtin": collapsed_builtin,
        "comp_folders": comp_folders,
        "layer_folders": layer_folders,
    }


def load_tree(scene) -> dict:
    """Load the normalized Project Panel folder tree for `scene`."""
    ml = getattr(scene, "motion_layers", None)
    if ml is None:
        return default_project_tree()
    raw = str(getattr(ml, "project_tree_json", "") or "")
    key = getattr(scene, "name", "default")
    if raw:
        cached = _TREE_CACHE.get(key)
        if cached is not None and cached[0] == raw:
            return cached[1]
        try:
            parsed = _normalize_tree(json.loads(raw))
        except Exception:
            parsed = default_project_tree()
        _TREE_CACHE[key] = (raw, parsed)
        return parsed
    return default_project_tree()


def save_tree(scene, tree: dict, sync_all_scenes: bool = True) -> dict:
    """Persist the normalized Project Panel folder tree and sync across all Compositions."""
    clean = _normalize_tree(tree)
    ml = getattr(scene, "motion_layers", None)
    if ml is None:
        return clean
    raw = json.dumps(clean, separators=(",", ":"))
    if hasattr(ml, "project_tree_json"):
        ml.project_tree_json = raw
    _TREE_CACHE[getattr(scene, "name", "default")] = (raw, clean)

    if sync_all_scenes:
        scenes = getattr(bpy.data, "scenes", None)
        if scenes is not None:
            for sc in scenes:
                if sc == scene or not hasattr(sc, "motion_layers"):
                    continue
                dml = sc.motion_layers
                if hasattr(dml, "project_tree_json"):
                    dml.project_tree_json = raw
                    _TREE_CACHE[getattr(sc, "name", "default")] = (raw, clean)
    return clean


# ---------------------------------------------------------------------------
# Folder CRUD, Open/Collapse, and Item Organization
# ---------------------------------------------------------------------------

def _next_folder_name(tree: dict, base: str = "Folder") -> str:
    existing = {f["name"] for f in tree["folders"]}
    idx = 1
    while f"{base} {idx}" in existing:
        idx += 1
    return f"{base} {idx}"


def get_folder(tree: dict, folder_id: str) -> dict | None:
    for f in tree["folders"]:
        if f["id"] == folder_id:
            return f
    return None


def is_descendant(tree: dict, folder_id: str, possible_ancestor_id: str) -> bool:
    """Return True if `folder_id` equals or lies inside `possible_ancestor_id`."""
    if not folder_id or not possible_ancestor_id:
        return False
    cur = folder_id
    by_id = {f["id"]: f for f in tree["folders"]}
    visited = set()
    while cur:
        if cur == possible_ancestor_id:
            return True
        if cur in visited or cur not in by_id:
            return False
        visited.add(cur)
        cur = by_id[cur]["parent"]
    return False


def create_folder(scene, name: str | None = None, parent_id: str = "") -> tuple[dict, str]:
    tree = copy.deepcopy(load_tree(scene))
    if parent_id and get_folder(tree, parent_id) is None:
        parent_id = ""
    # Auto-expand parent when adding a subfolder so user immediately sees it
    if parent_id:
        pf = get_folder(tree, parent_id)
        if pf is not None:
            pf["expanded"] = True
    fname = (name or "").strip() or _next_folder_name(tree, "Folder")
    folder = {
        "id": f"fld_{uuid.uuid4().hex[:6]}",
        "name": fname,
        "parent": parent_id,
        "expanded": True,
    }
    tree["folders"].append(folder)
    save_tree(scene, tree)
    return folder, f"Created folder '{fname}'"


def rename_folder(scene, folder_id: str, new_name: str) -> tuple[bool, str]:
    cleaned = (new_name or "").strip()
    if not cleaned:
        return False, "Folder name cannot be empty."
    tree = copy.deepcopy(load_tree(scene))
    f = get_folder(tree, folder_id)
    if f is None:
        return False, "Folder not found."
    f["name"] = cleaned
    save_tree(scene, tree)
    return True, f"Renamed folder -> '{cleaned}'"


def delete_folder(scene, folder_id: str) -> tuple[bool, str]:
    """Delete a custom folder, safely moving any child folders/comps/layers up to its parent."""
    tree = copy.deepcopy(load_tree(scene))
    target = get_folder(tree, folder_id)
    if target is None:
        return False, "Folder not found."
    parent_id = target["parent"]
    tname = target["name"]

    tree["folders"] = [f for f in tree["folders"] if f["id"] != folder_id]
    for f in tree["folders"]:
        if f["parent"] == folder_id:
            f["parent"] = parent_id

    for cname, fid in list(tree["comp_folders"].items()):
        if fid == folder_id:
            if parent_id:
                tree["comp_folders"][cname] = parent_id
            else:
                del tree["comp_folders"][cname]

    for luid, fid in list(tree["layer_folders"].items()):
        if fid == folder_id:
            if parent_id:
                tree["layer_folders"][luid] = parent_id
            else:
                del tree["layer_folders"][luid]

    save_tree(scene, tree)
    return True, f"Deleted folder '{tname}' (items preserved)"


def toggle_folder_expanded(scene, folder_id: str, is_builtin: bool = False) -> bool:
    """Toggle open/collapsed state of either a built-in folder ('SOLIDS'/'FOOTAGE'/'LAYERS') or custom folder."""
    tree = copy.deepcopy(load_tree(scene))
    if is_builtin:
        if folder_id not in BUILTIN_FOLDERS:
            return True
        if folder_id in tree["collapsed_builtin"]:
            tree["collapsed_builtin"].remove(folder_id)
            now_open = True
        else:
            tree["collapsed_builtin"].append(folder_id)
            now_open = False
        save_tree(scene, tree)
        return now_open

    f = get_folder(tree, folder_id)
    if f is None:
        return True
    f["expanded"] = not bool(f.get("expanded", True))
    save_tree(scene, tree)
    return bool(f["expanded"])


def set_all_folders_expanded(scene, expanded: bool) -> None:
    tree = copy.deepcopy(load_tree(scene))
    for f in tree["folders"]:
        f["expanded"] = bool(expanded)
    tree["collapsed_builtin"] = [] if expanded else list(BUILTIN_FOLDERS)
    save_tree(scene, tree)


def is_builtin_expanded(tree: dict, builtin_key: str) -> bool:
    return builtin_key not in tree.get("collapsed_builtin", ())


def move_folder(scene, folder_id: str, new_parent_id: str = "") -> tuple[bool, str]:
    tree = copy.deepcopy(load_tree(scene))
    f = get_folder(tree, folder_id)
    if f is None:
        return False, "Folder not found."
    if new_parent_id:
        if get_folder(tree, new_parent_id) is None:
            return False, "Target folder not found."
        if is_descendant(tree, new_parent_id, folder_id):
            return False, "Cannot move a folder inside itself."
        get_folder(tree, new_parent_id)["expanded"] = True
    f["parent"] = new_parent_id
    save_tree(scene, tree)
    dst_lbl = get_folder(tree, new_parent_id)["name"] if new_parent_id else "Project Root"
    return True, f"Moved '{f['name']}' -> {dst_lbl}"


def move_comp_to_folder(scene, comp_name: str, folder_id: str = "") -> tuple[bool, str]:
    tree = copy.deepcopy(load_tree(scene))
    if folder_id:
        dst = get_folder(tree, folder_id)
        if dst is None:
            return False, "Target folder not found."
        tree["comp_folders"][comp_name] = folder_id
        dst["expanded"] = True
        save_tree(scene, tree)
        return True, f"Moved '{comp_name}' -> {dst['name']}"
    tree["comp_folders"].pop(comp_name, None)
    save_tree(scene, tree)
    return True, f"Moved '{comp_name}' -> Project Root"


def move_layer_to_folder(scene, layer_uid: str, folder_id: str = "") -> tuple[bool, str]:
    if not layer_uid:
        return False, "Layer has no UID."
    tree = copy.deepcopy(load_tree(scene))
    if folder_id:
        dst = get_folder(tree, folder_id)
        if dst is None:
            return False, "Target folder not found."
        tree["layer_folders"][layer_uid] = folder_id
        dst["expanded"] = True
        save_tree(scene, tree)
        return True, f"Moved layer -> {dst['name']}"
    tree["layer_folders"].pop(layer_uid, None)
    save_tree(scene, tree)
    return True, "Moved layer -> Default Bin"


def rename_comp_in_tree(scene, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    tree = copy.deepcopy(load_tree(scene))
    if old_name in tree["comp_folders"]:
        tree["comp_folders"][new_name] = tree["comp_folders"].pop(old_name)
        save_tree(scene, tree)


def count_folder_items(tree: dict, folder_id: str, comps: list, layers: list) -> int:
    """Count direct children (subfolders, comps, layers) inside a custom folder."""
    cnt = sum(1 for f in tree["folders"] if f["parent"] == folder_id)
    cnt += sum(1 for sc in comps if tree["comp_folders"].get(sc.name, "") == folder_id)
    cnt += sum(1 for _li, l in layers if tree["layer_folders"].get(getattr(l, "uid", ""), "") == folder_id)
    return cnt
