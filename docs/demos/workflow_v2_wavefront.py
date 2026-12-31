"""Render the Workflow Core V2 wavefront execution GIF for the docs.

The animation compares a stage-barrier schedule against Workflow Core V2's event-driven
wavefront schedule on two independent MUXes: MUX0 (Q0, Q1, coupling 0-1) and MUX1
(Q4, Q5, coupling 4-5), running a one-qubit step followed by an automatic two-qubit step.

Under a stage barrier, coupling 0-1 waits until every qubit in the one-qubit step finishes
(including the slower MUX1). Under Workflow Core V2, coupling 0-1 starts as soon as both Q0
and Q1 finish and MUX0's wiring resources are free, overlapping with MUX1's remaining
one-qubit work.

The output is deterministic: the timeline is fixed below and text uses Pillow's bundled
font. Regenerate from the repository root with:

    uv run --no-project --with pillow==13.0.0 python3 docs/demos/workflow_v2_wavefront.py
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "public"
    / "images"
    / "guides"
    / "workflow-v2-wavefront.gif"
)

T_END = 8.0
WIDTH = 860
HEIGHT = 430

BG = (255, 255, 255)
PANEL_BG = (248, 250, 252)
PANEL_BORDER = (220, 226, 232)
TEXT_MAIN = (28, 32, 38)
TEXT_MUTED = (96, 106, 118)
GRID_LINE = (232, 236, 240)
CURSOR_COLOR = (217, 70, 56)

# Colors for task kinds: 1Q (blue), 2Q (indigo/accent), wait (gray)
COLOR_1Q_FILL = (219, 234, 254)
COLOR_1Q_DONE = (59, 130, 246)
COLOR_1Q_TEXT = (255, 255, 255)
COLOR_1Q_OUTLINE = (37, 99, 235)

COLOR_2Q_FILL = (224, 231, 255)
COLOR_2Q_DONE = (79, 70, 229)
COLOR_2Q_TEXT = (255, 255, 255)
COLOR_2Q_OUTLINE = (67, 56, 202)

COLOR_WAIT_BG = (241, 245, 249)
COLOR_WAIT_HATCH = (186, 196, 208)


@dataclass(frozen=True)
class Bar:
    lane: int  # 0 = MUX0, 1 = MUX1
    label: str
    kind: str  # "1q" | "2q" | "wait"
    start: float
    end: float


@dataclass(frozen=True)
class Panel:
    title: str
    subtitle: str
    bars: tuple[Bar, ...]
    barrier_t: float | None = None


PANELS = (
    Panel(
        title="Stage-by-stage barrier (V1 style)",
        subtitle="CR 0-1 waits until every 1Q qubit on MUX1 finishes (barrier at t = 5)",
        barrier_t=5.0,
        bars=(
            Bar(0, "Q0", "1q", 0.0, 1.0),
            Bar(0, "Q1", "1q", 1.0, 2.0),
            Bar(0, "waiting for 1Q barrier", "wait", 2.0, 5.0),
            Bar(0, "CR 0-1", "2q", 5.0, 7.0),
            Bar(1, "Q4 (slow)", "1q", 0.0, 3.0),
            Bar(1, "Q5", "1q", 3.0, 5.0),
            Bar(1, "CR 4-5", "2q", 5.0, 7.0),
        ),
    ),
    Panel(
        title="Workflow Core V2 wavefront (default)",
        subtitle="CR 0-1 starts at t = 2 as soon as Q0 and Q1 finish, overlapping with MUX1",
        barrier_t=None,
        bars=(
            Bar(0, "Q0", "1q", 0.0, 1.0),
            Bar(0, "Q1", "1q", 1.0, 2.0),
            Bar(0, "CR 0-1", "2q", 2.0, 4.0),
            Bar(1, "Q4 (slow)", "1q", 0.0, 3.0),
            Bar(1, "Q5", "1q", 3.0, 5.0),
            Bar(1, "CR 4-5", "2q", 5.0, 7.0),
        ),
    ),
)

LEFT_PAD = 104
RIGHT_PAD = 36
TRACK_W = WIDTH - LEFT_PAD - RIGHT_PAD


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)


def _x(t: float) -> int:
    return int(LEFT_PAD + (t / T_END) * TRACK_W)


def _draw_hatched_rect(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    fill: tuple[int, int, int],
    hatch: tuple[int, int, int],
    outline: tuple[int, int, int],
    step: int = 8,
) -> None:
    draw.rounded_rectangle([x0, y0, x1, y1], radius=5, fill=fill, outline=outline, width=1)
    h = y1 - y0
    for offset in range(-h, (x1 - x0) + h, step):
        lx0 = max(x0 + 2, x0 + offset)
        ly0 = y1 - 2 - max(0, (x0 + 2) - (x0 + offset))
        lx1 = min(x1 - 2, x0 + offset + h)
        ly1 = y0 + 2 + max(0, (x0 + offset + h) - (x1 - 2))
        if lx0 < lx1 and ly1 < ly0:
            draw.line([(lx0, ly0), (lx1, ly1)], fill=hatch, width=1)


def _render_frame(t: float) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)

    f_header = _font(15)
    f_sub = _font(12)
    f_lane = _font(13)
    f_bar = _font(12)
    f_axis = _font(11)

    # Top title and legend
    draw.text(
        (24, 14), "Workflow Core V2: 1Q -> 2Q Wavefront Overlap", fill=TEXT_MAIN, font=f_header
    )

    legend_items = [
        (540, "1Q task", COLOR_1Q_DONE),
        (625, "2Q CR task", COLOR_2Q_DONE),
        (735, "Barrier wait", COLOR_WAIT_HATCH),
    ]
    for lx, label, color in legend_items:
        draw.rounded_rectangle([lx, 16, lx + 14, 30], radius=3, fill=color)
        draw.text((lx + 20, 15), label, fill=TEXT_MUTED, font=f_axis)

    panel_tops = (48, 224)
    panel_h = 158

    for panel, py in zip(PANELS, panel_tops, strict=True):
        draw.rounded_rectangle(
            [20, py, WIDTH - 20, py + panel_h],
            radius=10,
            fill=PANEL_BG,
            outline=PANEL_BORDER,
            width=1,
        )
        draw.text((34, py + 10), panel.title, fill=TEXT_MAIN, font=f_header)
        draw.text((34, py + 30), panel.subtitle, fill=TEXT_MUTED, font=f_sub)

        # Vertical grid lines
        grid_top = py + 54
        grid_bot = py + panel_h - 14
        for tick in range(int(T_END) + 1):
            gx = _x(float(tick))
            draw.line([(gx, grid_top), (gx, grid_bot)], fill=GRID_LINE, width=1)

        # Barrier vertical dashed line
        if panel.barrier_t is not None:
            bx = _x(panel.barrier_t)
            for dy in range(grid_top, grid_bot, 8):
                draw.line([(bx, dy), (bx, min(dy + 4, grid_bot))], fill=TEXT_MUTED, width=2)

        # Lane labels
        lane_ys = (py + 62, py + 104)
        for lane_idx, lane_name in enumerate(("MUX 0", "MUX 1")):
            ly = lane_ys[lane_idx]
            draw.text((36, ly + 8), lane_name, fill=TEXT_MAIN, font=f_lane)

        # Bars
        for bar in panel.bars:
            ly = lane_ys[bar.lane]
            x0, x1 = _x(bar.start) + 2, _x(bar.end) - 2
            y0, y1 = ly, ly + 32

            if bar.kind == "wait":
                if t > bar.start:
                    active_x1 = min(x1, _x(t))
                    _draw_hatched_rect(
                        draw, x0, y0, active_x1, y1, COLOR_WAIT_BG, COLOR_WAIT_HATCH, PANEL_BORDER
                    )
                    if active_x1 - x0 > 95:
                        draw.text((x0 + 8, y0 + 9), bar.label, fill=TEXT_MUTED, font=f_axis)
                else:
                    draw.rounded_rectangle(
                        [x0, y0, x1, y1], radius=5, fill=PANEL_BG, outline=GRID_LINE, width=1
                    )
                continue

            done_col = COLOR_1Q_DONE if bar.kind == "1q" else COLOR_2Q_DONE
            fill_col = COLOR_1Q_FILL if bar.kind == "1q" else COLOR_2Q_FILL
            out_col = COLOR_1Q_OUTLINE if bar.kind == "1q" else COLOR_2Q_OUTLINE

            if t >= bar.end:
                draw.rounded_rectangle([x0, y0, x1, y1], radius=5, fill=done_col, outline=out_col)
                text_col = COLOR_1Q_TEXT
            elif t <= bar.start:
                draw.rounded_rectangle([x0, y0, x1, y1], radius=5, fill=BG, outline=out_col)
                text_col = out_col
            else:
                # Running: partial solid fill + light fill remainder
                draw.rounded_rectangle([x0, y0, x1, y1], radius=5, fill=fill_col, outline=out_col)
                prog_x = max(x0 + 4, min(x1, _x(t)))
                draw.rounded_rectangle(
                    [x0, y0, prog_x, y1], radius=5, fill=done_col, outline=out_col
                )
                text_col = COLOR_1Q_TEXT if (prog_x - x0) > (x1 - x0) * 0.45 else out_col

            bbox = draw.textbbox((0, 0), bar.label, font=f_bar)
            tw = bbox[2] - bbox[0]
            tx = x0 + max(6, (x1 - x0 - tw) // 2)
            draw.text((tx, y0 + 9), bar.label, fill=text_col, font=f_bar)

        # Time cursor
        cx = _x(min(t, T_END))
        draw.line([(cx, grid_top - 4), (cx, grid_bot + 2)], fill=CURSOR_COLOR, width=2)

    # Bottom time axis
    axis_y = 396
    for tick in range(int(T_END) + 1):
        gx = _x(float(tick))
        draw.text((gx - 10, axis_y), f"t={tick}", fill=TEXT_MUTED, font=f_axis)
    draw.text((24, axis_y), "Illustrative time", fill=TEXT_MUTED, font=f_axis)

    return img


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate workflow-v2-wavefront.gif")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    # 0.0 -> 8.0 in steps of 0.25 (33 frames) plus hold frames at end
    times = [i * 0.25 for i in range(int(T_END / 0.25) + 1)]
    frames = [_render_frame(t) for t in times]
    durations = [110] * len(frames)
    durations[0] = 600
    durations[-1] = 1800

    args.output.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        args.output,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )


if __name__ == "__main__":
    main()
