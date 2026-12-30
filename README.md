# MotionLayers — After Effects-Style 2D/3D Motion Graphics Studio for Blender (2026.12.30)

**MotionLayers** turns Blender (**4.2 LTS through 5.3+**) into an After Effects-style 2D/3D motion graphics studio with real 3D occlusion, Multi-Compositions & nested Pre-Comps, an authentic AE Workspace UI (Project, Effect Controls, Properties, Viewer, Timeline, Info, Preview, Align, Character, Effects & Presets), **71 GPU shader, geometry, and Blender Real-Time Compositor effects** (including the 1970s/80s **Scanimate** analog video synthesizer), **Grease Pencil Paint & Write-On** layers with soft/tapered brushes and Track Matte masking, AE 2025-style smooth cursor-centered & Scrubby viewport zooming, RAM Preview caching, animated Bezier/polygon masks, native **SVG Vector Logo** import, and `.aep` / `.aet` / `.aepx` / `.jsx` project interoperability.

## Screenshots

### Motion Studio Workspace (Default Layout)
![MotionLayers Default Workspace](docs/studio_workspace.png)
*Redesigned AE CC top tools bar with grouped borderless icons, context-sensitive Tool Options Bar, and `GPU FX` toggle, Project bin tree, Composition Viewer with safe guides & live RAM Preview FPS readout, Character & Blender Text controls, and GPU Layer Timeline with dual range sliders and green RAM cache bar.*

### Blender Real-Time GPU Compositor Effects & Animated Masks
![MotionLayers Effects & GPU Compositor](docs/effects_compositor.png)
*All 24 native Blender Real-Time GPU Compositor effects in Effects & Presets, stacked Effect Controls on a stack-isolated Adjustment Layer, and keyframeable `Mask Path` (`Key 4 pts`) in the Timeline.*

### Timeline Box Select, Multi-Keyframe Editing & Animation Workspace
![MotionLayers Timeline Box Select](docs/timeline_box_select.png)
*Marquee Box Select across multiple properties and layers (`Shift` to add, drag to move together, `F9` Easy Ease, `Delete` to remove).*

## Installation

1. Download `motion_layers-2026.12.30.zip`.
2. In Blender (**4.2 LTS – 5.x**): **Edit → Preferences → Get Extensions** → click the top-right dropdown arrow (`v`) → **Install from Disk...** → select `motion_layers-2026.12.30.zip`.
3. Enable **MotionLayers Studio**.
4. Click **Motion Studio** in Blender's top bar to enter the After Effects-style workspace (click **Blender** anytime to return).

## Key Features

### Authentic After Effects Interface & High-Performance GPU UI
- **Native Blender Top Bar Integration**: `Composition | Layer | Effect | Animation | Studio` menus plus File/Edit/Render/Window/Help hooks and a single `Blender | Motion Studio` mode switcher integrated directly into Blender's top bar.
- **Context-Sensitive AE Top Tools Bar**: Flat dark AE CC chrome with borderless grouped tool icons (`Select V · Hand H · Zoom Z` | `Rotate W · Pan Behind Y` | `Shape Q · Pen G · Type T · Brush B · Eraser`), a compact `+ New ▾` dropdown, a live **Context-Sensitive Tool Options Bar** (displaying Brush presets/size/softness/opacity/taper/smoothing, Eraser actions, Text styles, Shape fill/stroke/corner radius, or Mask feather/mode for the currently active tool), a 1-click **`GPU FX`** toggle for Blender's Real-Time Viewport Compositor, and Workspace Switcher tabs (`Default | Effects | Animation | Text`).
- **AE 2025 Smooth & Scrubby Viewport Zooming**: Continuous multiplicative scroll-wheel zooming centered directly on the cursor (`Shift+Wheel` for fine zoom), **Scrubby Zoom** with the Zoom Tool (`Z`) or `Ctrl+Alt+Drag` from any tool (drag right/up to zoom in smoothly, left/down to zoom out, pinned to the exact click point with an anchor reticle and live `%` HUD pill), plus a live continuous magnification `%` readout in the Viewer bar.
- **Dockable AE Panels**: Left Dock (`Project | Effect Controls | Properties`), Right Dock (`Info | Preview | Align | Character | Effects & Presets`), Bottom Dock (`Timeline | Render Queue`), and Center Composition Viewer with camera-locked Safe Guides, 8 resize handles, Null object gizmos, and live AE-style FPS Indicator.
- **Batched GPU UI Rendering**: Painter-order `SMOOTH_COLOR` 2D draw batching, cached built-in GPU shaders & text measurements, and smart idle `MOUSEMOVE` redraw throttling keep the UI responsive at high frame rates.
- **RAM Preview Caching (`Numpad 0`)**: Real-time frame caching with an AE-style green cache bar on the Timeline, automatic invalidation on edits, and live FPS readout (`realtime` / `not realtime`).

