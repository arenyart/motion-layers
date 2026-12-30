# SPDX-License-Identifier: GPL-3.0-or-later
"""Property groups, enums, effect catalog, and reactive update callbacks for MotionLayers."""

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import PropertyGroup


# ---------------------------------------------------------------------------
# Enum Definitions & Color Constants
# ---------------------------------------------------------------------------

LAYER_TYPE_ITEMS = [
    ("TEXT", "Text", "Live editable typography layer with per-character animators", "FONT_DATA", 0),
    ("SHAPE", "Shape", "Procedural vector shape with fill, stroke, and animated stroke trim", "MESH_CIRCLE", 1),
    ("SOLID", "Solid", "Solid color / procedural generator layer", "MESH_PLANE", 2),
    ("IMAGE", "Image", "Still image layer with alpha support", "IMAGE_DATA", 3),
    ("VIDEO", "Video", "Animated video clip or image sequence layer", "FILE_MOVIE", 4),
    ("NULL", "Null", "Invisible transform controller for parenting hierarchies", "EMPTY_AXIS", 5),
    ("ADJUSTMENT", "Adjustment", "Applies stacked effects to the full scene & layers below", "SHADERFX", 6),
    ("REFLECTIVE_FLOOR", "Reflective Floor", "Glossy reflective floor mirroring 3D layers standing on it", "MOD_MIRROR", 7),
    ("PRECOMP", "Pre-Comp", "Nested composition layer — double-click to step inside and edit", "OUTLINER_COLLECTION", 8),
    ("SVG", "Vector (SVG)", "Imported scalable vector graphic / logo with optional 3D extrude", "CURVE_BEZCURVE", 9),
    ("GREASE_PENCIL", "Paint / GP", "After Effects-style Grease Pencil paint, Write-On animation & brush mask layer", "OUTLINER_OB_GREASEPENCIL", 10),
]

BLEND_MODE_ITEMS = [
    ("NORMAL", "Normal", "Standard alpha-over compositing"),
    ("MULTIPLY", "Multiply", "Multiply colors (darkens; reads like paint on surfaces)"),
    ("SCREEN", "Screen", "Inverse multiply (brightens; removes blacks)"),
    ("ADD", "Add", "Linear additive glow (ideal for neon, sparks, HUDs)"),
    ("OVERLAY", "Overlay", "Combines Multiply and Screen for rich contrast"),
    ("SOFT_LIGHT", "Soft Light", "Subtle photographic contrast blend"),
    ("HARD_LIGHT", "Hard Light", "Punchy high-contrast blend"),
    ("DARKEN", "Darken", "Retains darker channel values"),
    ("LIGHTEN", "Lighten", "Retains lighter channel values"),
    ("COLOR_DODGE", "Color Dodge", "Intense bright highlights"),
    ("COLOR_BURN", "Color Burn", "Deep saturated shadows"),
    ("DIFFERENCE", "Difference", "Absolute color difference"),
    ("EXCLUSION", "Exclusion", "Lower-contrast inversion difference"),
    ("COLOR", "Color", "Applies layer hue & saturation onto background luminance"),
]

TRACK_MATTE_ITEMS = [
    ("NONE", "No Matte", "No track matte applied"),
    ("ALPHA", "Alpha Matte", "Show this layer only inside the matte layer's alpha"),
    ("ALPHA_INV", "Alpha Inverted", "Cut out the matte layer's alpha from this layer"),
    ("LUMA", "Luma Matte", "Mask opacity by the matte layer's brightness"),
    ("LUMA_INV", "Luma Inverted", "Mask opacity by inverted brightness of matte layer"),
]

LABEL_COLOR_ITEMS = [
    ("RED", "Red", "Crimson label"),
    ("ORANGE", "Orange", "Tangerine label"),
    ("YELLOW", "Yellow", "Amber label"),
    ("GREEN", "Green", "Emerald label"),
    ("CYAN", "Cyan", "Aqua label"),
    ("BLUE", "Blue", "Cobalt label"),
    ("PURPLE", "Purple", "Violet label"),
    ("PINK", "Pink", "Magenta label"),
    ("MINT", "Mint", "Seafoam label"),
    ("GRAY", "Gray", "Neutral slate label"),
]

LABEL_COLOR_RGBA = {
    "RED": (0.88, 0.25, 0.28, 1.0),
    "ORANGE": (0.93, 0.52, 0.18, 1.0),
    "YELLOW": (0.92, 0.78, 0.20, 1.0),
    "GREEN": (0.28, 0.76, 0.42, 1.0),
    "CYAN": (0.18, 0.76, 0.85, 1.0),
    "BLUE": (0.28, 0.54, 0.94, 1.0),
    "PURPLE": (0.62, 0.38, 0.90, 1.0),
    "PINK": (0.90, 0.36, 0.66, 1.0),
    "MINT": (0.34, 0.84, 0.70, 1.0),
    "GRAY": (0.52, 0.56, 0.62, 1.0),
}

DEFAULT_LABEL_BY_TYPE = {
    "TEXT": "RED",
    "SHAPE": "CYAN",
    "SOLID": "PURPLE",
    "IMAGE": "GREEN",
    "VIDEO": "BLUE",
    "NULL": "ORANGE",
    "ADJUSTMENT": "PINK",
    "REFLECTIVE_FLOOR": "MINT",
    "PRECOMP": "YELLOW",
    "SVG": "MINT",
    "GREASE_PENCIL": "ORANGE",
}

SHAPE_KIND_ITEMS = [
    ("RECT", "Rectangle", "Sharp-cornered rectangle"),
    ("ROUNDED_RECT", "Rounded Rectangle", "Rectangle with adjustable corner radius"),
    ("ELLIPSE", "Ellipse / Circle", "Smooth circle or ellipse"),
    ("POLYGON", "Polygon", "Regular N-sided polygon"),
    ("STAR", "Star", "Adjustable N-point star"),
    ("LINE", "Line / Path", "Straight horizontal/angled vector path for draw-on lines"),
    ("ARROW", "Arrow", "Directional callout arrow"),
    ("RING", "Ring / Arc", "Hollow circular ring / radial meter"),
]

TEXT_ANIMATOR_PRESET_ITEMS = [
    ("NONE", "Off", "No per-character text animation"),
    ("RISE_UP", "Rise Up", "Characters rise cleanly from below with fade"),
    ("POP_IN", "Pop In", "Characters scale from 0 with snappy overshoot"),
    ("SLIDE_LEFT", "Slide From Left", "Characters slide in sequentially from left"),
    ("SLIDE_RIGHT", "Slide From Right", "Characters slide in sequentially from right"),
    ("TYPEWRITER", "Typewriter", "Characters type on crisply one by one"),
    ("FADE_IN", "Smooth Fade", "Characters fade in smoothly across range"),
    ("WAVE", "Kinetic Wave", "Continuous sine wave bounce across characters"),
    ("GLITCH_SCRAMBLE", "Glitch Jitter", "Digital jitter & flicker reveal per character"),
    ("TRACKING_EXPAND", "Tracking Expand", "Characters expand gracefully outward from center"),
    ("SPIN_IN", "3D Flip / Spin In", "Characters flip on Y-axis into place"),
]

EASE_TYPE_ITEMS = [
    ("EASE_OUT", "Ease Out (Cubic)", "Fast start, silky smooth landing"),
    ("EASE_IN_OUT", "Easy Ease", "Smooth acceleration and deceleration"),
    ("BACK_OVERSHOOT", "Overshoot (Back)", "Snappy spring overshoot past target"),
    ("BOUNCE", "Bounce", "Playful elastic bounce landing"),
    ("LINEAR", "Linear", "Constant speed"),
]

