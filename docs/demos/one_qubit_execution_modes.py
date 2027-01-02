"""Render the one-qubit execution order comparison GIF for the docs and the editor help.

The animation compares the scheduling policies ``serial``, ``wavefront`` and ``mux_first``
(alike while workers are free) and ``round`` with ``manual`` rounds, on the same illustrative
selection: Q0 and Q1 on MUX0, Q8 and Q9 on MUX2, both MUXes in the same box stage. Every qubit
runs the same task list, CheckRabi, then CreateHPIPulse, then CheckT1; each bar is one of those
tasks. The durations are illustrative units, not measurements. The qubits of a MUX share its
readout line, so they never measure at once. ``round`` waits for each task on every qubit. The
manual rounds are {Q0, Q8} then {Q1, Q9}, and a round waits for each qubit's whole task list.

The output is deterministic: the timeline is fixed below and the text uses the font
bundled with Pillow. Besides the docs GIF, the script writes a copy of the GIF and a
still poster frame to ``ui/public/images/execution-help/`` for the workflow editor's
Execution help dialog. Regenerate from the repository root with:

    uv run --no-project --with pillow==13.0.0 python3 docs/demos/one_qubit_execution_modes.py

Pass ``--frames DIR`` to also write every frame as a PNG for review.
"""

from __future__ import annotations

import argparse
import shutil
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "public"
    / "images"
    / "guides"
    / "one-qubit-execution-modes.gif"
)
# The workflow editor's Execution help dialog serves these from the UI bundle.
UI_DIR = Path(__file__).resolve().parents[2] / "ui" / "public" / "images" / "execution-help"

# The task list every qubit runs in order: (task name, short label drawn in the bar).
TASKS = (("CheckRabi", "Rabi"), ("CreateHPIPulse", "HPI"), ("CheckT1", "T1"))
# Per-task durations in illustrative time units. The totals are Q0 3, Q1 4, Q8 5, Q9 3:
# Q0 is shorter than Q8, so the scheduler starts Q1 while Q8 is still on CheckT1,
# and Q8's CheckRabi is longer, so Q0 reaches CreateHPIPulse while Q8 is still on CheckRabi.
TASK_DURATIONS = {"Q0": (1, 1, 1), "Q1": (1, 1, 2), "Q8": (2, 1, 2), "Q9": (1, 1, 1)}
DURATION = {qid: sum(parts) for qid, parts in TASK_DURATIONS.items()}
SERIAL, WAVEFRONT, ROUND = "serial", "wavefront, mux_first", "round"
MANUAL = "manual rounds"
LANES = (("MUX0", ("Q0", "Q1")), ("MUX2", ("Q8", "Q9")))
T_END = 15


@dataclass(frozen=True)
class Segment:
    """One task on one qubit."""

    qid: str
    lane: int
    task: int  # index into TASKS
    start: float
    end: float

    @property
    def name(self) -> str:
        return TASKS[self.task][0]


@dataclass(frozen=True)
class Mode:
    name: str
    rule: str
    segments: tuple[Segment, ...]
    # When each stage that waits for the one before it starts, and its label.
    stages: tuple[tuple[float, str], ...] = ()

    def lane(self, lane: int) -> list[Segment]:
        return sorted((s for s in self.segments if s.lane == lane), key=lambda s: s.start)

    def running(self, t: float) -> list[Segment]:
        return [s for s in self.segments if s.start <= t < s.end]

    def waiting(self, t: float) -> Segment | None:
        """The next task of a MUX that is idle at ``t`` between two of its tasks."""
        for lane in range(len(LANES)):
            for done, following in pairwise(self.lane(lane)):
                if done.end <= t < following.start:
                    return following
        return None


def _lane(qid: str) -> int:
    return next(index for index, (_, qids) in enumerate(LANES) if qid in qids)


def _task_list(qid: str, start: float) -> list[Segment]:
    """Every task of ``qid``, one after another from ``start``."""
    segments = []
    for task, length in enumerate(TASK_DURATIONS[qid]):
        segments.append(Segment(qid, _lane(qid), task, start, start + length))
        start += length
    return segments


def _serial() -> Mode:
    segments, t = [], 0.0
    for qid in TASK_DURATIONS:
        segments += _task_list(qid, t)
        t += DURATION[qid]
    return Mode(SERIAL, "One task on one qubit at a time", tuple(segments))