### Timeline Editing, Dual Range Sliders, Box Select & Universal Delete
- **Two Distinct AE-Style Range Sliders**: Dedicated **Comp Frame Range** slider on top (14px teal start / amber end caps to resize `frame_start`..`frame_end`), **Time Ruler** in the middle for CTI scrubbing, and **Active Preview / Work Area** slider underneath with classic AE blue start/end brackets and a draggable middle bar to slide the preview window cleanly.
- **Right-Click Add Layer & Multi-Layer Box Select**: Right-click anywhere in the Timeline to create a new layer (`Text`, `Shape`, `Solid`, `Paint / Grease Pencil`, `Null`, `Adjustment`, `SVG`, etc.). Click-drag in empty Timeline track space to marquee box-select **both keyframes and multiple layers** (`Shift` to add/toggle) — move selected keyframes or layers together, press **`F9`** for Easy Ease, or **`Delete`** to remove them.
- **Universal Delete (`Delete` / `Backspace`)**: Removes whatever is currently selected in priority order: selected keyframes → selected layers → selected mask → selected effect → active layer → selected custom Project folder.
- **Direct Scrubbing & Inline Numeric Editing**: Click or drag in the Time Ruler or CTI line to scrub (`Ctrl+Click` the blue Timecode to toggle SMPTE Timecode ↔ Frame Numbers); scrub or click-to-type any property value (`Tab` cycles X → Y → Z).

### Grease Pencil Paint, Soft/Tapered Brushes, Write-On & Masking (`B`)
- **Freehand Painting & Erasing in the Viewer**: Paint directly in the Composition Viewer with the **Brush (`B`)** and **Eraser** tools (press **`[`** / **`]`** to resize live).
- **Continuous Softness, Taper, Smoothing & Presets**: Built-in **Marker**, **Airbrush**, **Calligraphy**, and **Chalk** presets, smooth continuous feathered brush edges (`Brush Softness` 0–100%), calligraphic tip tapering (`Brush Taper` 0–100%), stroke smoothing, per-layer **Color Override**, and a live concentric softness brush cursor.
- **Write-On Animation & Track Matte Masking**: Animate strokes sequentially or simultaneously (`Write-On Start / End / Offset` with 1-click **Animate Write-On 0% → 100%**), or click **Use as Alpha / Inverted Mask** to turn any painted layer (including animated Write-On reveals) into a feathered Track Matte for the layer below.

### Animated Masks & Pen Tool (`G`)
- **Click-by-Click Pen Tool (`G`)**: Click points directly in the Viewer to draw custom freeform mask paths with a live rubber-band preview, green close ring on the first vertex, `Enter`/Right-Click to close, `Backspace` to undo the last vertex, and `Esc` to cancel (`Shift+Drag` for Ellipse, `Ctrl+Drag` for Rectangle).
- **Keyframeable Mask Points (`M`)**: Every mask exposes **`Mask Path`** in the Timeline. Click its stopwatch (or `Key Path` / `Key N pts`) to keyframe vertices (automatically converting parametric shapes to editable vertex paths), then scrub to another frame and drag any vertex live in the Viewer to morph and auto-keyframe the path.

### 71 GPU Shader, Geometry & Blender Real-Time Compositor Effects
- **Compositor (GPU) — 24 Native Blender Real-Time Compositor Effects** *(usable on stack-isolated Adjustment Layers that affect only layers below them, or on any regular layer, running live on GPU in the 3D Viewport)*:
  - *Glare & Optics*: Glare / Streaks, Fog Glow / Bloom, Lens Ghosts / Flare, Lens Distortion & Dispersion, Sun Beams / God Rays.
  - *Blur & Filter*: Bokeh Blur, Bilateral Blur, Defocus / Lens Blur, Kuwahara Painterly, Dilate / Erode, Despeckle, Anti-Aliasing (SMAA), Edge Detect / Sobel, Emboss / Relief, Denoise.
  - *Color & Tone*: Color Balance 3-Way (Lift / Gamma / Gain), Tone Map HDR, Color Correction (Master Saturation / Contrast / Gamma / Gain), Black & White.
  - *Keying & Transform*: Chroma Key / Green Screen, Luminance Key, Color Spill Suppress, Flip / Mirror, Transform / Pan & Zoom.
- **Generate (8)**: Gradient Ramp (Linear & Radial with start/end controls), 4-Color Gradient, Fill Color, Grid (independent X/Y scale & line width up to 1.0), Checkerboard, Circle, Fractal Noise, Fractal Plasma.
- **Transition (4)**: Linear Wipe, Radial Wipe, Venetian Blinds, Iris Wipe.
- **Glow & Stylize (10)**: Glow, Neon Glow, Drop Shadow, Outer Glow / Edge Rim, CC Light Sweep, Roughen Edges, Find Edges, Posterize, Threshold, Mosaic / Pixelate.
- **Blur & Sharpen (4)**: Gaussian Blur, Directional Blur, Radial Zoom Blur, Unsharp Mask / Sharpen.
- **Color Correction (9)**: Brightness & Contrast, Hue / Saturation, Exposure & Gamma, Levels, Vibrance, Photo Filter, Tint (Duotone), Tritone, Invert.
- **Distort & Glitch (6)**: RGB Split (Chromatic), Digital Glitch, Turbulent Displace, Wave Warp, Mirror, Twirl.
- **Keying & Matte (2)**: Extract (Luma Key), Simple Choker.
- **Film & Finish (4)**: Film Grain, Vignette, CRT Scanlines, **Scanimate (Analog Synth)** *(1970s/80s CRT analog video synthesizer with H-Beam Wave, V-Beam Fold, Beam Twist, Oscillator Speed, CRT Scanlines, Phosphor Bloom, and Phosphor Tint Colorizer — works on both individual layers and Adjustment Layers)*.