# 30 GPU / Shader & Compositor Effects
EFFECT_TYPE_ITEMS = [
    # --- Blur & Sharpen (4) ---
    ("GAUSSIAN_BLUR", "Gaussian Blur", "Smooth multi-tap Gaussian blur", "Blur"),
    ("DIRECTIONAL_BLUR", "Directional Blur", "Motion blur along a chosen angle", "Blur"),
    ("RADIAL_BLUR", "Radial Zoom Blur", "Zoom/spin blur radiating from center", "Blur"),
    ("SHARPEN", "Unsharp Mask / Sharpen", "Crisp local edge contrast enhancement", "Blur"),
    # --- Glow & Stylize (7) ---
    ("GLOW", "Glow", "Luminous emissive bloom around bright regions", "Glow & Stylize"),
    ("NEON_GLOW", "Neon Glow", "Dual-core vibrant neon sign emission with core tint", "Glow & Stylize"),
    ("DROP_SHADOW", "Drop Shadow", "Offset soft shadow behind layer", "Glow & Stylize"),
    ("STROKE_OUTLINE", "Outer Glow / Edge Rim", "Fresnel/edge rim outline accent", "Glow & Stylize"),
    ("POSTERIZE", "Posterize", "Quantize tonal levels for graphic look", "Glow & Stylize"),
    ("THRESHOLD", "Threshold", "High-contrast black & white cutoff", "Glow & Stylize"),
    ("MOSAIC", "Mosaic / Pixelate", "Crisp retro pixel block quantization", "Glow & Stylize"),
    ("CC_LIGHT_SWEEP", "CC Light Sweep", "Animated specular light bar sweeping across logos & text", "Glow & Stylize"),
    ("ROUGHEN_EDGES", "Roughen Edges", "Organic hand-drawn / noisy edge erosion on alpha", "Glow & Stylize"),
    ("FIND_EDGES", "Find Edges", "Highlight tonal contours & graphic line edges", "Glow & Stylize"),
    # --- Generate (8) ---
    ("GRADIENT_RAMP", "Gradient Ramp", "2-color linear or radial gradient fill", "Generate"),
    ("FOUR_COLOR_GRADIENT", "4-Color Gradient", "Organic 4-corner mesh color gradient", "Generate"),
    ("FILL_COLOR", "Fill Color", "Solid color tint override preserving alpha", "Generate"),
    ("CHECKER_GRID", "Grid", "Procedural grid overlay with color, size, and line width controls", "Generate"),
    ("CHECKERBOARD", "Checkerboard", "Classic 2-color procedural checkerboard pattern", "Generate"),
    ("CIRCLE_GEN", "Circle", "Procedural circle / radial spotlight generator", "Generate"),
    ("FRACTAL_NOISE", "Fractal Noise", "Multi-octave animated FBM noise texture", "Generate"),
    ("NOISE_PLASMA", "Fractal Plasma", "Animated procedural noise & marble energy texture", "Generate"),
    # --- Transition (4) ---
    ("LINEAR_WIPE", "Linear Wipe", "Directional straight-edge transition wipe with feather", "Transition"),
    ("RADIAL_WIPE", "Radial Wipe", "Clock / pie radial sweep transition with feather", "Transition"),
    ("VENETIAN_BLINDS", "Venetian Blinds", "Animated slatted blinds transition wipe", "Transition"),
    ("IRIS_WIPE", "Iris Wipe", "Circular expanding / contracting iris reveal", "Transition"),
    # --- Color Correction (9) ---
    ("BRIGHT_CONTRAST", "Brightness & Contrast", "Adjust luminance and tonal contrast", "Color"),
    ("HUE_SATURATION", "Hue / Saturation", "Rotate hue, boost saturation, shift lightness", "Color"),
    ("EXPOSURE", "Exposure & Gamma", "Photographic stop exposure and gamma curve", "Color"),
    ("LEVELS", "Levels (Black / White)", "Remap black point, white point, and midtones", "Color"),
    ("VIBRANCE", "Vibrance", "Smart saturation boost preserving skin tones", "Color"),
    ("PHOTO_FILTER", "Photo Filter", "Warm / cool photographic lens tint filter", "Color"),
    ("TINT", "Tint (Duotone)", "Map darks and lights to two custom colors", "Color"),
    ("TRITONE", "Tritone", "Map shadows, midtones, and highlights to 3 colors", "Color"),
    ("INVERT", "Invert", "Invert RGB channels", "Color"),
    # --- Distort & Glitch (6) ---
    ("RGB_SPLIT", "RGB Split (Chromatic)", "Offset red/green/blue channels for lens or glitch look", "Distort"),
    ("GLITCH_DISPLACE", "Digital Glitch", "Animated horizontal block slicing & RGB shift", "Distort"),
    ("TURBULENT_DISPLACE", "Turbulent Displace", "Organic wave/noise UV distortion", "Distort"),
    ("WAVE_WARP", "Wave Warp", "Smooth sinusoidal liquid warp", "Distort"),
    ("MIRROR", "Mirror", "Reflect image cleanly across a customizable axis", "Distort"),
    ("TWIRL", "Twirl", "Spiral rotational UV vortex distortion", "Distort"),
    # --- Keying & Matte (2) ---
    ("EXTRACT_LUMA", "Extract (Luma Key)", "Key out dark or bright regions by luminance with softness", "Keying & Matte"),
    ("SIMPLE_CHOKER", "Simple Choker", "Shrink or expand layer alpha edges cleanly", "Keying & Matte"),
    # --- Film & Finish (3) ---
    ("FILM_GRAIN", "Film Grain", "Animated organic analog cinema grain", "Film"),
    ("VIGNETTE", "Vignette", "Soft darkened lens border falloff", "Film"),
    ("SCANLINES", "CRT Scanlines", "Retro monitor horizontal scanlines & flicker", "Film"),
    ("SCANIMATE", "Scanimate (Analog Synth)", "1970s/80s CRT analog video synthesizer — beam fold/wave, twist, scanlines, phosphor bloom & colorizer", "Film"),
    # --- Blender Real-Time Compositor GPU Effects (24) ---
    ("COMP_GLARE", "Glare / Streaks (GPU)", "Blender real-time GPU optical streaks & glare", "Compositor (GPU)"),
    ("COMP_FOG_GLOW", "Fog Glow / Bloom (GPU)", "Blender real-time GPU soft atmospheric bloom", "Compositor (GPU)"),
    ("COMP_GHOSTS", "Lens Ghosts / Flare (GPU)", "Blender real-time GPU optical ghost lens flare", "Compositor (GPU)"),
    ("COMP_LENS_DISTORT", "Lens Distortion (GPU)", "Blender real-time GPU lens warp & chromatic dispersion", "Compositor (GPU)"),
    ("COMP_SUN_BEAMS", "Sun Beams / God Rays (GPU)", "Blender real-time GPU directional volumetric light rays", "Compositor (GPU)"),
    ("COMP_KUWAHARA", "Kuwahara Painterly (GPU)", "Blender real-time GPU painterly oil-brush filter", "Compositor (GPU)"),
    ("COMP_BOKEH_BLUR", "Bokeh Blur (GPU)", "Blender real-time GPU optical aperture bokeh blur", "Compositor (GPU)"),
    ("COMP_BILATERAL_BLUR", "Bilateral Blur (GPU)", "Blender real-time GPU edge-preserving smoothing blur", "Compositor (GPU)"),
    ("COMP_DEFOCUS", "Defocus / Lens Blur (GPU)", "Blender real-time GPU camera f-stop lens defocus", "Compositor (GPU)"),
    ("COMP_DILATE_ERODE", "Dilate / Erode (GPU)", "Blender real-time GPU expand or shrink bright features & mattes", "Compositor (GPU)"),
    ("COMP_DESPECKLE", "Despeckle (GPU)", "Blender real-time GPU firefly & hot-pixel noise filter", "Compositor (GPU)"),
    ("COMP_ANTI_ALIAS", "Anti-Aliasing SMAA (GPU)", "Blender real-time GPU post-process edge anti-aliasing", "Compositor (GPU)"),
    ("COMP_EDGE_DETECT", "Edge Detect / Sobel (GPU)", "Blender real-time GPU Sobel edge detection filter", "Compositor (GPU)"),
    ("COMP_EMBOSS", "Emboss / Relief (GPU)", "Blender real-time GPU sculpted emboss relief filter", "Compositor (GPU)"),
    ("COMP_DENOISE", "Denoise (GPU)", "Blender real-time GPU image denoiser", "Compositor (GPU)"),
    ("COMP_COLOR_BALANCE", "Color Balance 3-Way (GPU)", "Blender real-time GPU Lift / Gamma / Gain grading", "Compositor (GPU)"),
    ("COMP_TONEMAP", "Tone Map HDR (GPU)", "Blender real-time GPU HDR photographic tone mapping", "Compositor (GPU)"),
    ("COMP_COLOR_CORRECTION", "Color Correction (GPU)", "Blender real-time GPU master saturation, contrast, gamma & gain", "Compositor (GPU)"),
    ("COMP_BW_MONOCHROME", "Black & White (GPU)", "Blender real-time GPU luminance monochrome conversion", "Compositor (GPU)"),
    ("COMP_CHROMA_KEY", "Chroma Key / Green Screen (GPU)", "Blender real-time GPU color/chroma key matting", "Compositor (GPU)"),
    ("COMP_LUMA_KEY", "Luminance Key (GPU)", "Blender real-time GPU brightness-based luma keying", "Compositor (GPU)"),
    ("COMP_COLOR_SPILL", "Color Spill Suppress (GPU)", "Blender real-time GPU green/blue screen spill suppression", "Compositor (GPU)"),
    ("COMP_FLIP", "Flip / Mirror (GPU)", "Blender real-time GPU horizontal/vertical mirror flip", "Compositor (GPU)"),
    ("COMP_TRANSFORM", "Transform / Pan & Zoom (GPU)", "Blender real-time GPU 2D translate, rotate & scale", "Compositor (GPU)"),
]