def _wavefront() -> Mode:
    segments = []
    for _, qids in LANES:
        t = 0.0
        for qid in qids:
            segments += _task_list(qid, t)
            t += DURATION[qid]
    return Mode(WAVEFRONT, "Each qubit goes on when its hardware is free", tuple(segments))


def _round() -> Mode:
    segments: list[Segment] = []
    stages = []
    t = 0.0
    for task, label in enumerate(("1st task", "2nd task", "3rd task")):
        stages.append((t, label))
        for lane, (_, qids) in enumerate(LANES):
            start = t
            for qid in qids:
                end = start + TASK_DURATIONS[qid][task]
                segments.append(Segment(qid, lane, task, start, end))
                start = end
        t = max(segment.end for segment in segments)
    return Mode(
        ROUND,
        "Every qubit finishes a task before any starts the next one",
        tuple(segments),
        tuple(stages),
    )


def _manual() -> Mode:
    segments: list[Segment] = []
    stages = []
    t = 0.0
    for number, round_qids in enumerate((("Q0", "Q8"), ("Q1", "Q9")), start=1):
        stages.append((t, f"round {number}: {', '.join(round_qids)}"))
        for qid in round_qids:
            segments += _task_list(qid, t)
        t = max(segment.end for segment in segments)
    return Mode(
        MANUAL,
        "The next round starts when every qubit of the round is done",
        tuple(segments),
        tuple(stages),
    )


MODES = (_serial(), _wavefront(), _round(), _manual())

# Layout, in pixels. The docs column is about 728 px wide, so the canvas stays close to it.
WIDTH, HEIGHT = 860, 980
X0, X1 = 196, 838
UNIT = (X1 - X0) / T_END
HEADER = 104
PANEL = 188  # title, two lanes, a round-label row and a status line
TITLE_H = 30  # panel title row
TAB_H = 16  # qubit name above each bar
LANE_H = 30
LANE_STEP = TAB_H + LANE_H + 8

INK = (31, 41, 55)
MUTED = (90, 100, 115)
GRID = (226, 230, 236)
QUEUED = (120, 128, 140)
WAITING = (180, 83, 9)
WAITING_BG = (254, 243, 199)
RUNNING = (29, 78, 216)
RUNNING_BG = (219, 234, 254)
DONE = (21, 128, 61)
DONE_BG = (220, 252, 231)
PLAYHEAD = (190, 18, 60)
WHITE = (255, 255, 255)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


F_TITLE, F_HEAD, F_TEXT, F_SMALL = _font(21), _font(17), _font(15), _font(13)


def _x(t: float) -> float:
    return X0 + t * UNIT


def _bar_top(top: float, lane: int) -> float:
    return top + TITLE_H + lane * LANE_STEP + TAB_H


def _dashed_rect(draw: ImageDraw.ImageDraw, box: tuple[float, ...], color: tuple[int, ...]) -> None:
    x0, y0, x1, y1 = box
    dash = 5
    x = x0
    while x < x1:
        draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=2)
        draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=2)
        x += dash * 2
    y = y0
    while y < y1:
        draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=2)
        draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=2)
        y += dash * 2


def _hatch(draw: ImageDraw.ImageDraw, box: tuple[float, ...], color: tuple[int, ...]) -> None:
    x0, y0, x1, y1 = box
    step = 8
    offset = 0.0
    while x0 + offset - (y1 - y0) < x1:
        ax, ay = x0 + offset, y0
        bx, by = x0 + offset - (y1 - y0), y1
        # Clip the diagonal to the box.
        if ax > x1:
            ay += ax - x1
            ax = x1
        if bx < x0:
            by -= x0 - bx
            bx = x0
        if ay <= y1 and by >= y0:
            draw.line([(ax, ay), (bx, by)], fill=color, width=1)
        offset += step


def _state(mode: Mode, segment: Segment, t: float) -> str:
    if t >= segment.end:
        return "done"
    if t >= segment.start:
        return "running"
    waiting = mode.waiting(t)
    # In manual rounds the whole task list of the next qubit waits.
    held = waiting is not None and waiting.qid == segment.qid
    return "waiting" if held and (mode.name == MANUAL or waiting == segment) else "queued"


