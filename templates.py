# SPDX-License-Identifier: GPL-3.0-or-later
"""Project Templates manager: save and reuse compositions together with their 3D scenes."""

import json
import os
import re
import bpy


def get_template_directory(scene: bpy.types.Scene | None = None) -> str:
    """Return the active template folder (custom user folder or Blender user config default)."""
    if scene is not None and hasattr(scene, "motion_layers"):
        custom = scene.motion_layers.template_folder.strip()
        if custom:
            abs_dir = bpy.path.abspath(custom)
            os.makedirs(abs_dir, exist_ok=True)
            return abs_dir

    try:
        base = bpy.utils.user_resource("DATAFILES", path="motion_layers_templates", create=True)
        if base:
            return base
    except Exception:
        pass

    fallback = os.path.join(os.path.expanduser("~"), ".motion_layers_templates")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]+", "_", name.strip()).strip("_")
    return cleaned or "motion_template"


def save_current_as_template(scene: bpy.types.Scene) -> tuple[bool, str]:
    """Save the current .blend scene + MotionLayers setup into the templates directory."""
    ml = scene.motion_layers
    tname = ml.template_name.strip() or "Untitled Template"
    tdir = get_template_directory(scene)
    slug = _slugify(tname)
    blend_path = os.path.join(tdir, f"{slug}.blend")
    meta_path = os.path.join(tdir, f"{slug}.json")

    try:
        bpy.ops.wm.save_as_mainfile(filepath=blend_path, copy=True)
        meta = {
            "name": tname,
            "layer_count": len(ml.layers),
            "frame_start": int(scene.frame_start),
            "frame_end": int(scene.frame_end),
            "resolution": [int(scene.render.resolution_x), int(scene.render.resolution_y)],
        }
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
        return True, f"Saved template '{tname}' to {blend_path}"
    except Exception as exc:
        return False, f"Could not save template: {exc}"


def list_templates(scene: bpy.types.Scene | None = None) -> list[tuple[str, str]]:
    """Return list of (display_name, blend_filepath) for saved templates."""
    tdir = get_template_directory(scene)
    if not os.path.isdir(tdir):
        return []
    results = []
    for fname in sorted(os.listdir(tdir)):
        if not fname.lower().endswith(".blend"):
            continue
        full = os.path.join(tdir, fname)
        slug = os.path.splitext(fname)[0]
        display = slug.replace("_", " ")
        meta_path = os.path.join(tdir, f"{slug}.json")
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                    display = meta.get("name", display)
            except Exception:
                pass
        results.append((display, full))
    return results


def open_template(filepath: str) -> tuple[bool, str]:
    """Open a template .blend file cleanly as a fresh composition."""
    if not filepath or not os.path.isfile(filepath):
        return False, f"Template file not found: {filepath}"
    try:
        bpy.ops.wm.open_mainfile(filepath=filepath)
        return True, f"Opened template: {os.path.basename(filepath)}"
    except Exception as exc:
        return False, f"Could not open template: {exc}"