### Layers, Typography, Vector Logos, Compositions & After Effects File Support
- **All 11 Layer Types**: Text (double-click directly in the Viewer for live on-canvas editing, full Blender font picker, Bold/Italic/Small Caps/Align/Tracking/Line Spacing controls + 10 per-character Text Animators), Shape (8 Bezier vector primitives with Fill, Stroke, Rounded Rectangle corner radius & animated Stroke Trim), **Paint / Grease Pencil** (freehand brush/eraser, Write-On animation & Track Matte masking), **Vector (SVG)** (native `.svg` logo import as crisp resolution-independent Blender 2D/3D Curves with original colors, compound holes, strokes, optional **Import Shapes as Separate Layers**, **3D Extrude & Bevel**, and **Color Override**), Solid, Image, Video, Null (with interactive Viewer gizmo), Adjustment Layer (stack-isolated via Z-depth gating so layers above are unaffected), Reflective Floor, and Pre-Comp.
- **One-Click 3D Occlusion (`3D` Switch) & Parenting**: Toggle any 2D layer into 3D space while preserving visual placement so 3D geometry naturally occludes motion graphics, or parent layers directly to any 3D object or Null.
- **14 Blend Modes & Track Mattes**: Normal, Multiply, Screen, Add, Overlay, Soft Light, Hard Light, Darken, Lighten, Color Dodge, Color Burn, Difference, Exclusion, Color — plus Alpha / Alpha Inverted / Luma / Luma Inverted track mattes.
- **Multi-Compositions & Nested Pre-Comps**: Create compositions (`Ctrl+N`), switch Comp tabs in the Viewer or Project panel, nest Comps (`+Use`), and Pre-Compose (`Ctrl+Shift+C`) with live Blender Collection Instancing. Double-click any `PRECOMP` layer to step inside it.
- **Native After Effects Import & Export (`.aep` / `.aet` / `.aepx` / `.jsx`)**: Import binary `.aep`/`.aet` and XML `.aepx` projects via **File → Import → Adobe After Effects Project**, and export compositions via **File → Export → Adobe After Effects Project** (`.aepx` XML, `.aep` binary, or `.jsx` ExtendScript).

## Key Shortcuts
| Shortcut | Action |
|---|---|
| `V` / `H` / `Z` / `W` / `Y` | Select / Hand / Scrubby Zoom / Rotate / Pan Behind (Anchor) |
| `Q` / `G` / `Ctrl+T` / `B` | Shape Tool / Pen (Mask) Tool / Type Tool / Brush (Paint) Tool |
| `[` / `]` (with Brush or Eraser) | Shrink / Grow Brush or Eraser Size live |
| `P` / `S` / `R` / `T` / `A` / `M` / `E` / `F` / `U` | Reveal Position / Scale / Rotation / Opacity / Anchor / Masks / Effects / Mask Feather / Animated (`Shift` adds) |
| `Alt+P` / `Alt+S` / `Alt+R` / `Alt+T` / `Alt+A` | Insert or toggle keyframe at CTI (and reveal property) |
| `F9` | Easy Ease selected keyframes (or active layer keyframes) |
| `Delete` / `Backspace` / `X` | Universal Delete (selected keyframes → selected layers → mask → effect → active layer → folder) |
| `Up` / `Down` · `Ctrl+[` / `Ctrl+]` | Select Prev/Next Layer · Move Layer Down/Up (`Ctrl+Shift+[/]` Bottom/Top) |
| `I` / `O` · `J` / `K` | Jump to Layer In/Out · Jump Prev/Next Keyframe |
| `Page Up` / `Page Down` · `Left` / `Right` | Step -1 / +1 Frame (`Shift` steps ±10 frames) |
| `Ctrl+Home` / `Ctrl+Alt+Home` | Center Layer in Comp / Center Anchor Point |
| `~` · `=` / `-` · `,` / `.` / `/` | Toggle Tall Timeline · Zoom Timeline In/Out · Zoom Viewer Out/In/Fit |
| `Numpad 0` / `Space` | RAM Preview Cache & Playback / Live Playback |
| `Ctrl+N` / `Ctrl+K` / `Ctrl+M` | New Comp / Comp Settings / Add to Render Queue |
| `Ctrl+Y` / `Ctrl+Alt+Y` | New Solid / New Adjustment Layer |
| `Ctrl+Shift+C` / `Ctrl+Shift+D` | Pre-Compose / Split Layer at CTI |
| `[` / `]` · `Alt+[` / `Alt+]` · `B` / `N` | Move Layer In/Out · Trim Layer In/Out · Work Area Start/End |