Color = tuple[int, int, int]
Label = tuple[float, float, str, Color, Color]


def _draw_lane(
    draw: ImageDraw.ImageDraw, mode: Mode, lane: int, top: float, t: float
) -> list[Label]:
    """Draw the tasks of one MUX and return the labels to draw on top."""
    y0 = _bar_top(top, lane)
    y1 = y0 + LANE_H
    labels: list[Label] = []
    named = ""
    for segment in mode.lane(lane):
        box = (_x(segment.start) + 1, y0, _x(segment.end) - 1, y1)
        state = _state(mode, segment, t)
        color = {"done": DONE, "running": RUNNING, "waiting": WAITING}.get(state, QUEUED)
        plate = DONE_BG if state == "done" else WHITE
        if state == "done":
            draw.rectangle(box, fill=DONE_BG, outline=DONE, width=2)
        elif state == "running":
            draw.rectangle(box, fill=WHITE)
            progress = (box[0], y0, _x(t), y1)
            if progress[2] > progress[0]:
                draw.rectangle(progress, fill=RUNNING_BG)
                _hatch(draw, progress, RUNNING)
            draw.rectangle(box, outline=RUNNING, width=3)
        else:
            _dashed_rect(draw, box, color)
        text = TASKS[segment.task][1]
        width = draw.textlength(text, font=F_SMALL)
        labels.append(((box[0] + box[2] - width) / 2, y0 + (LANE_H - 14) / 2, text, color, plate))
        # The qubit's name on a tab above the first of its tasks in a row.
        if segment.qid != named:
            labels.append((_x(segment.start) + 2, y0 - TAB_H, segment.qid, color, WHITE))
        named = segment.qid
    return labels


def _draw_label(draw: ImageDraw.ImageDraw, label: Label) -> None:
    # Text sits on a white plate so it stays readable over the hatch and the playhead.
    tx, ty, text, color, plate = label
    width = draw.textlength(text, font=F_SMALL)
    draw.rectangle((tx - 2, ty - 1, tx + width + 2, ty + 14), fill=plate)
    draw.text((tx, ty), text, font=F_SMALL, fill=color)


def _draw_waits(draw: ImageDraw.ImageDraw, mode: Mode, lane: int, top: float, t: float) -> None:
    """Show a MUX that is idle because its next task waits for the other MUX."""
    y0 = _bar_top(top, lane)
    for done, following in pairwise(mode.lane(lane)):
        if following.start > done.end and t > done.end:
            box = (_x(done.end) + 1, y0 + 4, _x(min(t, following.start)), y0 + LANE_H - 4)
            draw.rectangle(box, fill=WAITING_BG)
            _hatch(draw, box, WAITING)


def _lane_readout(mode: Mode, lane: int, t: float) -> tuple[str, tuple[int, int, int]]:
    """Return the MUX's current activity as (qubit and task or state, color)."""
    for segment in mode.running(t):
        if segment.lane == lane:
            return f"{segment.qid} {segment.name}", RUNNING
    waiting = mode.waiting(t)
    if waiting is not None and waiting.lane == lane:
        return f"{waiting.qid} waits", WAITING
    pending = [segment for segment in mode.lane(lane) if segment.start > t]
    return (f"{pending[0].qid} queued", QUEUED) if pending else ("all done", DONE)


def _status(mode: Mode, t: float) -> str:
    running = sorted(mode.running(t), key=lambda s: (-s.task, s.qid))
    if not running:
        return f"All four qubits done at t = {max(s.end for s in mode.segments):g}"
    waiting = mode.waiting(t)
    first = running[0]
    if waiting is not None and mode.name == MANUAL:
        return (
            f"{waiting.qid} waits for round 2: {first.qid}, now on {first.name}, "
            "must finish its whole task list"
        )
    if waiting is not None:
        return f"{waiting.qid} waits to start {waiting.name}: {first.qid} is still on {first.name}"
    names = {segment.qid: segment.name for segment in running}
    if mode.name == WAVEFRONT and "Q1" in names and "Q8" in names:
        return f"Q1 started when Q0 finished; Q8 is still on {names['Q8']}"
    if len(running) == 1:
        return f"{first.qid} runs {first.name}; the other qubits wait their turn or are done"
    last = running[1]
    if first.task != last.task:
        return f"{first.qid} is on {first.name} while {last.qid} is on {last.name}"
    return f"{first.qid} and {last.qid} both on {first.name}"


