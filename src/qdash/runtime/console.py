"""Terminal output of ``qdash server``: the banner, startup steps, and the endpoint table.

Output goes through ``rich``. On a terminal the banner and the step markers are coloured;
when the stream is not a terminal, or ``NO_COLOR`` is set, a compact heading is written without
escape codes and the tables without borders, so logs and pipes stay plain.

Nothing here ever receives a credential: :class:`InstanceSummary` has no field for one, and
the callers build it from the instance state file, which stores none either.
``rich`` is imported inside the functions, so ``qdash --help`` does not load it.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from rich.console import Console
    from rich.progress import Progress
    from rich.text import Text

# Pixel adaptation of OQTOPUS team's oqtopus-normal_symbol, CC BY 4.0.
# https://github.com/oqtopus-team/artwork/blob/main/SVG/oqtopus-normal_symbol.svg
# https://creativecommons.org/licenses/by/4.0/
_SYMBOL = (
    "            RRRRRR",
    "           RR.....BB",
    "          R........BB",
    "         RR.......W.BB",
    "         R........W..B",
    " BBBB   ..........W.WB",
    "BBBBBBBRRR..........WB",
    "B...RRR  R...........B",
    "RRRR.BBBBR..........B",
    "RRR BBBRR .........BB",
    "   R..RR  .......BBB",
    "    RRR  BRRRBB.B",
    "      BBBRR  BR",
    "    BBBBRR  B R",
    "    BB  RR BB RR",
    "    BB  RR B  RR",
    "     BRRR  BB RR",
    "      RR    BBR",
)
_INK = {"R": "#ff405c", "B": "#6266ff", ".": "#423667", "W": "#ffffff"}
_WORDMARK = (
    "  ▄█████▄  ██████▄                  ██",
    " ██▀   ▀██ ██   ▀██  ▄████▄  ▄████▄ ██▄██▄",
    " ██     ██ ██    ██  ▄▄▄▄██ ██▄▄▄▄  ██▀  ██",
    " ██▄ ▄▄ ██ ██   ▄██ ██   ██  ▀▀▀▀██ ██   ██",
    "  ▀██████  ██████▀  ▀███▀██ ▀█████  ██   ██",
    "       ▀██",
)
_BANNER_COLOURS = ("#9baaff", "#86baff", "#70ccff", "#56dcf0", "#40e1d2", "#2dd4bf")
ACCENT = "#2dd4bf"

MODE_PERSISTENT = "local persistent"
MODE_EPHEMERAL = "local ephemeral (data deleted on exit)"
MODE_EXTERNAL = "external"


@dataclass(frozen=True)
class Endpoint:
    """One row of the services table: a service, where it listens, and its process."""

    service: str
    address: str
    pid: int | None = None
    state: str = ""


@dataclass(frozen=True)
class InstanceSummary:
    """What ``qdash server start`` and ``qdash server status`` show; never a credential."""

    mode: str
    endpoints: tuple[Endpoint, ...]
    paths: tuple[tuple[str, str], ...] = field(default_factory=tuple)


REDACTED = "***"
WHOLLY_REDACTED = "<redacted>"


def redact(text: str) -> str:
    """``text`` with URL credentials hidden: userinfo and every query value become ``***``.

    ``https://user:pw@host/api?token=t`` renders as ``https://***@host/api?token=***``; a
    bare ``user:pw@host:port`` address loses its userinfo too. Fragments are dropped.
    """
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    if "://" not in text:
        if "@" in text and " " not in text:
            return f"{REDACTED}@{text.rsplit('@', 1)[1]}"
        return text
    try:
        parts = urlsplit(text)
    except ValueError:
        return REDACTED
    netloc = parts.netloc
    if not netloc and (parts.scheme in {"http", "https"} or "@" in parts.path):
        # A malformed URL such as https:///user:pass@host puts the credentials in the path.
        return WHOLLY_REDACTED
    if "@" in netloc:
        netloc = f"{REDACTED}@{netloc.rsplit('@', 1)[1]}"
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(key, REDACTED) for key, _value in pairs], safe="*")
        if not pairs:
            query = REDACTED
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def use_colour(stream: IO[str]) -> bool:
    """Whether ``stream`` gets colour: a terminal, and ``NO_COLOR`` unset or empty."""
    if os.environ.get("NO_COLOR", ""):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def make_console(stream: IO[str] | None = None, *, colour: bool | None = None) -> Console:
    """A ``rich`` console on ``stream`` (stdout by default); plain unless ``colour``."""
    from rich.console import Console

    target = sys.stdout if stream is None else stream
    styled = use_colour(target) if colour is None else colour
    return Console(
        file=target,
        force_terminal=styled,
        no_color=not styled,
        color_system="truecolor" if styled else None,
        highlight=False,
        soft_wrap=True,
        emoji=False,
    )


def _escape(text: str) -> str:
    from rich.markup import escape

    return escape(text)


def _styled(console: Console) -> bool:
    return console.is_terminal and not console.no_color


def _symbol_row(top: str, bottom: str) -> Text:
    """Pack two pixel rows into one terminal line, leaving empty pixels transparent."""
    from itertools import zip_longest

    from rich.text import Text

    line = Text()
    for upper, lower in zip_longest(top, bottom, fillvalue=" "):
        if upper == " ":
            line.append(" " if lower == " " else "▄", style=_INK.get(lower))
        elif lower == " " or upper == lower:
            line.append("▀" if lower == " " else "█", style=_INK[upper])
        else:
            line.append("▀", style=f"{_INK[upper]} on {_INK[lower]}")
    return line


def _checkout_revision() -> str | None:
    """Show the running commit separately from releases tagged on the main branch."""
    import re

    from qdash.runtime.server import checkout_root

    root = checkout_root()
    if root is None or not (root / ".git").exists():
        return None
    try:
        from git import Repo
        from git.exc import GitError
    except ImportError:
        return None

    try:
        with Repo(root) as repo:
            head = repo.git.rev_parse("--short=9", "HEAD", kill_after_timeout=2)
            # Release tags need not be ancestors of develop, so git describe can lag behind.
            tags = repo.git.tag(
                "--list",
                "--sort=-version:refname",
                "--format=%(refname:strip=2)",
                "v[0-9]*",
                kill_after_timeout=2,
            )
    except (GitError, OSError, ValueError):
        return None
    latest = next(
        (tag for tag in tags.splitlines() if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)), None
    )
    return f"HEAD {head} · latest tag {latest}" if latest else f"HEAD {head}"


def print_banner(console: Console, version: str, subtitle: str = "", *, dev: bool = False) -> None:
    """Keep the logo and metadata together when the terminal has room."""
    from rich.text import Text

    styled = _styled(console)
    release = f"v{version}" if version and version != "unknown" else ""
    if dev:
        release = _checkout_revision() or release
    caption = "qubit calibration platform"
    indent = 2
    width = max(map(len, _SYMBOL)) + 3
    details = (caption, release, subtitle)
    console.print()
    if styled and console.width >= indent + width + max(map(len, (*_WORDMARK, *details))):
        rows = [
            Text(line, style=colour)
            for line, colour in zip(_WORDMARK, _BANNER_COLOURS, strict=True)
        ]
        rows.extend((Text(caption, style="dim"), Text(release, style=ACCENT), Text(subtitle)))
        for top, bottom, label in zip(_SYMBOL[::2], _SYMBOL[1::2], rows, strict=True):
            mark = _symbol_row(top, bottom)
            if label:
                mark.pad_right(width - mark.cell_len)
                mark.append(label)
            console.print(Text(" " * indent) + mark)
    else:
        heading = Text("  QDash", style=f"bold {ACCENT}" if styled else "")
        if release:
            heading.append(f"  {release}")
        console.print(heading, soft_wrap=False)
        if subtitle:
            console.print(Text("  " + subtitle), soft_wrap=False)
    console.print()


def _marker(console: Console, kind: str) -> str:
    if _styled(console):
        return {
            "step": f"[bold {ACCENT}]\u203a[/]",
            "ok": "[bold green]✓[/]",
            "warn": "[bold yellow]![/]",
            "fail": "[bold red]✗[/]",
        }[kind]
    return _escape({"step": "[..]", "ok": "[ok]", "warn": "[!!]", "fail": "[xx]"}[kind])


def startup_progress(console: Console, message: str) -> Progress | None:
    """Show elapsed time for a step whose duration and download size are unknown."""
    if not _styled(console) or not console.is_interactive:
        return None
    from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

    progress = Progress(
        " ",
        SpinnerColumn(style=ACCENT),
        TextColumn("{task.description}", markup=False),
        TimeElapsedColumn(),
        console=console,
        transient=True,
        redirect_stdout=False,
        redirect_stderr=False,
    )
    progress.add_task(message, total=None)
    progress.start()
    return progress


def step(console: Console, message: str) -> None:
    """A startup or shutdown step that has begun."""
    console.print(f"  {_marker(console, 'step')} {_escape(message)}")


def ok(console: Console, message: str, detail: str = "") -> None:
    """A step that completed, with an optional dimmed detail such as an address."""
    suffix = ""
    detail = redact(detail)
    if detail:
        suffix = f"  [dim]{_escape(detail)}[/]" if _styled(console) else f"  {_escape(detail)}"
    console.print(f"  {_marker(console, 'ok')} {_escape(message)}{suffix}")


def warn(console: Console, message: str) -> None:
    """A step that completed with a caveat."""
    console.print(f"  {_marker(console, 'warn')} {_escape(message)}")


def fail(console: Console, message: str) -> None:
    """A step that failed; the caller then rolls back and exits non-zero."""
    console.print(f"  {_marker(console, 'fail')} {_escape(message)}")


def print_dev_summary(
    console: Console,
    summary: InstanceSummary,
    *,
    home: str,
    login: str,
    demo: str | None,
    persistent: bool = False,
) -> None:
    """Show public links for a dev server. Full details stay in server status."""
    from rich.style import Style
    from rich.text import Text

    ok(console, "QDash is running", "Hot reload on")
    console.print()
    styled = _styled(console)
    for endpoint in summary.endpoints:
        if endpoint.service.startswith("Web UI"):
            url = redact(endpoint.address)
            prompt = Text("  Open QDash in your browser  ", style="bold" if styled else "")
            link = Style(color=ACCENT, bold=True, underline=True, link=url) if styled else None
            prompt.append(url, style=link)
            console.print(prompt)
            console.print()
            break
    for endpoint in summary.endpoints:
        label = "Prefect" if endpoint.service == "Prefect server" else endpoint.service
        if label in {"API", "Prefect", "Remote MCP"}:
            line = f"  {label:<12} {redact(endpoint.address)}"
            console.print(Text(line, style="dim" if styled else ""))
    if demo is not None:
        console.print(f"  Demo         {_escape(demo)}")
    console.print()
    console.print(f"  Home         {_escape(home)}")
    console.print(f"  Admin login  {_escape(login)} under Home")
    console.print("  Logs         logs/ under Home")
    console.print()
    if persistent:
        console.print("  Press Ctrl-C to stop. Your data stays in this lab.")
    else:
        console.print("  Press Ctrl-C to stop and delete this temporary instance.")
    console.print()


def print_summary(console: Console, summary: InstanceSummary, *, title: str = "") -> None:
    """The mode, the services table (address, PID, state), and the data and log paths."""
    from rich import box
    from rich.padding import Padding
    from rich.table import Table

    styled = _styled(console)
    if title:
        console.print(f"  [bold {ACCENT}]{_escape(title)}[/]" if styled else f"  {_escape(title)}")
    console.print(f"  Mode  {_escape(summary.mode)}")
    console.print()

    has_state = any(endpoint.state for endpoint in summary.endpoints)
    table = Table(
        box=box.ROUNDED if styled else None,
        show_edge=styled,
        header_style=f"bold {ACCENT}" if styled else "",
        border_style="dim" if styled else "",
        pad_edge=styled,
        padding=(0, 1),
    )
    table.add_column("Service", no_wrap=True)
    # Fold rather than truncate: a narrow terminal must still show every endpoint in full.
    table.add_column("Address", overflow="fold", no_wrap=False, style="bold" if styled else "")
    table.add_column("PID", justify="right", no_wrap=True)
    if has_state:
        table.add_column("State", no_wrap=True)
    for endpoint in summary.endpoints:
        row = [
            _escape(endpoint.service),
            _escape(redact(endpoint.address)),
            "-" if endpoint.pid is None else str(endpoint.pid),
        ]
        if has_state:
            row.append(_state_cell(endpoint.state, styled=styled))
        table.add_row(*row)
    console.print(Padding(table, (0, 0, 0, 2), expand=False))

    if summary.paths:
        console.print()
        width = max(len(label) for label, _ in summary.paths)
        for label, value in summary.paths:
            name = _escape(f"{label:<{width}}")
            console.print(
                f"  [dim]{name}[/]  {_escape(value)}" if styled else f"  {name}  {_escape(value)}"
            )
    console.print()


def _state_cell(state: str, *, styled: bool) -> str:
    if not styled:
        return _escape(state)
    colour = {"running": "green", "stopped": "red", "unknown": "yellow"}.get(state, "")
    return f"[{colour}]{_escape(state)}[/]" if colour else _escape(state)