EFFECT_ENUM_ITEMS = [(eid, label, desc) for eid, label, desc, _cat in EFFECT_TYPE_ITEMS]
EFFECT_CATEGORY_MAP = {eid: cat for eid, _label, _desc, cat in EFFECT_TYPE_ITEMS}
EFFECT_LABEL_MAP = {eid: label for eid, label, _desc, _cat in EFFECT_TYPE_ITEMS}

# Generic base values shared by every effect (matches the PropertyGroup defaults below)
EFFECT_BASE_DEFAULTS = {
    "intensity": 1.0, "radius": 0.02, "amount": 0.5, "threshold": 0.5, "angle": 0.0,
    "scale": 5.0, "scale_y": 6.0, "speed": 1.0, "softness": 0.5, "offset_x": 0.02, "offset_y": -0.02,
    "end_x": 0.5, "end_y": 0.0,
    "mix": 1.0, "mode": "LINEAR", "invert": False,
    "color_a": (0.12, 0.55, 1.0, 1.0), "color_b": (0.95, 0.20, 0.65, 1.0),
    "color_c": (1.0, 0.80, 0.15, 1.0), "color_d": (0.10, 0.90, 0.65, 1.0),
}

# Per-effect overrides so every effect is clearly visible the moment it is applied.
# Distances (radius / offset) are fractions of the composition frame height.
EFFECT_DEFAULTS = {
    "GAUSSIAN_BLUR": {"radius": 0.012},
    "DIRECTIONAL_BLUR": {"radius": 0.03, "angle": 0.0},
    "RADIAL_BLUR": {"radius": 0.05},
    "SHARPEN": {"radius": 0.01, "amount": 1.0},
    "GLOW": {"intensity": 1.0, "amount": 0.25, "color_a": (1.0, 0.85, 0.55, 1.0)},
    "NEON_GLOW": {"intensity": 1.0, "softness": 0.5, "speed": 0.0, "amount": 0.3},
    "DROP_SHADOW": {"color_a": (0.0, 0.0, 0.0, 1.0), "offset_x": 0.012, "offset_y": -0.012,
                    "intensity": 0.75, "softness": 0.4},
    "STROKE_OUTLINE": {"color_a": (1.0, 0.78, 0.10, 1.0), "radius": 0.006},
    "POSTERIZE": {"scale": 4.0},
    "THRESHOLD": {"threshold": 0.5},
    "MOSAIC": {"scale": 3.0},
    "CC_LIGHT_SWEEP": {"offset_x": 0.5, "angle": -30.0, "radius": 0.12, "intensity": 1.4, "color_a": (1.0, 0.98, 0.92, 1.0)},
    "ROUGHEN_EDGES": {"amount": 0.35, "scale": 8.0, "speed": 0.0, "softness": 0.2},
    "FIND_EDGES": {"threshold": 0.25, "intensity": 1.5, "invert": False, "mix": 1.0},
    "GRADIENT_RAMP": {"mode": "LINEAR", "offset_x": 0.5, "offset_y": 1.0, "end_x": 0.5, "end_y": 0.0},
    "CHECKER_GRID": {"scale": 10.0, "scale_y": 6.0, "radius": 0.06, "color_a": (0.85, 0.92, 1.0, 1.0), "mix": 1.0},
    "CHECKERBOARD": {"scale": 8.0, "color_a": (0.92, 0.92, 0.92, 1.0), "color_b": (0.14, 0.15, 0.18, 1.0)},
    "CIRCLE_GEN": {"radius": 0.35, "softness": 0.04, "offset_x": 0.5, "offset_y": 0.5, "color_a": (1.0, 1.0, 1.0, 1.0)},
    "FRACTAL_NOISE": {"scale": 4.5, "amount": 1.2, "offset_x": 0.0, "speed": 0.5, "mix": 1.0},
    "NOISE_PLASMA": {"scale": 3.0, "speed": 1.0, "amount": 0.5},
    "LINEAR_WIPE": {"amount": 0.35, "angle": 0.0, "softness": 0.06},
    "RADIAL_WIPE": {"amount": 0.35, "angle": 0.0, "softness": 0.04, "invert": False},
    "VENETIAN_BLINDS": {"amount": 0.35, "angle": 0.0, "scale": 10.0, "softness": 0.08},
    "IRIS_WIPE": {"amount": 0.35, "softness": 0.06, "invert": False},
    "BRIGHT_CONTRAST": {"offset_x": 0.1, "amount": 0.3},
    "HUE_SATURATION": {"angle": 60.0, "intensity": 1.25, "offset_x": 0.0},
    "EXPOSURE": {"amount": 0.5, "intensity": 1.0},
    "LEVELS": {"offset_x": 0.1, "intensity": 0.85},
    "VIBRANCE": {"amount": 0.65, "intensity": 1.0, "mix": 1.0},
    "PHOTO_FILTER": {"color_a": (1.0, 0.62, 0.25, 1.0), "amount": 0.35, "mix": 1.0},
    "TINT": {"color_a": (0.05, 0.05, 0.25, 1.0), "color_b": (1.0, 0.85, 0.55, 1.0)},
    "RGB_SPLIT": {"offset_x": 0.006, "offset_y": 0.0},
    "GLITCH_DISPLACE": {"amount": 0.6, "scale": 12.0, "speed": 4.0},
    "TURBULENT_DISPLACE": {"amount": 0.5, "scale": 3.0, "speed": 1.0},
    "WAVE_WARP": {"amount": 0.5, "scale": 2.0, "speed": 2.0},
    "MIRROR": {"angle": 0.0, "offset_x": 0.5, "offset_y": 0.5},
    "TWIRL": {"amount": 1.2, "radius": 0.45, "offset_x": 0.5, "offset_y": 0.5},
    "EXTRACT_LUMA": {"threshold": 0.15, "softness": 0.12, "invert": False},
    "SIMPLE_CHOKER": {"amount": 0.15, "softness": 0.05},
    "FILM_GRAIN": {"amount": 0.45, "scale": 1.8, "speed": 1.0},
    "VIGNETTE": {"intensity": 0.85, "softness": 0.5, "amount": 0.5},
    "SCANLINES": {"amount": 0.55, "scale": 4.0, "speed": 1.0},
    "SCANIMATE": {
        "amount": 0.45,
        "intensity": 0.25,
        "scale": 2.5,
        "scale_y": 1.8,
        "angle": 12.0,
        "speed": 2.0,
        "softness": 0.45,
        "radius": 0.35,
        "threshold": 0.35,
        "color_a": (1.0, 0.42, 0.12, 1.0),
        "mix": 1.0,
    },
    "COMP_GLARE": {"intensity": 1.0, "threshold": 0.7, "scale": 4.0, "angle": 15.0, "softness": 0.85},
    "COMP_FOG_GLOW": {"intensity": 1.0, "threshold": 0.65, "softness": 0.75},
    "COMP_GHOSTS": {"intensity": 1.0, "threshold": 0.75, "scale": 3.0, "amount": 0.25},
    "COMP_LENS_DISTORT": {"amount": 0.18, "intensity": 0.08},
    "COMP_SUN_BEAMS": {"amount": 0.35, "offset_x": 0.5, "offset_y": 0.5},
    "COMP_KUWAHARA": {"scale": 6.0, "amount": 0.6},
    "COMP_BOKEH_BLUR": {"radius": 0.02, "scale": 6.0, "angle": 0.0},
    "COMP_BILATERAL_BLUR": {"scale": 5.0, "softness": 0.35, "amount": 1.5},
    "COMP_DEFOCUS": {"radius": 0.02, "threshold": 0.0},
    "COMP_DILATE_ERODE": {"amount": 4.0},
    "COMP_DESPECKLE": {"threshold": 0.5, "amount": 0.75},
    "COMP_ANTI_ALIAS": {"threshold": 0.1, "amount": 0.25},
    "COMP_EDGE_DETECT": {"amount": 1.0},
    "COMP_EMBOSS": {"amount": 1.0},
    "COMP_DENOISE": {"mix": 1.0},
    "COMP_COLOR_BALANCE": {
        "color_a": (0.95, 0.98, 1.05, 1.0),
        "color_b": (1.0, 1.0, 1.0, 1.0),
        "color_c": (1.05, 1.0, 0.94, 1.0),
    },
    "COMP_TONEMAP": {"intensity": 0.18, "amount": 1.0},
    "COMP_COLOR_CORRECTION": {"intensity": 1.15, "amount": 1.1, "softness": 1.0, "offset_x": 1.0},
    "COMP_BW_MONOCHROME": {"mix": 1.0},
    "COMP_CHROMA_KEY": {"color_a": (0.05, 0.85, 0.15, 1.0), "threshold": 0.35, "softness": 0.15},
    "COMP_LUMA_KEY": {"threshold": 0.2, "amount": 0.85},
    "COMP_COLOR_SPILL": {"amount": 1.0, "threshold": 0.5},
    "COMP_FLIP": {"mode": "HORIZONTAL"},
    "COMP_TRANSFORM": {"offset_x": 0.0, "offset_y": 0.0, "angle": 0.0, "scale": 1.0},
}


