#!/usr/bin/env python3
"""Generate a runway-perspective logo as SVG + PNG.

The source design is a flat runway footprint containing two edge rectangles and
N latent threshold/piano-key rectangles. Selected keys can be disabled. The
whole plane is then rotated away from the viewer around its bottom horizontal
edge and projected with a pinhole camera.

All SVG output remains vector: each source rectangle becomes a projected
quadrilateral (<polygon>).

Example matching the supplied layout with the agreed perspective controls:
    python runway_logo.py 1920 8192 64 128 1024 10 512 1,5,6,10 80 70 \
        --key-gap 48

The last two positional parameters are plane rotation and vertical field of
view (FoV), both in degrees. Camera distance is derived internally from FoV
using a fixed graphic-design convention, so it is not a user-facing control.

Positional arguments are deliberately compact so parameter sweeps are easy.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

try:
    import cairosvg
except ImportError:  # pragma: no cover - optional until PNG export
    cairosvg = None


@dataclass(frozen=True)
class Pt:
    x: float
    y: float


def fmt_num(value: float, digits: int = 6) -> str:
    """Compact numeric formatting for filenames and SVG coordinates."""
    if abs(value - round(value)) < 10 ** (-(digits - 1)):
        return str(int(round(value)))
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def parse_disabled(text: str, key_count: int) -> tuple[int, ...]:
    """Parse 1-based disabled-key indices."""
    text = text.strip()
    if text in {"", "-", "none", "None"}:
        return ()
    try:
        vals = tuple(sorted(set(int(p.strip()) for p in text.split(",") if p.strip())))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "disabled keys must be comma-separated 1-based integers, e.g. 1,5,6,10"
        ) from exc
    bad = [v for v in vals if not 1 <= v <= key_count]
    if bad:
        raise argparse.ArgumentTypeError(
            f"disabled key indices must be between 1 and {key_count}; got {bad}"
        )
    return vals


def camera_distance_from_fov(height: float, fov_deg: float) -> float:
    """Return the fixed internal camera distance implied by vertical FoV.

    Graphic-design convention:
      * Treat the unrotated footprint height as the reference image-plane height.
      * Choose camera distance D so that that reference height subtends fov_deg:

            D = (height / 2) / tan(fov / 2)

    With the existing hinge-based projection, angle=0 remains an exact identity
    transform for every FoV. Once the plane tilts away, FoV controls convergence:
    wider FoV -> smaller D -> stronger perspective.
    """
    if not 0 < fov_deg < 180:
        raise ValueError("fov must be > 0 and < 180 degrees")
    return (height / 2.0) / math.tan(math.radians(fov_deg) / 2.0)


def project_point(
    x: float,
    y: float,
    *,
    width: float,
    height: float,
    angle_deg: float,
    camera_distance: float,
) -> Pt:
    """Project one point from the flat runway plane into screen coordinates.

    Coordinate model:
      * Original x increases left -> right.
      * Original y increases top -> bottom.
      * The bottom edge (y=height) is the rotation hinge / near edge.
      * The runway rotates away from the viewer by angle_deg about the x-axis.
      * camera_distance is the derived pinhole distance in source units.
        It is computed from FoV by build_svg(), not exposed directly in the CLI.

    Let v = height - y be the distance up-runway from the hinge.
    After rotation:
        vertical component = v cos(theta)
        depth away from camera = v sin(theta)

    Perspective scale at that depth is:
        s = D / (D + depth)

    so x shrinks toward the centerline and the vertical component is likewise
    perspective-scaled.
    """
    theta = math.radians(angle_deg)
    v = height - y
    depth = v * math.sin(theta)
    s = camera_distance / (camera_distance + depth)

    cx = width / 2.0
    xp = cx + (x - cx) * s
    yp = -(v * math.cos(theta) * s)  # bottom hinge is y=0; far end is above it
    return Pt(xp, yp)


def project_rect(
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    width: float,
    height: float,
    angle_deg: float,
    camera_distance: float,
) -> list[Pt]:
    corners = [
        (x, y),
        (x + w, y),
        (x + w, y + h),
        (x, y + h),
    ]
    return [
        project_point(
            px,
            py,
            width=width,
            height=height,
            angle_deg=angle_deg,
            camera_distance=camera_distance,
        )
        for px, py in corners
    ]


def key_x_positions(
    *,
    width: float,
    edge_width: float,
    key_width: float,
    key_count: int,
    key_gap: float | None,
) -> tuple[list[float], float]:
    """Return latent key left-edge positions and the effective gap.

    If key_gap is supplied, the whole N-key group is centered in the footprint.
    This exactly reproduces the supplied SVG when key_gap=48.

    If key_gap is omitted, use equal empty spacing at the two inner-edge margins
    and between every key (CSS-like `space-evenly`) inside the runway edges.
    """
    if key_count < 1:
        raise ValueError("key_count must be at least 1")

    inner_left = edge_width
    inner_right = width - edge_width
    inner_width = inner_right - inner_left

    if key_gap is None:
        gap = (inner_width - key_count * key_width) / (key_count + 1)
        if gap < 0:
            raise ValueError(
                "keys do not fit between the runway edges; reduce key width/count "
                "or supply an explicit --key-gap"
            )
        xs = [inner_left + gap + i * (key_width + gap) for i in range(key_count)]
        return xs, gap

    if key_gap < 0:
        raise ValueError("key_gap must be >= 0")
    group_width = key_count * key_width + (key_count - 1) * key_gap
    if group_width > width:
        raise ValueError("explicit key group is wider than the footprint")
    x0 = (width - group_width) / 2.0
    xs = [x0 + i * (key_width + key_gap) for i in range(key_count)]
    return xs, key_gap


def translate_points(polys: Iterable[Sequence[Pt]], dx: float, dy: float) -> list[list[Pt]]:
    return [[Pt(p.x + dx, p.y + dy) for p in poly] for poly in polys]


def polygon_svg(points: Sequence[Pt]) -> str:
    coords = " ".join(f"{fmt_num(p.x, 4)},{fmt_num(p.y, 4)}" for p in points)
    return f'<polygon points="{coords}"/>'


def build_svg(
    *,
    width: float,
    height: float,
    edge_width: float,
    key_width: float,
    key_height: float,
    key_count: int,
    key_offset: float,
    disabled: tuple[int, ...],
    angle_deg: float,
    fov_deg: float,
    key_gap: float | None,
    fill: str,
    background: str | None,
    padding: float,
) -> tuple[str, float, float, float]:
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be > 0")
    if not 0 <= angle_deg < 90:
        raise ValueError("angle must be >= 0 and < 90 degrees")
    if edge_width < 0 or edge_width * 2 >= width:
        raise ValueError("edge_width must be >= 0 and less than half the footprint width")
    if key_width <= 0 or key_height <= 0:
        raise ValueError("key dimensions must be > 0")
    if key_offset < 0 or key_offset + key_height > height:
        raise ValueError("key_offset + key_height must fit inside the footprint height")
    camera_distance = camera_distance_from_fov(height, fov_deg)
    key_xs, effective_gap = key_x_positions(
        width=width,
        edge_width=edge_width,
        key_width=key_width,
        key_count=key_count,
        key_gap=key_gap,
    )

    source_rects: list[tuple[float, float, float, float]] = [
        (0.0, 0.0, edge_width, height),
        (width - edge_width, 0.0, edge_width, height),
    ]

    key_y = height - key_offset - key_height
    disabled_set = set(disabled)
    for idx, x in enumerate(key_xs, start=1):
        if idx not in disabled_set:
            source_rects.append((x, key_y, key_width, key_height))

    polys = [
        project_rect(
            x,
            y,
            w,
            h,
            width=width,
            height=height,
            angle_deg=angle_deg,
            camera_distance=camera_distance,
        )
        for x, y, w, h in source_rects
    ]

    # The four projected footprint corners bound all coplanar geometry.
    frame = [
        project_point(
            x,
            y,
            width=width,
            height=height,
            angle_deg=angle_deg,
            camera_distance=camera_distance,
        )
        for x, y in [(0, 0), (width, 0), (width, height), (0, height)]
    ]
    min_x = min(p.x for p in frame)
    max_x = max(p.x for p in frame)
    min_y = min(p.y for p in frame)
    max_y = max(p.y for p in frame)

    dx = padding - min_x
    dy = padding - min_y
    out_w = (max_x - min_x) + 2 * padding
    out_h = (max_y - min_y) + 2 * padding
    polys = translate_points(polys, dx, dy)

    bg = ""
    if background and background.lower() not in {"none", "transparent"}:
        bg = f'<rect width="100%" height="100%" fill="{background}"/>'

    poly_markup = "\n  ".join(polygon_svg(poly) for poly in polys)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{fmt_num(out_w, 4)}" height="{fmt_num(out_h, 4)}" viewBox="0 0 {fmt_num(out_w, 4)} {fmt_num(out_h, 4)}" fill="{fill}" shape-rendering="geometricPrecision">
  <title>Projected runway logo</title>
  <!-- source={fmt_num(width)}x{fmt_num(height)} edge={fmt_num(edge_width)} key={fmt_num(key_width)}x{fmt_num(key_height)} count={key_count} offset={fmt_num(key_offset)} disabled={','.join(map(str, disabled)) or '-'} angle={fmt_num(angle_deg)} fov={fmt_num(fov_deg)} gap={fmt_num(effective_gap)} camera_distance={fmt_num(camera_distance)} -->
  {bg}
  {poly_markup}
</svg>
'''
    return svg, out_w, out_h, effective_gap


def make_stem(
    *,
    width: float,
    height: float,
    edge_width: float,
    key_width: float,
    key_height: float,
    key_count: int,
    key_offset: float,
    disabled: tuple[int, ...],
    angle_deg: float,
    fov_deg: float,
    effective_gap: float,
) -> str:
    off = "-".join(map(str, disabled)) if disabled else "none"
    parts = [
        f"{fmt_num(width)}x{fmt_num(height)}",
        fmt_num(edge_width),
        f"{fmt_num(key_width)}x{fmt_num(key_height)}",
        str(key_count),
        fmt_num(key_offset),
        off,
        fmt_num(angle_deg),
        fmt_num(fov_deg),
        fmt_num(effective_gap),
    ]
    return "_".join(parts)


def launch_gui() -> None:
    """Launch the live desktop editor.

    Tkinter is imported lazily so the original command-line renderer remains
    usable on machines without a desktop environment.
    """
    try:
        import tkinter as tk
        from tkinter import colorchooser, filedialog, messagebox, ttk
    except ImportError as exc:  # pragma: no cover - platform dependent
        raise SystemExit("Tkinter is required for the interactive editor.") from exc

    root = tk.Tk()
    root.title("Perspective Studio")
    root.geometry("1180x760")
    root.minsize(920, 620)

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(bg="#101216")
    style.configure("Studio.TFrame", background="#101216")
    style.configure("Panel.TFrame", background="#181b21")
    style.configure("Studio.TLabel", background="#181b21", foreground="#e8eaed")
    style.configure("Muted.TLabel", background="#181b21", foreground="#9298a3")
    style.configure("Title.TLabel", background="#181b21", foreground="#ffffff", font=("TkDefaultFont", 16, "bold"))
    style.configure("Studio.TCheckbutton", background="#181b21", foreground="#e8eaed")
    style.configure("Accent.TButton", font=("TkDefaultFont", 11, "bold"), padding=(14, 9))
    style.configure("Control.TButton", padding=(8, 7))

    defaults: dict[str, float | int | str] = {
        "width": 1920, "height": 8192, "edge_multiplier": 0.5,
        "key_height": 1024, "key_count": 10,
        "key_offset": 512, "angle": 80, "fov": 70, "key_gap": 48,
        "padding": 0, "png_scale": 1, "disabled": "1,5,6,10",
        "fill": "#000000", "background": "transparent",
    }
    values: dict[str, tk.Variable] = {
        "width": tk.DoubleVar(value=defaults["width"]),
        "height": tk.DoubleVar(value=defaults["height"]),
        "edge_multiplier": tk.DoubleVar(value=defaults["edge_multiplier"]),
        "key_height": tk.DoubleVar(value=defaults["key_height"]),
        "key_count": tk.IntVar(value=defaults["key_count"]),
        "key_offset": tk.DoubleVar(value=defaults["key_offset"]),
        "angle": tk.DoubleVar(value=defaults["angle"]),
        "fov": tk.DoubleVar(value=defaults["fov"]),
        "key_gap": tk.DoubleVar(value=defaults["key_gap"]),
        "padding": tk.DoubleVar(value=defaults["padding"]),
        "png_scale": tk.DoubleVar(value=defaults["png_scale"]),
        "disabled": tk.StringVar(value=defaults["disabled"]),
        "fill": tk.StringVar(value=defaults["fill"]),
        "background": tk.StringVar(value=defaults["background"]),
    }

    outer = ttk.Frame(root, style="Studio.TFrame", padding=16)
    outer.pack(fill="both", expand=True)
    outer.columnconfigure(1, weight=1)
    outer.rowconfigure(0, weight=1)

    controls_shell = ttk.Frame(outer, style="Panel.TFrame", padding=18, width=340)
    controls_shell.grid(row=0, column=0, sticky="nsw", padx=(0, 14))
    controls_shell.grid_propagate(False)
    ttk.Label(controls_shell, text="Perspective Studio", style="Title.TLabel").pack(anchor="w")

    scroll_canvas = tk.Canvas(controls_shell, bg="#181b21", highlightthickness=0, width=300)
    scrollbar = ttk.Scrollbar(controls_shell, orient="vertical", command=scroll_canvas.yview)
    controls = ttk.Frame(scroll_canvas, style="Panel.TFrame")
    controls.bind("<Configure>", lambda _e: scroll_canvas.configure(scrollregion=scroll_canvas.bbox("all")))
    control_window = scroll_canvas.create_window((0, 0), window=controls, anchor="nw")
    scroll_canvas.bind("<Configure>", lambda e: scroll_canvas.itemconfigure(control_window, width=e.width))
    scroll_canvas.configure(yscrollcommand=scrollbar.set)
    scroll_canvas.pack(side="top", fill="both", expand=True)
    scroll_canvas.bind(
        "<MouseWheel>",
        lambda event: scroll_canvas.yview_scroll(
            -1 if event.delta > 0 else 1, "units"
        ),
    )
    scroll_canvas.bind("<Button-4>", lambda _event: scroll_canvas.yview_scroll(-1, "units"))
    scroll_canvas.bind("<Button-5>", lambda _event: scroll_canvas.yview_scroll(1, "units"))

    preview_panel = ttk.Frame(outer, style="Panel.TFrame", padding=12)
    preview_panel.grid(row=0, column=1, sticky="nsew")
    preview_panel.rowconfigure(1, weight=1)
    preview_panel.columnconfigure(0, weight=1)
    preview_header = ttk.Frame(preview_panel, style="Panel.TFrame")
    preview_header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    ttk.Label(preview_header, text="LIVE PREVIEW", style="Muted.TLabel").pack(side="left")
    filename_label = ttk.Label(preview_header, text="", style="Muted.TLabel", cursor="xterm")
    filename_label.pack(side="right")
    filename_var = tk.StringVar()
    filename_entry = ttk.Entry(preview_header, textvariable=filename_var, justify="right")
    canvas = tk.Canvas(preview_panel, bg="#0d0f13", highlightthickness=0)
    canvas.grid(row=1, column=0, sticky="nsew")

    pending: list[str | None] = [None]
    latest: dict[str, object] = {}
    imported_key_width: list[float | None] = [None]

    def parameters() -> dict[str, object]:
        count = int(values["key_count"].get())
        width = float(values["width"].get())
        edge_multiplier = float(values["edge_multiplier"].get())
        key_gap = float(values["key_gap"].get())
        key_width = imported_key_width[0]
        if key_width is None:
            key_width = (width - (count + 1) * key_gap) / (
                count + 2 * edge_multiplier
            )
        edge_width = edge_multiplier * key_width
        return {
            "width": width,
            "height": float(values["height"].get()),
            "edge_width": edge_width,
            "key_width": key_width,
            "key_height": float(values["key_height"].get()),
            "key_count": count,
            "key_offset": float(values["key_offset"].get()),
            "disabled": parse_disabled(str(values["disabled"].get()), count),
            "angle_deg": float(values["angle"].get()),
            "fov_deg": float(values["fov"].get()),
            "key_gap": key_gap,
            "fill": str(values["fill"].get()),
            "background": str(values["background"].get()),
            "padding": float(values["padding"].get()),
        }

    def redraw() -> None:
        pending[0] = None
        try:
            params = parameters()
            svg, out_w, out_h, effective_gap = build_svg(**params)
            latest.update(params=params, svg=svg, out_w=out_w, out_h=out_h, gap=effective_gap)
            canvas.delete("all")
            cw, ch = max(canvas.winfo_width(), 2), max(canvas.winfo_height(), 2)
            margin = 42
            scale = min((cw - margin * 2) / out_w, (ch - margin * 2) / out_h)
            ox = (cw - out_w * scale) / 2
            oy = (ch - out_h * scale) / 2
            bg = str(params["background"])
            canvas.configure(bg="#0d0f13")
            export_bg = "#ffffff" if bg.lower() in {"none", "transparent"} else bg
            canvas.create_rectangle(
                ox,
                oy,
                ox + out_w * scale,
                oy + out_h * scale,
                fill=export_bg,
                outline="#343943",
                width=1,
            )
            for points_text in re.findall(r'<polygon points="([^"]+)"', svg):
                coords: list[float] = []
                for pair in points_text.split():
                    x_text, y_text = pair.split(",")
                    coords.extend((ox + float(x_text) * scale, oy + float(y_text) * scale))
                canvas.create_polygon(coords, fill=str(params["fill"]), outline="")
            filename = make_stem(
                width=float(params["width"]), height=float(params["height"]),
                edge_width=float(params["edge_width"]), key_width=float(params["key_width"]),
                key_height=float(params["key_height"]), key_count=int(params["key_count"]),
                key_offset=float(params["key_offset"]), disabled=params["disabled"],
                angle_deg=float(params["angle_deg"]), fov_deg=float(params["fov_deg"]),
                effective_gap=effective_gap,
            )
            filename_label.configure(text=filename)
            draw_key_selector()
        except (ValueError, tk.TclError, argparse.ArgumentTypeError) as exc:
            latest.clear()
            canvas.delete("all")
            canvas.create_text(canvas.winfo_width() / 2, canvas.winfo_height() / 2, text=str(exc), fill="#c83c4a", width=360, justify="center")
            filename_label.configure(text="Invalid settings")

    def queue_redraw(*_args: object) -> None:
        if pending[0] is not None:
            root.after_cancel(pending[0])
        pending[0] = root.after(12, redraw)

    value_labels: dict[str, ttk.Label] = {}

    def add_slider(
        label: str,
        key: str,
        low: float,
        high: float,
        resolution: float = 1,
        allow_manual_above: bool = False,
    ) -> None:
        row = ttk.Frame(controls, style="Panel.TFrame")
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, style="Studio.TLabel").pack(side="left")
        value_label = ttk.Label(row, text="", style="Muted.TLabel", cursor="xterm")
        value_label.pack(side="right")
        manual_var = tk.StringVar()
        manual_entry = ttk.Entry(row, textvariable=manual_var, width=9, justify="right")

        def hide_manual_entry() -> None:
            manual_entry.pack_forget()
            value_label.pack(side="right")

        def show_manual_entry(_event: object | None = None) -> None:
            manual_var.set(fmt_num(float(values[key].get()), 6))
            value_label.pack_forget()
            manual_entry.pack(side="right")
            manual_entry.focus_set()
            manual_entry.selection_range(0, "end")

        def apply_manual_value(_event: object | None = None) -> None:
            try:
                number = float(manual_var.get().strip())
                if (
                    not math.isfinite(number)
                    or number < low
                    or (number > high and not allow_manual_above)
                ):
                    raise ValueError
                if isinstance(values[key], tk.IntVar):
                    if not number.is_integer():
                        raise ValueError
                    number = int(number)
            except (ValueError, tk.TclError):
                hide_manual_entry()
                return
            old_value = values[key].get()
            old_imported_key_width = imported_key_width[0]
            values[key].set(number)
            if key in {"width", "edge_multiplier", "key_count", "key_gap"}:
                imported_key_width[0] = None
            try:
                build_svg(**parameters())
            except (ValueError, tk.TclError, argparse.ArgumentTypeError):
                values[key].set(old_value)
                imported_key_width[0] = old_imported_key_width
                hide_manual_entry()
                return
            value_label.configure(text=fmt_num(float(number), 2))
            hide_manual_entry()
            queue_redraw()

        value_label.bind("<Button-1>", show_manual_entry)
        manual_entry.bind("<Return>", apply_manual_value)
        manual_entry.bind("<Escape>", lambda _event: hide_manual_entry())
        manual_entry.bind("<FocusOut>", lambda _event: hide_manual_entry())

        def changed(raw: str) -> None:
            number = float(raw)
            if resolution >= 1:
                number = round(number)
                values[key].set(int(number) if isinstance(values[key], tk.IntVar) else number)
            if key in {"width", "edge_multiplier", "key_count", "key_gap"}:
                imported_key_width[0] = None
            value_label.configure(text=fmt_num(number, 2))
            queue_redraw()

        scale = ttk.Scale(controls, from_=low, to=high, variable=values[key], command=changed)
        scale.pack(fill="x", pady=(0, 3))
        value_label.configure(text=fmt_num(float(values[key].get()), 2))
        value_labels[key] = value_label

    add_slider("Rotation", "angle", 0, 89)
    add_slider("Field of view", "fov", 1, 179)
    add_slider("Footprint width", "width", 256, 4096)
    add_slider("Footprint height", "height", 512, 16384)
    add_slider("Edge width multiplier", "edge_multiplier", 0, 2, 0.01, True)
    add_slider("Key height", "key_height", 32, 4096)
    add_slider("Key count", "key_count", 1, 20)
    add_slider("Key bottom offset", "key_offset", 0, 4096)
    add_slider("Key gap", "key_gap", 0, 256)
    add_slider("Output padding", "padding", 0, 512)
    add_slider("PNG scale", "png_scale", 0.25, 4, 0.05)

    ttk.Label(controls, text="Keys", style="Studio.TLabel").pack(anchor="w", pady=(9, 3))
    key_selector = tk.Canvas(
        controls,
        height=50,
        bg="#181b21",
        highlightthickness=0,
        cursor="hand2",
    )
    key_selector.pack(fill="x")

    def draw_key_selector(_event: object | None = None) -> None:
        key_selector.delete("all")
        count = max(1, int(values["key_count"].get()))
        try:
            disabled = set(parse_disabled(str(values["disabled"].get()), count))
        except argparse.ArgumentTypeError:
            disabled = set()
        canvas_width = max(key_selector.winfo_width(), 2)
        gap = 3
        key_width = max(2, (canvas_width - gap * (count - 1)) / count)
        for index in range(count):
            x0 = index * (key_width + gap)
            x1 = x0 + key_width
            is_disabled = index + 1 in disabled
            key_selector.create_rectangle(
                x0, 3, x1, 43,
                fill="#343943" if is_disabled else "#e8eaed",
                outline="#555c68" if is_disabled else "#ffffff",
                width=1,
                tags=(f"key-{index + 1}",),
            )
            if key_width >= 15:
                key_selector.create_text(
                    (x0 + x1) / 2, 23,
                    text=str(index + 1),
                    fill="#8d949f" if is_disabled else "#20242b",
                    font=("TkDefaultFont", 8),
                    tags=(f"key-{index + 1}",),
                )

    def toggle_key(event: tk.Event) -> None:
        count = max(1, int(values["key_count"].get()))
        canvas_width = max(key_selector.winfo_width(), 2)
        gap = 3
        key_width = max(2, (canvas_width - gap * (count - 1)) / count)
        index = int(event.x / (key_width + gap)) + 1
        if not 1 <= index <= count:
            return
        try:
            disabled = set(parse_disabled(str(values["disabled"].get()), count))
        except argparse.ArgumentTypeError:
            disabled = set()
        if index in disabled:
            disabled.remove(index)
        else:
            disabled.add(index)
        values["disabled"].set(",".join(map(str, sorted(disabled))))
        draw_key_selector()
        queue_redraw()

    key_selector.bind("<Configure>", draw_key_selector)
    key_selector.bind("<Button-1>", toggle_key)

    def show_filename_entry(_event: object | None = None) -> None:
        if not latest:
            return
        filename_var.set(filename_label.cget("text"))
        filename_label.pack_forget()
        filename_entry.pack(side="right", fill="x", expand=True, padx=(18, 0))
        filename_entry.focus_set()
        filename_entry.selection_range(0, "end")

    def hide_filename_entry() -> None:
        filename_entry.pack_forget()
        filename_label.pack(side="right")

    def import_filename(_event: object | None = None) -> None:
        try:
            parts = filename_var.get().strip().split("_")
            if len(parts) != 9:
                raise ValueError
            width_text, height_text = parts[0].split("x")
            key_width_text, key_height_text = parts[2].split("x")
            width, height = float(width_text), float(height_text)
            edge_width = float(parts[1])
            key_width, key_height = float(key_width_text), float(key_height_text)
            key_count = int(parts[3])
            key_offset = float(parts[4])
            disabled = parse_disabled(
                "-" if parts[5].lower() == "none" else parts[5].replace("-", ","),
                key_count,
            )
            angle, fov, key_gap = float(parts[6]), float(parts[7]), float(parts[8])
            build_svg(
                width=width, height=height, edge_width=edge_width,
                key_width=key_width, key_height=key_height, key_count=key_count,
                key_offset=key_offset, disabled=disabled, angle_deg=angle,
                fov_deg=fov, key_gap=key_gap, fill=str(values["fill"].get()),
                background=str(values["background"].get()),
                padding=float(values["padding"].get()),
            )
        except (ValueError, TypeError, argparse.ArgumentTypeError):
            hide_filename_entry()
            return

        imported_key_width[0] = key_width
        imported_values = {
            "width": width, "height": height,
            "edge_multiplier": edge_width / key_width if key_width else 0,
            "key_height": key_height, "key_count": key_count,
            "key_offset": key_offset, "disabled": ",".join(map(str, disabled)),
            "angle": angle, "fov": fov, "key_gap": key_gap,
        }
        for key, imported_value in imported_values.items():
            values[key].set(imported_value)
            if key in value_labels:
                value_labels[key].configure(text=fmt_num(float(imported_value), 2))
        hide_filename_entry()
        draw_key_selector()
        queue_redraw()

    filename_label.bind("<Button-1>", show_filename_entry)
    filename_entry.bind("<Return>", import_filename)
    filename_entry.bind("<Escape>", lambda _event: hide_filename_entry())

    def choose_color(key: str) -> None:
        initial = str(values[key].get())
        picked = colorchooser.askcolor(initialcolor="#ffffff" if initial in {"none", "transparent"} else initial, parent=root)[1]
        if picked:
            values[key].set(picked)
            queue_redraw()

    colors = ttk.Frame(controls, style="Panel.TFrame")
    colors.pack(fill="x", pady=(10, 5))
    colors.columnconfigure((0, 1), weight=1, uniform="control_buttons")
    ttk.Button(colors, text="Fill color", style="Control.TButton", command=lambda: choose_color("fill")).grid(row=0, column=0, sticky="nsew", padx=(0, 3))
    ttk.Button(colors, text="Background", style="Control.TButton", command=lambda: choose_color("background")).grid(row=0, column=1, sticky="nsew", padx=(3, 0))

    def export() -> None:
        if not latest:
            messagebox.showerror("Cannot export", "Fix the invalid settings before exporting.", parent=root)
            return
        params = latest["params"]
        assert isinstance(params, dict)
        stem = make_stem(
            width=float(params["width"]), height=float(params["height"]),
            edge_width=float(params["edge_width"]), key_width=float(params["key_width"]),
            key_height=float(params["key_height"]), key_count=int(params["key_count"]),
            key_offset=float(params["key_offset"]), disabled=params["disabled"],
            angle_deg=float(params["angle_deg"]), fov_deg=float(params["fov_deg"]),
            effective_gap=float(latest["gap"]),
        )
        svg_path_text = filedialog.asksaveasfilename(
            parent=root, title="Export SVG + PNG", defaultextension=".svg",
            initialfile=f"{stem}.svg", filetypes=[("SVG image", "*.svg")],
        )
        if not svg_path_text:
            return
        svg_path = Path(svg_path_text)
        png_path = svg_path.with_suffix(".png")
        svg = str(latest["svg"])
        svg_path.write_text(svg, encoding="utf-8")
        if cairosvg is None:
            messagebox.showwarning(
                "SVG exported",
                f"Saved {svg_path}\n\nPNG was not created because CairoSVG is not installed. "
                "Run: python3 -m pip install -r requirements.txt",
                parent=root,
            )
            return
        scale = float(values["png_scale"].get())
        cairosvg.svg2png(
            bytestring=svg.encode("utf-8"), write_to=str(png_path),
            output_width=max(1, round(float(latest["out_w"]) * scale)),
            output_height=max(1, round(float(latest["out_h"]) * scale)),
        )
        messagebox.showinfo("Export complete", f"Saved:\n{svg_path}\n{png_path}", parent=root)

    def reset() -> None:
        imported_key_width[0] = None
        for key, default in defaults.items():
            values[key].set(default)
            if key in value_labels:
                value_labels[key].configure(text=fmt_num(float(default), 2))
        draw_key_selector()
        queue_redraw()

    actions = ttk.Frame(controls, style="Panel.TFrame")
    actions.pack(fill="x", pady=(10, 4))
    actions.columnconfigure((0, 1), weight=1, uniform="control_buttons")
    ttk.Button(actions, text="Reset", style="Control.TButton", command=reset).grid(row=0, column=0, sticky="nsew", padx=(0, 3))
    ttk.Button(actions, text="Export", style="Control.TButton", command=export).grid(row=0, column=1, sticky="nsew", padx=(3, 0))

    canvas.bind("<Configure>", queue_redraw)
    root.after(0, redraw)
    root.mainloop()


def main() -> None:
    if len(sys.argv) == 1 or sys.argv[1:] == ["--gui"]:
        launch_gui()
        return

    ap = argparse.ArgumentParser(
        description="Generate a one-axis perspective runway logo as vector SVG + PNG."
    )
    ap.add_argument("width", type=float, help="flat footprint width")
    ap.add_argument("height", type=float, help="flat footprint height")
    ap.add_argument("edge_width", type=float, help="width of each runway edge")
    ap.add_argument("key_width", type=float, help="piano/threshold key width")
    ap.add_argument("key_height", type=float, help="piano/threshold key height")
    ap.add_argument("key_count", type=int, help="latent key count before disabling")
    ap.add_argument("key_offset", type=float, help="distance from key bottom to footprint bottom")
    ap.add_argument("disabled", help="1-based disabled key indices, e.g. 1,5,6,10; use - for none")
    ap.add_argument("angle", type=float, help="rotation away from viewer in degrees; 0 <= angle < 90")
    ap.add_argument(
        "fov",
        type=float,
        help="vertical field of view in degrees; 0 < fov < 180",
    )
    ap.add_argument(
        "--key-gap",
        type=float,
        default=None,
        help=(
            "explicit gap between latent keys; group is centered. If omitted, "
            "keys are space-evenly distributed between the inside runway edges"
        ),
    )
    ap.add_argument(
        "--fill", default="#000000", help="logo fill color (default: #000000)"
    )
    ap.add_argument(
        "--background",
        default="none",
        help="PNG/SVG background color; default transparent",
    )
    ap.add_argument("--padding", type=float, default=0.0, help="output padding in source units")
    ap.add_argument(
        "--png-scale",
        type=float,
        default=1.0,
        help="raster PNG scale multiplier (default: 1.0)",
    )
    ap.add_argument("--outdir", type=Path, default=Path("."), help="output directory")
    args = ap.parse_args()

    try:
        disabled = parse_disabled(args.disabled, args.key_count)
        svg, out_w, out_h, effective_gap = build_svg(
            width=args.width,
            height=args.height,
            edge_width=args.edge_width,
            key_width=args.key_width,
            key_height=args.key_height,
            key_count=args.key_count,
            key_offset=args.key_offset,
            disabled=disabled,
            angle_deg=args.angle,
            fov_deg=args.fov,
            key_gap=args.key_gap,
            fill=args.fill,
            background=args.background,
            padding=args.padding,
        )
    except (ValueError, argparse.ArgumentTypeError) as exc:
        ap.error(str(exc))

    stem = make_stem(
        width=args.width,
        height=args.height,
        edge_width=args.edge_width,
        key_width=args.key_width,
        key_height=args.key_height,
        key_count=args.key_count,
        key_offset=args.key_offset,
        disabled=disabled,
        angle_deg=args.angle,
        fov_deg=args.fov,
        effective_gap=effective_gap,
    )

    args.outdir.mkdir(parents=True, exist_ok=True)
    svg_path = args.outdir / f"{stem}.svg"
    png_path = args.outdir / f"{stem}.png"
    svg_path.write_text(svg, encoding="utf-8")

    if cairosvg is None:
        raise SystemExit(
            f"Saved SVG to {svg_path}, but PNG output requires CairoSVG. "
            "Install with: python3 -m pip install -r requirements.txt"
        )

    output_width = max(1, round(out_w * args.png_scale))
    output_height = max(1, round(out_h * args.png_scale))
    cairosvg.svg2png(
        bytestring=svg.encode("utf-8"),
        write_to=str(png_path),
        output_width=output_width,
        output_height=output_height,
    )

    print(svg_path)
    print(png_path)
    print(f"projected_size={fmt_num(out_w, 4)}x{fmt_num(out_h, 4)}")
    print(f"effective_key_gap={fmt_num(effective_gap, 4)}")
    print(f"fov={fmt_num(args.fov, 4)}")
    print(
        "derived_camera_distance="
        f"{fmt_num(camera_distance_from_fov(args.height, args.fov), 4)}"
    )


if __name__ == "__main__":
    main()
