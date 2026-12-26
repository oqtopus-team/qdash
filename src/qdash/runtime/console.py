"""Terminal output of ``qdash server``: the banner, startup steps, and the endpoint table.

Output goes through ``rich``. On a terminal the banner and the step markers are coloured;
when the stream is not a terminal, or ``NO_COLOR`` is set, the same text is written without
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

BANNER = (
    " ██████╗ ██████╗  █████╗ ███████╗██╗  ██╗",
    "██╔═══██╗██╔══██╗██╔══██╗██╔════╝██║  ██║",
    "██║   ██║██║  ██║███████║███████╗███████║",
    "██║▄▄ ██║██║  ██║██╔══██║╚════██║██╔══██║",
    "╚██████╔╝██████╔╝██║  ██║███████║██║  ██║",
    " ╚══▀▀═╝ ╚═════╝ ╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝",
)
_BANNER_COLOURS = ("#22d3ee", "#22d3ee", "#2dd4bf", "#2dd4bf", "#14b8a6", "#0d9488")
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


def print_banner(console: Console, version: str, subtitle: str = "") -> None:
    """The QDash wordmark, the version, and an optional subtitle such as the mode."""
    from rich.text import Text

    console.print()
    styled = _styled(console)
    for line, colour in zip(BANNER, _BANNER_COLOURS, strict=True):
        console.print(Text("  " + line, style=f"bold {colour}" if styled else ""))
    caption = Text("  qubit calibration platform", style="dim" if styled else "")
    if version and version != "unknown":
        caption.append(f"  v{version}", style=f"bold {ACCENT}" if styled else "")
    console.print(caption)
    if subtitle:
        console.print(Text("  " + subtitle, style="dim" if styled else ""))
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
    console: Console, summary: InstanceSummary, *, home: str, login: str, demo: str | None
) -> None:
    """Show the public links for a temporary dev server. Full details stay in server status."""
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