def apply_effect_defaults(eff) -> None:
    """Reset an effect's parameters to the tuned defaults for its effect type."""
    values = dict(EFFECT_BASE_DEFAULTS)
    values.update(EFFECT_DEFAULTS.get(getattr(eff, "effect_type", ""), {}))
    prev = begin_sync_guard()
    try:
        for key, val in values.items():
            try:
                setattr(eff, key, val)
            except Exception:
                pass
    finally:
        end_sync_guard(prev)

EFFECT_MODE_ITEMS = [
    ("LINEAR", "Linear", "Linear mode"),
    ("RADIAL", "Radial", "Radial mode"),
    ("HORIZONTAL", "Horizontal", "Horizontal axis"),
    ("VERTICAL", "Vertical", "Vertical axis"),
]

EXPORT_FORMAT_ITEMS = [
    ("BLENDER", "Blender Output Settings", "Use Blender's exact native Render & Output Properties (Engine, Codec, Format, Depth, Audio)"),
    ("MP4", "MP4 Video (H.264)", "Render H.264 MP4 video with FFmpeg"),
    ("PRORES_MOV", "QuickTime ProRes (Alpha)", "Render QuickTime MOV (supports RGBA alpha)"),
    ("PNG_SEQ", "PNG Image Sequence", "Render numbered PNG frames (supports alpha)"),
    ("EXR_SEQ", "OpenEXR Sequence (16/32-bit)", "Render high-bit-depth float OpenEXR frames (linear/alpha)"),
    ("PNG_FRAME", "Single Frame (PNG)", "Render only the current playhead frame as PNG"),
]

COLOR_DEPTH_BPC_ITEMS = [
    ("8", "8 bpc", "8 bits per channel integer color depth (standard video & PNG)"),
    ("16", "16 bpc", "16 bits per channel high-precision color depth (16-bit PNG/TIFF & Half-Float EXR, full compositor precision)"),
    ("32", "32 bpc (Float)", "32 bits per channel floating-point HDR color depth (Full-Float OpenEXR & full compositor precision)"),
]

MASK_SHAPE_ITEMS = [
    ("RECT", "Rectangle", "Rectangular mask with optional corner roundness"),
    ("ELLIPSE", "Ellipse", "Elliptical / circular mask"),
    ("POLYGON", "Polygon", "Regular N-sided polygon mask"),
    ("STAR", "Star", "Starburst mask with adjustable points and inner radius"),
    ("CUSTOM", "Freeform Path", "Editable vertex polygon mask with keyframeable Mask Path"),
]

MASK_MODE_ITEMS = [
    ("ADD", "Add", "Reveal area inside mask (union with previous masks)"),
    ("SUBTRACT", "Subtract", "Cut out area inside mask"),
    ("INTERSECT", "Intersect", "Keep only overlap with previous masks"),
    ("NONE", "None", "Disable mask effect (guide outline only)"),
]

MASK_COLOR_PALETTE = (
    (1.0, 0.82, 0.22, 1.0),   # AE Gold
    (0.92, 0.34, 0.96, 1.0),  # AE Magenta
    (0.18, 0.86, 1.0, 1.0),   # AE Cyan
    (0.48, 0.96, 0.24, 1.0),  # AE Lime
    (1.0, 0.48, 0.22, 1.0),   # AE Orange
    (1.0, 0.32, 0.48, 1.0),   # AE Coral
)



# ---------------------------------------------------------------------------
# Reactive Sync Guard & Callbacks
# ---------------------------------------------------------------------------

_SYNC_GUARD = False


def begin_sync_guard():
    global _SYNC_GUARD
    prev = _SYNC_GUARD
    _SYNC_GUARD = True
    return prev


def end_sync_guard(prev: bool):
    global _SYNC_GUARD
    _SYNC_GUARD = prev


def _on_layer_transform_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import layer_manager
    layer_manager.sync_layer_transform_to_object(context.scene, self)