def render(t: float) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)
    draw.text((16, 10), "Scheduling policies and manual rounds", font=F_TITLE, fill=INK)
    draw.text(
        (16, 38),
        "MUX0: Q0, Q1    MUX2: Q8, Q9    Both MUXes in the same box stage.",
        font=F_TEXT,
        fill=MUTED,
    )
    draw.text(
        (16, 58),
        "Each qubit runs its own list in order: CheckRabi, then CreateHPIPulse, then CheckT1.",
        font=F_TEXT,
        fill=INK,
    )
    # Time axis.
    axis_y = HEADER - 10
    for tick in range(T_END + 1):
        x = _x(tick)
        draw.line([(x, axis_y), (x, axis_y + 6)], fill=MUTED, width=1)
        if tick % 5 == 0:
            draw.text((x - 4, axis_y - 16), str(tick), font=F_SMALL, fill=MUTED)
    draw.text((16, axis_y - 16), "time (illustrative)", font=F_SMALL, fill=MUTED)

    labels: list[Label] = []
    playhead: list[tuple[float, float]] = []
    for index, mode in enumerate(MODES):
        top = HEADER + index * PANEL
        bottom = top + PANEL - 8
        draw.rectangle((6, top, WIDTH - 6, bottom), outline=GRID, width=1)
        draw.text((16, top + 6), mode.name, font=F_HEAD, fill=INK)
        name_width = draw.textlength(mode.name, font=F_HEAD)
        draw.text((28 + name_width, top + 8), mode.rule, font=F_TEXT, fill=MUTED)
        lanes_top = top + TITLE_H
        lanes_bottom = _bar_top(top, len(LANES) - 1) + LANE_H
        for tick in range(T_END + 1):
            draw.line([(_x(tick), lanes_top), (_x(tick), lanes_bottom)], fill=GRID, width=1)
        for lane, (mux, _) in enumerate(LANES):
            y = _bar_top(top, lane)
            draw.text((16, y - TAB_H + 1), mux, font=F_HEAD, fill=INK)
            readout, color = _lane_readout(mode, lane, t)
            draw.text((16, y + 9), readout, font=F_SMALL, fill=color)
        for at, label in mode.stages:
            x = _x(at)
            y = lanes_top - 2
            while at > 0 and y < lanes_bottom + 4:
                draw.line([(x, y), (x, min(y + 5, lanes_bottom + 4))], fill=INK, width=2)
                y += 9
            draw.text((x + (6 if at > 0 else 2), lanes_bottom + 5), label, font=F_SMALL, fill=INK)
        for lane in range(len(LANES)):
            _draw_waits(draw, mode, lane, top, t)
            labels.extend(_draw_lane(draw, mode, lane, top, t))
        draw.text((16, bottom - 24), _status(mode, t), font=F_TEXT, fill=INK)
        playhead.append((lanes_top, lanes_bottom + 4))

    # Playhead across the lanes of every panel, under the bar labels.
    x = _x(t)
    for y0, y1 in playhead:
        draw.line([(x, y0), (x, y1)], fill=PLAYHEAD, width=2)
    for label in labels:
        _draw_label(draw, label)
    label = f"t = {t:g}"
    width = draw.textlength(label, font=F_SMALL)
    lx = min(max(x - width / 2, X0), X1 - width)
    draw.rectangle((lx - 3, axis_y - 17, lx + width + 3, axis_y - 2), fill=PLAYHEAD)
    draw.text((lx, axis_y - 16), label, font=F_SMALL, fill=WHITE)

    # Legend and caption.
    ly = HEADER + len(MODES) * PANEL + 4
    lx = 16.0
    for short, name in ((short, name) for name, short in TASKS):
        draw.text((lx, ly), short, font=F_TEXT, fill=INK)
        lx += draw.textlength(short, font=F_TEXT)
        text = f" = {name}"
        draw.text((lx, ly), text, font=F_TEXT, fill=MUTED)
        lx += draw.textlength(text, font=F_TEXT) + 26
    ly += 26
    entries = (
        ("not started", QUEUED, "dashed"),
        ("waiting for the other MUX", WAITING, "wait"),
        ("running", RUNNING, "running"),
        ("done", DONE, "done"),
    )
    lx = 16.0
    for text, color, kind in entries:
        box = (lx, ly, lx + 30, ly + 16)
        if kind == "dashed":
            _dashed_rect(draw, box, color)
        elif kind == "wait":
            draw.rectangle(box, fill=WAITING_BG)
            _hatch(draw, box, color)
        elif kind == "running":
            draw.rectangle(box, fill=RUNNING_BG)
            _hatch(draw, box, color)
            draw.rectangle(box, outline=color, width=2)
        else:
            draw.rectangle(box, fill=DONE_BG, outline=color, width=2)
        draw.text((lx + 38, ly + 1), text, font=F_TEXT, fill=INK)
        lx += 38 + draw.textlength(text, font=F_TEXT) + 26
    draw.text(
        (16, ly + 28),
        "Illustrative task list and timing, not a measured benchmark. The scheduler chooses "
        "the actual order.",
        font=F_SMALL,
        fill=MUTED,
    )
    draw.text(
        (16, ly + 46),
        "A manual round waits for every qubit's whole task list, and round for each task. None "
        "synchronizes pulses.",
        font=F_SMALL,
        fill=MUTED,
    )
    return image