def _on_layer_3d_toggle(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import layer_manager
    layer_manager.apply_layer_3d_mode(context.scene, self)


def _on_layer_parent_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import layer_manager
    layer_manager.apply_layer_parenting(context.scene, self)


def _on_layer_visibility_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import layer_manager
    layer_manager.sync_all_visibility(context.scene)


def _on_layer_content_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import layer_manager
    layer_manager.rebuild_layer_geometry(context.scene, self)


def _on_layer_material_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    from . import effects_engine
    effects_engine.rebuild_layer_material(context.scene, self)


def _on_layer_name_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    if self.object_ref is not None:
        try:
            self.object_ref.name = f"ML_{self.name}"
        except Exception:
            pass


def _on_effect_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers"):
        return
    ml = scene.motion_layers
    for layer in ml.layers:
        for eff in layer.effects:
            if eff == self:
                from . import effects_engine
                effects_engine.rebuild_layer_material(scene, layer)
                return


def _on_color_depth_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    scene = context.scene
    if scene is None:
        return
    from . import exporter
    exporter.apply_project_color_depth(scene, getattr(self, "color_depth_bpc", "8"), sync_all_comps=True)


def _on_text_animator_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers"):
        return
    ml = scene.motion_layers
    for layer in ml.layers:
        if layer.text_animator == self:
            from . import effects_engine, text_animators
            need_rebuild = (
                (not self.enabled)
                or (self.preset == "NONE")
                or (len(text_animators.get_char_objects(layer)) == 0)
            )
            if need_rebuild:
                text_animators.rebuild_text_animator(scene, layer)
                effects_engine.rebuild_layer_material(scene, layer)
            text_animators.evaluate_text_animator(scene, layer, scene.frame_current)
            return


def _on_mask_update(self, context):
    if _SYNC_GUARD or context is None:
        return
    scene = context.scene
    if scene is None or not hasattr(scene, "motion_layers"):
        return
    ml = scene.motion_layers
    for layer in ml.layers:
        for m in getattr(layer, "masks", ()):
            if m == self:
                from . import masks_engine
                masks_engine.sync_layer_masks_live(scene, layer)
                return


# ---------------------------------------------------------------------------
# Property Groups
# ---------------------------------------------------------------------------

class MotionMaskItem(PropertyGroup):
    """Single After Effects-style animated vector mask on a layer (regular or Adjustment)."""

    uid: StringProperty(name="UID", default="")
    name: StringProperty(name="Name", default="Mask 1")
    enabled: BoolProperty(name="Enabled", default=True, update=_on_mask_update)
    expanded: BoolProperty(name="Expanded", default=True)

    shape_type: EnumProperty(
        name="Shape",
        items=MASK_SHAPE_ITEMS,
        default="RECT",
        update=_on_mask_update,
    )
    mode: EnumProperty(
        name="Mode",
        items=MASK_MODE_ITEMS,
        default="ADD",
        update=_on_mask_update,
    )
    inverted: BoolProperty(name="Inverted", default=False, update=_on_mask_update)
    color: FloatVectorProperty(
        name="Mask Color", subtype="COLOR", size=4,
        default=(1.0, 0.82, 0.22, 1.0), min=0.0, max=1.0,
    )

    # Keyframeable mask transform & feather/expansion/opacity (normalized 0..1 space!)
    position: FloatVectorProperty(
        name="Mask Position", size=2, default=(0.5, 0.5),
        soft_min=-0.5, soft_max=1.5,
        update=_on_mask_update,
    )
    size: FloatVectorProperty(
        name="Mask Size", size=2, default=(0.55, 0.55),
        min=0.01, max=4.0, soft_min=0.02, soft_max=1.5,
        update=_on_mask_update,
    )
    rotation: FloatProperty(
        name="Mask Rotation", default=0.0, min=-3600.0, max=3600.0,
        update=_on_mask_update,
    )
    feather: FloatProperty(
        name="Mask Feather", default=0.0, min=0.0, max=0.5, soft_max=0.25,
        update=_on_mask_update,
    )
    expansion: FloatProperty(
        name="Mask Expansion", default=0.0, min=-0.5, max=0.5, soft_min=-0.25, soft_max=0.25,
        update=_on_mask_update,
    )
    opacity: FloatProperty(
        name="Mask Opacity", default=100.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_mask_update,
    )
    roundness: FloatProperty(
        name="Roundness / Inner", default=0.0, min=0.0, max=1.0, subtype="FACTOR",
        update=_on_mask_update,
    )
    sides: IntProperty(
        name="Points / Sides", default=5, min=3, max=16,
        update=_on_mask_update,
    )

    # Animated Freeform Mask Path (JSON vertices + keyframed vertex snapshots + real F-Curve anchor)
    path_json: StringProperty(name="Mask Path Vertices", default="")
    path_keyframes_json: StringProperty(name="Mask Path Keyframes", default="")
    path_key_value: FloatProperty(name="Mask Path", default=0.0, update=_on_mask_update)


class MotionEffectItem(PropertyGroup):
    """Single GPU/shader/compositor effect in a layer's effect stack."""

    uid: StringProperty(name="UID", default="")
    effect_type: EnumProperty(
        name="Effect Type",
        items=EFFECT_ENUM_ITEMS,
        default="GLOW",
        update=_on_effect_update,
    )
    name: StringProperty(name="Name", default="Glow")
    enabled: BoolProperty(name="Enabled", default=True, update=_on_effect_update)
    expanded: BoolProperty(name="Expanded", default=True)

    # Keyframeable universal parameters
    intensity: FloatProperty(
        name="Intensity", default=1.0, min=0.0, max=20.0, soft_max=5.0,
        update=_on_effect_update,
    )
    radius: FloatProperty(
        name="Radius / Size", default=0.02, min=0.0, max=1.0, soft_max=0.25,
        subtype="FACTOR", update=_on_effect_update,
    )
    amount: FloatProperty(
        name="Amount", default=0.5, min=-5.0, max=5.0, soft_min=0.0, soft_max=2.0,
        update=_on_effect_update,
    )
    threshold: FloatProperty(
        name="Threshold", default=0.5, min=0.0, max=2.0, soft_max=1.0,
        update=_on_effect_update,
    )
    angle: FloatProperty(
        name="Angle", default=0.0, min=-360.0, max=360.0,
        update=_on_effect_update,
    )
    scale: FloatProperty(
        name="Scale", default=5.0, min=0.01, max=200.0, soft_max=50.0,
        update=_on_effect_update,
    )
    scale_y: FloatProperty(
        name="Scale Y", default=6.0, min=0.01, max=200.0, soft_max=50.0,
        update=_on_effect_update,
    )
    speed: FloatProperty(
        name="Speed / Evolution", default=1.0, min=0.0, max=20.0,
        update=_on_effect_update,
    )
    softness: FloatProperty(
        name="Softness", default=0.5, min=0.0, max=1.0,
        update=_on_effect_update,
    )
    offset_x: FloatProperty(
        name="Offset / Start X", default=0.02, min=-2.0, max=2.0,
        update=_on_effect_update,
    )
    offset_y: FloatProperty(
        name="Offset / Start Y", default=-0.02, min=-2.0, max=2.0,
        update=_on_effect_update,
    )
    end_x: FloatProperty(
        name="End X", default=0.5, min=-2.0, max=2.0,
        update=_on_effect_update,
    )
    end_y: FloatProperty(
        name="End Y", default=0.0, min=-2.0, max=2.0,
        update=_on_effect_update,
    )
    mix: FloatProperty(
        name="Mix / Wet", default=1.0, min=0.0, max=1.0, subtype="FACTOR",
        update=_on_effect_update,
    )
    mode: EnumProperty(
        name="Mode", items=EFFECT_MODE_ITEMS, default="LINEAR",
        update=_on_effect_update,
    )
    invert: BoolProperty(name="Invert", default=False, update=_on_effect_update)

    color_a: FloatVectorProperty(
        name="Color A", subtype="COLOR", size=4,
        default=(0.12, 0.55, 1.0, 1.0), min=0.0, max=1.0,
        update=_on_effect_update,
    )
    color_b: FloatVectorProperty(
        name="Color B", subtype="COLOR", size=4,
        default=(0.95, 0.20, 0.65, 1.0), min=0.0, max=1.0,
        update=_on_effect_update,
    )
    color_c: FloatVectorProperty(
        name="Color C", subtype="COLOR", size=4,
        default=(1.0, 0.80, 0.15, 1.0), min=0.0, max=1.0,
        update=_on_effect_update,
    )
    color_d: FloatVectorProperty(
        name="Color D", subtype="COLOR", size=4,
        default=(0.10, 0.90, 0.65, 1.0), min=0.0, max=1.0,
        update=_on_effect_update,
    )


class MotionTextAnimator(PropertyGroup):
    """Per-character text animation rig attached to Text layers."""

    enabled: BoolProperty(name="Enable Animator", default=False, update=_on_text_animator_update)
    preset: EnumProperty(
        name="Animator Preset",
        items=TEXT_ANIMATOR_PRESET_ITEMS,
        default="RISE_UP",
        update=_on_text_animator_update,
    )
    ease_type: EnumProperty(
        name="Easing",
        items=EASE_TYPE_ITEMS,
        default="EASE_OUT",
        update=_on_text_animator_update,
    )
    start_frame: IntProperty(name="Start Frame", default=1, update=_on_text_animator_update)
    duration_frames: IntProperty(name="Duration (Frames)", default=30, min=1, max=2000, update=_on_text_animator_update)
    stagger: FloatProperty(name="Character Stagger", default=0.65, min=0.0, max=0.98, subtype="FACTOR", update=_on_text_animator_update)

    range_start: FloatProperty(name="Range Start %", default=0.0, min=0.0, max=100.0, update=_on_text_animator_update)
    range_end: FloatProperty(name="Range End %", default=100.0, min=0.0, max=100.0, update=_on_text_animator_update)
    range_offset: FloatProperty(name="Range Offset %", default=0.0, min=-100.0, max=100.0, update=_on_text_animator_update)

    amplitude: FloatProperty(name="Offset / Strength", default=0.45, min=0.0, max=5.0, update=_on_text_animator_update)
    wave_frequency: FloatProperty(name="Wave Speed", default=0.25, min=0.01, max=5.0, update=_on_text_animator_update)
    tracking: FloatProperty(name="Tracking Amount", default=0.25, min=-1.0, max=3.0, update=_on_text_animator_update)


class MotionLayerItem(PropertyGroup):
    """Represents one compositing / motion graphics layer synced to a Blender scene object."""

    uid: StringProperty(name="UID", default="")
    name: StringProperty(name="Layer Name", default="Layer", update=_on_layer_name_update)
    layer_type: EnumProperty(name="Type", items=LAYER_TYPE_ITEMS, default="SOLID")

    # Backing Blender scene objects
    object_ref: PointerProperty(name="Scene Object", type=bpy.types.Object)
    stroke_object_ref: PointerProperty(name="Stroke Object", type=bpy.types.Object)
    precomp_scene: PointerProperty(
        name="Pre-Comp Scene",
        description="Nested Composition scene instanced by this Pre-Comp layer",
        type=bpy.types.Scene,
    )

    # Timeline Switches
    visible: BoolProperty(name="Visible", default=True, update=_on_layer_visibility_update)
    solo: BoolProperty(name="Solo", default=False, update=_on_layer_visibility_update)
    locked: BoolProperty(name="Locked", default=False, update=_on_layer_visibility_update)
    effects_enabled: BoolProperty(name="Effects Active", default=True, update=_on_layer_material_update)
    is_3d: BoolProperty(
        name="3D Layer",
        description="Step this layer into the 3D scene so real 3D objects occlude it without masks",
        default=False,
        update=_on_layer_3d_toggle,
    )
    label_color: EnumProperty(name="Label", items=LABEL_COLOR_ITEMS, default="CYAN")

    # Compositing & Parenting
    blend_mode: EnumProperty(
        name="Blend Mode",
        items=BLEND_MODE_ITEMS,
        default="NORMAL",
        update=_on_layer_material_update,
    )
    track_matte_type: EnumProperty(
        name="Track Matte",
        items=TRACK_MATTE_ITEMS,
        default="NONE",
        update=_on_layer_material_update,
    )
    track_matte_layer_uid: StringProperty(
        name="Matte Source UID",
        description="Empty or 'ABOVE' uses the layer directly above in the stack",
        default="ABOVE",
        update=_on_layer_material_update,
    )
    parent_object: PointerProperty(
        name="Parent",
        description="Parent this layer to another layer or ANY 3D object in the Blender scene",
        type=bpy.types.Object,
        update=_on_layer_parent_update,
    )

    # Timing (synced to Blender Scene Frame Range)
    in_frame: IntProperty(name="In Frame", default=1, update=_on_layer_visibility_update)
    out_frame: IntProperty(name="Out Frame", default=250, update=_on_layer_visibility_update)

    # Keyframeable Transform (AE-style units: Position X/Y/Z, Scale %, Rotation deg, Opacity %)
    position: FloatVectorProperty(
        name="Position", size=3, default=(0.0, 0.0, 0.0),
        update=_on_layer_transform_update,
    )
    scale: FloatVectorProperty(
        name="Scale %", size=3, default=(100.0, 100.0, 100.0),
        update=_on_layer_transform_update,
    )
    scale_linked: BoolProperty(name="Lock Uniform Scale", default=True)
    rotation: FloatVectorProperty(
        name="Rotation", size=3, default=(0.0, 0.0, 0.0),
        update=_on_layer_transform_update,
    )
    anchor_point: FloatVectorProperty(
        name="Anchor Point", size=3, default=(0.0, 0.0, 0.0),
        update=_on_layer_transform_update,
    )
    opacity: FloatProperty(
        name="Opacity", default=100.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_material_update,
    )

    # --- TEXT Properties (Full Native Blender TextCurve Typography) ---
    text_body: StringProperty(name="Text", default="MOTION LAYERS", update=_on_layer_content_update)
    font_size: FloatProperty(name="Font Size", default=0.85, min=0.02, max=20.0, update=_on_layer_content_update)
    font_path: StringProperty(name="Regular Font", default="", subtype="FILE_PATH", update=_on_layer_content_update)
    font_bold_path: StringProperty(name="Bold Font", default="", subtype="FILE_PATH", update=_on_layer_content_update)
    font_italic_path: StringProperty(name="Italic Font", default="", subtype="FILE_PATH", update=_on_layer_content_update)
    font_bold_italic_path: StringProperty(name="Bold Italic Font", default="", subtype="FILE_PATH", update=_on_layer_content_update)
    text_align_x: EnumProperty(
        name="Horizontal Align",
        items=[
            ("LEFT", "Left", "Align text left"),
            ("CENTER", "Center", "Center text horizontally"),
            ("RIGHT", "Right", "Align text right"),
            ("JUSTIFY", "Justify", "Justify wrapped lines"),
            ("FLUSH", "Flush", "Flush stretch lines"),
        ],
        default="CENTER",
        update=_on_layer_content_update,
    )
    text_align_y: EnumProperty(
        name="Vertical Align",
        items=[
            ("TOP", "Top", "Align text to top"),
            ("TOP_BASELINE", "Top Baseline", "Align to first line baseline"),
            ("CENTER", "Center", "Center text vertically"),
            ("BOTTOM_BASELINE", "Bottom Baseline", "Align to last line baseline"),
            ("BOTTOM", "Bottom", "Align text to bottom"),
        ],
        default="CENTER",
        update=_on_layer_content_update,
    )
    text_bold: BoolProperty(name="Bold", description="Apply Bold typeface (or subtle faux-bold weight if no Bold font is loaded)", default=False, update=_on_layer_content_update)
    text_italic: BoolProperty(name="Italic", description="Apply Italic typeface (or faux-italic slant if no Italic font is loaded)", default=False, update=_on_layer_content_update)
    text_underline: BoolProperty(name="Underline", description="Underline characters using Blender TextCurve formatting", default=False, update=_on_layer_content_update)
    text_all_caps: BoolProperty(name="All Caps", description="Render text in uppercase without altering original text", default=False, update=_on_layer_content_update)
    text_small_caps: BoolProperty(name="Small Caps", description="Render lowercase letters as scaled Small Caps", default=False, update=_on_layer_content_update)
    text_small_caps_scale: FloatProperty(name="Small Caps Scale", default=0.75, min=0.1, max=1.5, update=_on_layer_content_update)
    text_shear: FloatProperty(name="Shear / Slant", default=0.0, min=-1.0, max=1.0, update=_on_layer_content_update)
    letter_spacing: FloatProperty(name="Tracking", default=1.0, min=0.2, max=5.0, update=_on_layer_content_update)
    word_spacing: FloatProperty(name="Word Spacing", default=1.0, min=0.1, max=10.0, update=_on_layer_content_update)
    line_spacing: FloatProperty(name="Line Spacing", default=1.1, min=0.3, max=4.0, update=_on_layer_content_update)
    text_offset: FloatProperty(name="Weight / Offset", description="Expand or thin glyph stroke outlines", default=0.0, min=-0.1, max=0.2, update=_on_layer_content_update)
    text_extrude: FloatProperty(name="3D Extrude", default=0.0, min=0.0, max=1.0, update=_on_layer_content_update)
    text_bevel: FloatProperty(name="Bevel", default=0.0, min=0.0, max=0.1, update=_on_layer_content_update)
    text_bevel_resolution: IntProperty(name="Bevel Resolution", default=2, min=0, max=16, update=_on_layer_content_update)
    text_resolution: IntProperty(name="Curve Resolution", default=12, min=1, max=64, update=_on_layer_content_update)
    text_fill_mode: EnumProperty(
        name="Fill Mode",
        items=[
            ("FULL", "Full (Front & Back)", "Fill both front and back faces"),
            ("FRONT", "Front", "Fill front face only"),
            ("BACK", "Back", "Fill back face only"),
            ("HALF", "Outline / None", "No face fill (extrude/bevel sides only)"),
        ],
        default="FULL",
        update=_on_layer_content_update,
    )
    text_box_width: FloatProperty(name="Text Box Wrap Width", description="Wrap paragraph lines at this width (0 = no wrap)", default=0.0, min=0.0, max=40.0, update=_on_layer_content_update)
    text_color: FloatVectorProperty(
        name="Text Color", subtype="COLOR", size=4, default=(1.0, 1.0, 1.0, 1.0),
        min=0.0, max=1.0, update=_on_layer_material_update,
    )
    text_animator: PointerProperty(type=MotionTextAnimator)

    # --- SHAPE Properties ---
    shape_kind: EnumProperty(name="Shape", items=SHAPE_KIND_ITEMS, default="ROUNDED_RECT", update=_on_layer_content_update)
    shape_width: FloatProperty(name="Width", default=2.4, min=0.05, max=40.0, update=_on_layer_content_update)
    shape_height: FloatProperty(name="Height", default=1.2, min=0.05, max=40.0, update=_on_layer_content_update)
    corner_radius: FloatProperty(name="Corner Radius", default=0.2, min=0.0, max=5.0, update=_on_layer_content_update)
    polygon_sides: IntProperty(name="Sides / Points", default=6, min=3, max=64, update=_on_layer_content_update)
    star_inner_ratio: FloatProperty(name="Inner Ratio", default=0.45, min=0.1, max=0.95, update=_on_layer_content_update)
    fill_enabled: BoolProperty(name="Fill", default=True, update=_on_layer_content_update)
    fill_color: FloatVectorProperty(
        name="Fill Color", subtype="COLOR", size=4, default=(0.20, 0.52, 0.96, 1.0),
        min=0.0, max=1.0, update=_on_layer_material_update,
    )
    stroke_enabled: BoolProperty(name="Stroke", default=True, update=_on_layer_content_update)
    stroke_color: FloatVectorProperty(
        name="Stroke Color", subtype="COLOR", size=4, default=(1.0, 1.0, 1.0, 1.0),
        min=0.0, max=1.0, update=_on_layer_material_update,
    )
    stroke_width: FloatProperty(name="Stroke Width", default=0.04, min=0.002, max=1.0, update=_on_layer_content_update)
    trim_start: FloatProperty(
        name="Trim Start %", default=0.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_content_update,
    )
    trim_end: FloatProperty(
        name="Trim End %", default=100.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_content_update,
    )
    trim_offset: FloatProperty(
        name="Trim Offset", default=0.0, min=-360.0, max=360.0,
        update=_on_layer_content_update,
    )

    # --- SOLID Properties ---
    solid_width: FloatProperty(name="Width", default=1920.0, min=16.0, max=16384.0, update=_on_layer_content_update)
    solid_height: FloatProperty(name="Height", default=1080.0, min=16.0, max=16384.0, update=_on_layer_content_update)
    solid_color: FloatVectorProperty(
        name="Solid Color", subtype="COLOR", size=4, default=(0.08, 0.10, 0.16, 1.0),
        min=0.0, max=1.0, update=_on_layer_material_update,
    )

    # --- IMAGE / VIDEO Properties ---
    media_path: StringProperty(name="Media File", default="", subtype="FILE_PATH", update=_on_layer_content_update)
    image_ref: PointerProperty(name="Image Data", type=bpy.types.Image, update=_on_layer_material_update)
    video_loop: BoolProperty(name="Loop Video", default=True, update=_on_layer_material_update)
    video_start_frame: IntProperty(name="Start Frame", default=1, update=_on_layer_material_update)

    # --- SVG Vector Logo Properties ---
    svg_extrude: FloatProperty(name="3D Extrude", description="Extrude depth for 3D vector logos", default=0.0, min=0.0, max=2.0, update=_on_layer_content_update)
    svg_bevel: FloatProperty(name="Bevel", description="Bevel depth for 3D vector logos", default=0.0, min=0.0, max=0.2, update=_on_layer_content_update)
    svg_use_color_override: BoolProperty(name="Override Color", description="Tint the entire vector logo with Solid Color instead of original SVG colors", default=False, update=_on_layer_material_update)

    # --- GREASE PENCIL / PAINT & WRITE-ON Properties ---
    gp_strokes_json: StringProperty(name="Paint Strokes Data", default="")
    gp_write_on_start: FloatProperty(
        name="Write-On Start %",
        description="Start percentage for After Effects-style Write-On stroke reveal",
        default=0.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_content_update,
    )
    gp_write_on_end: FloatProperty(
        name="Write-On End %",
        description="End percentage for After Effects-style Write-On stroke reveal (keyframe 0% -> 100%)",
        default=100.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_content_update,
    )
    gp_write_on_offset: FloatProperty(
        name="Write-On Offset %",
        description="Phase offset along the paint stroke path",
        default=0.0, min=0.0, max=100.0, subtype="PERCENTAGE",
        update=_on_layer_content_update,
    )
    gp_write_on_mode: EnumProperty(
        name="Write-On Mode",
        items=[
            ("SEQUENTIAL", "Sequential", "Reveal strokes one after another in the order painted"),
            ("SIMULTANEOUS", "Simultaneous", "Reveal all strokes at the same time"),
        ],
        default="SEQUENTIAL",
        update=_on_layer_content_update,
    )
    gp_stroke_scale: FloatProperty(
        name="Stroke Width Scale",
        description="Global thickness multiplier for all strokes on this Paint layer",
        default=1.0, min=0.1, max=5.0,
        update=_on_layer_content_update,
    )
    gp_use_color_override: BoolProperty(
        name="Override Stroke Color",
        description="Tint all paint strokes with this layer's Color swatch",
        default=False,
        update=_on_layer_material_update,
    )
    gp_mask_feather: FloatProperty(
        name="Mask Feather",
        description="Soft edge feathering when this Grease Pencil layer is used as a Track Matte / Mask",
        default=0.02, min=0.0, max=0.5,
        update=_on_layer_content_update,
    )

    # --- REFLECTIVE FLOOR Properties ---
    floor_size: FloatProperty(name="Floor Size", default=24.0, min=1.0, max=200.0, update=_on_layer_content_update)
    floor_color: FloatVectorProperty(
        name="Base Tint", subtype="COLOR", size=4, default=(0.03, 0.035, 0.05, 1.0),
        min=0.0, max=1.0, update=_on_layer_material_update,
    )
    floor_roughness: FloatProperty(name="Roughness", default=0.08, min=0.0, max=1.0, update=_on_layer_material_update)
    floor_gloss_blur: FloatProperty(name="Gloss Blur", default=0.15, min=0.0, max=1.0, update=_on_layer_material_update)
    floor_streaks: FloatProperty(name="Reflection Streaks", default=0.35, min=0.0, max=1.0, update=_on_layer_material_update)
    floor_falloff: FloatProperty(name="Radial Falloff", default=0.65, min=0.0, max=1.0, update=_on_layer_material_update)
    floor_breakup_scale: FloatProperty(name="Breakup Scale", default=8.0, min=0.5, max=100.0, update=_on_layer_material_update)
    floor_breakup_strength: FloatProperty(name="Breakup Map", default=0.25, min=0.0, max=1.0, update=_on_layer_material_update)
    floor_reflectivity: FloatProperty(name="Reflectivity", default=0.92, min=0.0, max=1.0, update=_on_layer_material_update)

    # --- Effects Stack ---
    effects: CollectionProperty(type=MotionEffectItem)
    active_effect_index: IntProperty(name="Active Effect", default=0)

    # --- Animated Masks Stack ---
    masks: CollectionProperty(type=MotionMaskItem)
    active_mask_index: IntProperty(name="Active Mask", default=0)

    # --- Timeline Twirl-Down State (AE P/S/R/T/A/M/U shortcuts) ---
    expanded: BoolProperty(name="Expanded", default=False)
    show_anchor: BoolProperty(name="Show Anchor", default=False)
    show_position: BoolProperty(name="Show Position", default=True)
    show_scale: BoolProperty(name="Show Scale", default=False)
    show_rotation: BoolProperty(name="Show Rotation", default=False)
    show_opacity: BoolProperty(name="Show Opacity", default=False)
    show_effects: BoolProperty(name="Show Effects", default=False)
    show_masks: BoolProperty(name="Show Masks (M)", default=False)
    show_trim: BoolProperty(name="Show Trim", default=False)
    show_write_on: BoolProperty(name="Show Write-On", default=False)
    show_animated_only: BoolProperty(name="Show Animated Only (U)", default=False)


class MotionRenderQueueItem(PropertyGroup):
    """Single queued Composition render job in the After Effects-style Render Queue."""

    uid: StringProperty(name="UID", default="")
    enabled: BoolProperty(name="Render", default=True)
    comp_name: StringProperty(name="Composition", default="")
    output_format: EnumProperty(name="Output Module", items=EXPORT_FORMAT_ITEMS, default="BLENDER")
    output_path: StringProperty(name="Output Path", default="//renders/Comp", subtype="FILE_PATH")
    transparent: BoolProperty(name="Transparent Background", default=False)
    use_work_area: BoolProperty(name="Work Area Only", default=False)
    render_scale: IntProperty(name="Resolution %", default=100, min=10, max=200, subtype="PERCENTAGE")
    render_engine_override: EnumProperty(
        name="Render Engine",
        items=[
            ("SCENE", "Scene Engine", "Use the Composition's active Blender Render Engine"),
            ("EEVEE", "EEVEE", "Fast GPU real-time EEVEE renderer"),
            ("CYCLES", "Cycles", "Path-traced Cycles renderer"),
            ("WORKBENCH", "Workbench", "Fast viewport preview renderer"),
        ],
        default="SCENE",
    )
    status: EnumProperty(
        name="Status",
        items=[
            ("QUEUED", "Queued", "Ready to render"),
            ("RENDERING", "Rendering", "Currently rendering"),
            ("DONE", "Done", "Render finished successfully"),
            ("ERROR", "Error", "Render encountered an error"),
        ],
        default="QUEUED",
    )
    status_message: StringProperty(name="Status Message", default="")


class MotionStudioSceneSettings(PropertyGroup):
    """Scene-level state for the MotionLayers composition."""

    is_studio_mode: BoolProperty(name="Motion Studio Active", default=False)
    is_comp: BoolProperty(name="Is Composition", default=False)
    previous_workspace_name: StringProperty(name="Previous Workspace", default="Layout")

    layers: CollectionProperty(type=MotionLayerItem)
    active_layer_index: IntProperty(name="Active Layer", default=0)

    comp_camera: PointerProperty(name="Composition Camera", type=bpy.types.Object)
    comp_collection: PointerProperty(name="Composition Collection", type=bpy.types.Collection)
    rig_2d_object: PointerProperty(name="Composition 2D Rig", type=bpy.types.Object)
    comp_plane_distance: FloatProperty(
        name="2D Plane Distance", default=5.0, min=0.5, max=100.0,
        description="Distance in front of camera where 2D layers live",
    )

    # Custom GPU Timeline & Viewer HUD State
    show_viewer_hud: BoolProperty(name="Viewer Handles & Bounds", default=True)
    show_timeline_overlay: BoolProperty(name="Interactive Layer Timeline", default=True)
    show_safe_guides: BoolProperty(name="Title/Action Safe Guides", default=False)
    time_display_frames: BoolProperty(
        name="Show Frames",
        description="Ctrl+Click the timecode to toggle between SMPTE Timecode and Frame Numbers",
        default=False,
    )
    timeline_height_ratio: FloatProperty(name="Timeline Height", default=0.36, min=0.18, max=0.65)
    timeline_zoom: FloatProperty(name="Timeline Zoom", default=1.0, min=0.2, max=10.0)
    timeline_scroll_x: FloatProperty(name="Timeline Pan", default=0.0)
    timeline_scroll_y: FloatProperty(name="Timeline Scroll Y", default=0.0, min=0.0)

    # Full After Effects Studio Chrome State
    active_tool: EnumProperty(
        name="Active Tool",
        items=[
            ("SELECT", "Selection (V)", "Select and transform layers in the Viewer"),
            ("HAND", "Hand (H)", "Pan the Composition Viewer"),
            ("ZOOM", "Zoom (Z)", "AE 2025 Scrubby Zoom: drag right/left toward cursor (click in, Alt+Click out)"),
            ("ROTATE", "Rotation (W)", "Drag in Viewer to rotate the active layer"),
            ("ANCHOR", "Pan Behind / Anchor (Y)", "Reposition the Anchor Point without moving the layer"),
            ("SHAPE", "Shape (Q)", "Create vector Shape layers"),
            ("MASK", "Mask / Pen (G)", "Draw and edit animated layer masks directly in the Viewer"),
            ("TEXT", "Type (Ctrl+T)", "Create or edit live Text layers"),
            ("BRUSH", "Brush / Paint (B)", "Paint Grease Pencil strokes & Write-On animations in the Viewer"),
            ("ERASER", "Eraser (Ctrl+B)", "Erase Grease Pencil paint strokes in the Viewer"),
        ],
        default="SELECT",
    )

    # Global After Effects Paint / Grease Pencil Brush Settings
    gp_brush_size: FloatProperty(
        name="Brush Size",
        description="Brush radius in composition units for Grease Pencil painting",
        default=0.10, min=0.01, max=2.0,
    )
    gp_eraser_size: FloatProperty(
        name="Eraser Size",
        description="Eraser radius in composition units",
        default=0.28, min=0.02, max=3.0,
    )
    gp_brush_color: FloatVectorProperty(
        name="Brush Color", subtype="COLOR", size=4,
        default=(1.0, 0.35, 0.20, 1.0), min=0.0, max=1.0,
    )
    gp_brush_opacity: FloatProperty(
        name="Brush Opacity",
        description="Paint stroke opacity (0-100%)",
        default=100.0, min=1.0, max=100.0, subtype="PERCENTAGE",
    )
    gp_brush_smoothing: IntProperty(
        name="Brush Smoothing",
        description="Stroke smoothing iterations",
        default=2, min=0, max=6,
    )
    gp_brush_softness: FloatProperty(
        name="Brush Softness",
        description="Brush edge softness / feathering (0% = hard marker, 100% = soft airbrush)",
        default=0.0, min=0.0, max=100.0, subtype="PERCENTAGE",
    )
    gp_brush_taper: FloatProperty(
        name="Brush Taper",
        description="Taper stroke thickness toward start & end tips (0% = uniform, 100% = calligraphic points)",
        default=0.0, min=0.0, max=100.0, subtype="PERCENTAGE",
    )
    active_workspace: EnumProperty(
        name="AE Workspace",
        items=[
            ("DEFAULT", "Default", "Balanced After Effects workspace"),
            ("EFFECTS", "Effects", "Focus on Effect Controls & Effects & Presets"),
            ("ANIMATION", "Animation", "Expanded Timeline & Preview controls"),
            ("TEXT", "Text", "Character, Align & Typography workspace"),
        ],
        default="DEFAULT",
    )
    left_dock_tab: EnumProperty(
        name="Left Dock Tab",
        items=[
            ("EXAMPLES", "Project", "Project Bin, Compositions & Export"),
            ("EFFECTS", "Effect Controls", "Effect stack for active layer"),
            ("PROPERTIES", "Properties", "Transform, Typography, Shape & Floor controls"),
        ],
        default="EFFECTS",
    )
    right_dock_tab: EnumProperty(
        name="Right Dock Tab",
        items=[
            ("EFFECTS_PRESETS", "Effects & Presets", "30 searchable GPU effects & 16 animation presets"),
            ("ANIM_PRESETS", "Anim Presets", "16 one-click animation presets"),
        ],
        default="EFFECTS_PRESETS",
    )
    right_mid_tab: EnumProperty(
        name="Right Middle Tab",
        items=[
            ("PROPERTIES", "Properties", "Active layer Transform & content properties"),
            ("ALIGN", "Align", "Align layer to Composition edges & center"),
            ("CHAR", "Character", "Typography controls for Text layers"),
            ("INFO", "Info", "Live layer & composition readout"),
        ],
        default="PROPERTIES",
    )
    show_timeline_modes: BoolProperty(
        name="Show Timeline Modes",
        description="Toggle Switches vs Modes columns in the Timeline",
        default=True,
    )
    left_dock_width: IntProperty(name="Left Panel Width", default=460, min=220, max=640)
    right_dock_width: IntProperty(name="Right Panel Width", default=278, min=210, max=480)
    show_left_dock: BoolProperty(name="Show Left Panel", default=True)
    show_right_dock: BoolProperty(name="Show Right Panel", default=True)
    viewer_orbit_mode: BoolProperty(name="3D Orbit Preview", default=False)
    show_transparency_grid: BoolProperty(name="Transparency Grid", default=False)

    # Right Dock Collapsible After Effects Panel Stack
    right_panel_info_open: BoolProperty(name="Info Panel", default=False)
    right_panel_preview_open: BoolProperty(name="Preview Panel", default=True)
    right_panel_align_open: BoolProperty(name="Align Panel", default=False)
    right_panel_char_open: BoolProperty(name="Character Panel", default=False)
    right_panel_fx_open: BoolProperty(name="Effects & Presets Panel", default=True)

    # Search Filters
    effect_search: StringProperty(name="Search Effects", default="")
    preset_search: StringProperty(name="Search Presets", default="")

    # Project Color Depth (After Effects 8 / 16 / 32 bpc)
    color_depth_bpc: EnumProperty(
        name="Color Depth (bpc)",
        description="Project color bit depth synced to Blender render output color_depth and compositor precision (Alt+Click in Project footer to cycle)",
        items=COLOR_DEPTH_BPC_ITEMS,
        default="8",
        update=_on_color_depth_update,
    )

    # After Effects-style RAM Preview Cache Settings
    ram_cache_limit_mb: IntProperty(
        name="RAM Cache Limit (MB)",
        description="Maximum memory budget for cached RAM Preview frames (oldest frames evict automatically)",
        default=512,
        min=64,
        max=8192,
    )
    ram_cache_use_on_scrub: BoolProperty(
        name="Display Cached Frames When Scrubbing",
        description="Display cached GPU frames instantaneously when scrubbing through cached timeline regions",
        default=True,
    )

    # Export & Render Queue Settings
    export_format: EnumProperty(name="Format", items=EXPORT_FORMAT_ITEMS, default="BLENDER")
    export_path: StringProperty(name="Output Path", default="//motion_render", subtype="FILE_PATH")
    export_transparent: BoolProperty(name="Transparent Background", default=False)
    export_fps: IntProperty(name="Frame Rate", default=30, min=1, max=120)

    timeline_view_mode: EnumProperty(
        name="Timeline View Mode",
        items=[
            ("TIMELINE", "Timeline", "Composition Layer Timeline"),
            ("RENDER_QUEUE", "Render Queue", "After Effects-style Render Queue (Ctrl+M)"),
        ],
        default="TIMELINE",
    )
    render_queue: CollectionProperty(type=MotionRenderQueueItem)
    active_render_queue_index: IntProperty(name="Active Render Queue Item", default=0)

    # Dynamic After Effects Dockable Panel Layout Tree (JSON)
    panel_layout_json: StringProperty(name="Panel Layout", default="")

    # After Effects Project Panel Folder & Bin Tree (JSON)
    project_tree_json: StringProperty(name="Project Folder Tree", default="")

    # Template Settings
    template_name: StringProperty(name="Template Name", default="My Motion Template")
    template_folder: StringProperty(name="Custom Template Folder", default="", subtype="DIR_PATH")


CLASSES = (
    MotionMaskItem,
    MotionEffectItem,
    MotionTextAnimator,
    MotionLayerItem,
    MotionRenderQueueItem,
    MotionStudioSceneSettings,
)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
        bpy.utils.register_class(cls)
    bpy.types.Scene.motion_layers = PointerProperty(type=MotionStudioSceneSettings)


def unregister():
    if hasattr(bpy.types.Scene, "motion_layers"):
        del bpy.types.Scene.motion_layers
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