# (time, hold in ms). Pauses sit on the moments that tell the modes apart: Q0 on
# CreateHPIPulse while Q8 is on CheckRabi (1.5), the round policy waiting for Q9 (2.5), Q1
# started or waiting while Q8 is on CheckT1 (3.5), round 2 starting (5), and each finishing.
# Time of the still poster shown before the editor help plays the GIF: the modes
# already differ, with Q1 started by the scheduler and waiting for its round.
POSTER_T = 3.5
HOLDS = {0.0: 1500, 1.5: 2600, 2.5: 2200, 3.5: 3000, 5.0: 2000, 8.0: 1400, 9.0: 1400, 15.0: 3200}


def timeline() -> list[tuple[float, int]]:
    steps = [round(i * 0.5, 1) for i in range(int(T_END / 0.5) + 1)]
    return [(t, HOLDS.get(t, 240)) for t in steps]


def _check() -> None:
    """Fail fast if the timeline drifts from the totals the docs table states."""
    assert DURATION == {"Q0": 3, "Q1": 4, "Q8": 5, "Q9": 3}, DURATION
    ends = {mode.name: max(s.end for s in mode.segments) for mode in MODES}
    assert ends == {SERIAL: 15, WAVEFRONT: 8, ROUND: 8, MANUAL: 9}, ends


def build(output: Path, frames_dir: Path | None, ui_dir: Path | None) -> None:
    _check()
    frames = [(render(t), hold) for t, hold in timeline()]
    # One shared palette keeps colors stable between frames and the file small.
    palette_source = frames[len(frames) // 3][0].quantize(
        colors=48, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
    )
    quantized = [
        image.quantize(palette=palette_source, dither=Image.Dither.NONE) for image, _ in frames
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    quantized[0].save(
        output,
        save_all=True,
        append_images=quantized[1:],
        duration=[hold for _, hold in frames],
        loop=0,
        optimize=True,
        disposal=1,
    )
    if ui_dir is not None:
        ui_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(output, ui_dir / output.name)
        poster = render(POSTER_T).quantize(palette=palette_source, dither=Image.Dither.NONE)
        poster.save(ui_dir / f"{output.stem}-poster.png", optimize=True)
    if frames_dir is not None:
        frames_dir.mkdir(parents=True, exist_ok=True)
        for (t, _), (image, _) in zip(timeline(), frames, strict=True):
            image.save(frames_dir / f"t{t:04.1f}.png")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--frames", type=Path, default=None, help="Also write PNG frames here")
    parser.add_argument(
        "--ui-dir",
        type=Path,
        default=UI_DIR,
        help="Directory for the editor help copy of the GIF and its poster",
    )
    parser.add_argument("--no-ui", action="store_true", help="Skip the editor help assets")
    args = parser.parse_args()
    build(args.output, args.frames, None if args.no_ui else args.ui_dir)
    print(f"Wrote {args.output} ({args.output.stat().st_size / 1024:.0f} KiB)")


if __name__ == "__main__":
    main()
