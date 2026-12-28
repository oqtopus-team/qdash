"""The banner, step lines, and services table of ``qdash server``, on a terminal and in a pipe."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

from qdash.runtime import console as ui
from qdash.runtime.local.runner import ConsoleReporter

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("failed", [False, True])
def test_startup_progress_releases_the_terminal(failed: bool) -> None:
    stream = io.StringIO()
    console = ui.make_console(stream, colour=True)
    console.is_interactive = True
    reporter = ConsoleReporter(console, starting=True)
    try:
        reporter.step("Resolving caddy")
        reporter.step("Downloading caddy")
        if failed:
            reporter.fail("Download failed")
        else:
            reporter.ok("Downloaded caddy")
        assert reporter.progress is None
        output = stream.getvalue()
        assert "Downloading caddy" in output
        assert "0:00:" in output
        assert ("Download failed" if failed else "Downloaded caddy") in output
    finally:
        reporter.stop_progress()


def test_plain_startup_has_no_spinner() -> None:
    stream = io.StringIO()
    reporter = ConsoleReporter(ui.make_console(stream, colour=False), starting=True)
    reporter.step("Starting Prefect")
    reporter.ok("Prefect ready")
    assert stream.getvalue() == "  [..] Starting Prefect\n  [ok] Prefect ready\n"


def _summary() -> ui.InstanceSummary:
    return ui.InstanceSummary(
        mode=ui.MODE_EPHEMERAL,
        endpoints=(
            ui.Endpoint("Web UI", "http://127.0.0.1:5715", 101),
            ui.Endpoint("API", "http://127.0.0.1:5715/api", 101),
            ui.Endpoint("Prefect server", "http://127.0.0.1:4200", 102),
            ui.Endpoint("MongoDB", "127.0.0.1:27018", 103),
            ui.Endpoint("QDash worker", "pool user-flows-pool", 104),
        ),
        paths=(("Home", "/tmp/qdash [home]"), ("Logs", "/tmp/qdash/logs")),
    )


def test_dev_summary_shows_the_home_once_and_keeps_service_details_in_status() -> None:
    stream = io.StringIO()
    ui.print_dev_summary(
        ui.make_console(stream, colour=False),
        _summary(),
        home="/tmp/qdash [home]",
        login="config/admin-credentials.json",
        demo="simulated chip",
    )
    output = stream.getvalue()
    assert output.count("/tmp/qdash [home]") == 1
    assert "Open QDash in your browser  http://127.0.0.1:5715\n" in output
    assert output.index("Open QDash") < output.index("API")
    assert "\x1b" not in output
    assert "http://127.0.0.1:4200" in output
    assert "config/admin-credentials.json" in output
    assert "simulated chip" in output
    assert "Ctrl-C" in output
    assert "MongoDB" not in output
    assert "QDash worker" not in output


def test_dev_summary_only_links_the_web_ui() -> None:
    stream = io.StringIO()
    ui.print_dev_summary(
        ui.make_console(stream, colour=True),
        _summary(),
        home="/tmp/home",
        login="config/admin-credentials.json",
        demo=None,
    )
    output = stream.getvalue()
    assert ";http://127.0.0.1:5715\x1b" in output
    assert ";http://127.0.0.1:5715/api" not in output
    assert ";http://127.0.0.1:4200" not in output


def _render(*, colour: bool, states: bool = False) -> str:
    stream = io.StringIO()
    console = ui.make_console(stream, colour=colour)
    ui.print_banner(console, "1.2.3", ui.MODE_PERSISTENT)
    ui.step(console, "Starting MongoDB 9.0.8")
    ui.ok(console, "MongoDB ready", "127.0.0.1:27018  0.5s")
    ui.warn(console, "slow")
    ui.fail(console, "port [5715] in use")
    summary = _summary()
    if states:
        endpoints = tuple(
            ui.Endpoint(e.service, e.address, e.pid, "running") for e in summary.endpoints
        )
        summary = ui.InstanceSummary(summary.mode, endpoints, summary.paths)
    ui.print_summary(console, summary, title="QDash is running")
    return stream.getvalue()


@pytest.mark.parametrize(("width", "art"), [(80, True), (48, False)])
def test_banner_fits_terminal(width: int, art: bool) -> None:
    from rich.text import Text

    stream = io.StringIO()
    console = ui.make_console(stream, colour=True)
    console.width = width
    ui.print_banner(console, "1.2.3", ui.MODE_EPHEMERAL)
    output = Text.from_ansi(stream.getvalue()).plain
    assert ("█" in output) is art
    assert ("qubit calibration platform" if art else "QDash") in output
    assert "v1.2.3" in output
    assert ui.MODE_EPHEMERAL in output
    assert all(len(line) <= width and line == line.rstrip() for line in output.splitlines())


def test_plain_output_has_no_escape_codes_and_keeps_every_value() -> None:
    out = _render(colour=False)
    assert "\x1b[" not in out
    assert "QDash  v1.2.3" in out
    assert "█" not in out
    assert "v1.2.3" in out
    for marker in ("[..] Starting MongoDB 9.0.8", "[ok] MongoDB ready", "[!!] slow"):
        assert marker in out
    assert "[xx] port [5715] in use" in out
    for value in (
        "http://127.0.0.1:5715/api",
        "http://127.0.0.1:4200",
        "127.0.0.1:27018",
        "pool user-flows-pool",
        "/tmp/qdash [home]",
        ui.MODE_EPHEMERAL,
    ):
        assert value in out
    assert not any(line != line.rstrip() for line in out.splitlines())


def test_plain_table_has_no_borders() -> None:
    out = _render(colour=False)
    assert "╭" not in out
    assert "│" not in out


def test_terminal_output_is_coloured_with_a_bordered_table() -> None:
    out = _render(colour=True, states=True)
    assert "\x1b[" in out
    assert "╭" in out
    assert "✓" in out
    assert "running" in out


def test_no_color_disables_colour_even_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        @override
        def isatty(self) -> bool:
            return True

    monkeypatch.setenv("NO_COLOR", "1")
    assert ui.use_colour(Tty()) is False
    monkeypatch.setenv("NO_COLOR", "")
    assert ui.use_colour(Tty()) is True
    assert ui.use_colour(io.StringIO()) is False


def test_state_column_only_when_states_are_known() -> None:
    assert "State" not in _render(colour=False)
    assert "State" in _render(colour=False, states=True)


def test_summary_cannot_carry_a_credential() -> None:
    """The summary types have no credential field; status output is built from them."""
    fields = set(ui.InstanceSummary.__dataclass_fields__) | set(ui.Endpoint.__dataclass_fields__)
    assert not {name for name in fields if "pass" in name or "secret" in name or "token" in name}


LEAKY_URL = "https://review-user:review-password@prefect.example/api?token=secret#frag"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (LEAKY_URL, "https://***@prefect.example/api?token=***"),
        ("http://127.0.0.1:4200", "http://127.0.0.1:4200"),
        ("http://h/api?a=1&b=2", "http://h/api?a=***&b=***"),
        ("mongo-user:mongo-pass@db.example:27017", "***@db.example:27017"),
        ("127.0.0.1:27018", "127.0.0.1:27018"),
        ("https:user:pass@host/api", "***@host/api"),
        ("pool user-flows-pool", "pool user-flows-pool"),
    ],
)
def test_redact(text: str, expected: str) -> None:
    assert ui.redact(text) == expected


@pytest.mark.parametrize("colour", [False, True])
def test_rendered_addresses_hide_url_credentials(colour: bool) -> None:
    stream = io.StringIO()
    console = ui.make_console(stream, colour=colour)
    summary = ui.InstanceSummary(
        mode=ui.MODE_EXTERNAL, endpoints=(ui.Endpoint("Prefect (external)", LEAKY_URL),)
    )
    ui.print_summary(console, summary)
    ui.ok(console, "Prefect reachable", LEAKY_URL)
    out = stream.getvalue()
    assert "review-password" not in out
    assert "review-user" not in out
    assert "secret" not in out
    assert "prefect.example/api" in out


@pytest.mark.parametrize(
    "text",
    [
        "https:///user:pass@host/api",
        "http:///user:pass@host",
        "mongodb:///user:pass@host",
    ],
)
def test_malformed_urls_are_redacted_entirely(text: str) -> None:
    assert ui.redact(text) == ui.WHOLLY_REDACTED


@pytest.mark.parametrize("colour", [False, True])
def test_long_addresses_fold_instead_of_being_truncated(colour: bool) -> None:
    url = "http://127.0.0.1:5715/api/" + "segment-" * 12 + "END-OF-URL"
    stream = io.StringIO()
    console = ui.make_console(stream, colour=colour)
    console.width = 80
    summary = ui.InstanceSummary(
        mode=ui.MODE_PERSISTENT, endpoints=(ui.Endpoint("API", url, 4242, "running"),)
    )
    ui.print_summary(console, summary)
    out = stream.getvalue()
    assert "…" not in out
    assert "END-OF-URL" in out
    assert "http://127.0.0.1:5715/api/" in out
    assert all(len(line) <= 80 for line in out.splitlines() if "\x1b" not in line)
    folded = "".join(
        part
        for line in out.splitlines()
        for part in line.split()
        if "segment" in part or "END" in part
    )
    assert folded.replace("│", "").endswith("END-OF-URL")


def test_dev_banner_uses_worktree_head_and_latest_release_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from git import Actor, Repo

    monkeypatch.setattr("qdash.runtime.server.checkout_root", lambda: tmp_path)
    actor = Actor("Test", "test@example.com")
    with Repo.init(tmp_path) as repo:
        dev = repo.index.commit("develop", author=actor, committer=actor, skip_hooks=True)
        repo.create_tag("v1.9.9")
        repo.index.commit("release", author=actor, committer=actor, skip_hooks=True)
        repo.create_tag("v1.12.2")
        repo.create_tag("v2.0.0-rc1")
        repo.create_tag("sdk-v3.0.0")
        repo.head.reference = dev

    stream = io.StringIO()
    ui.print_banner(ui.make_console(stream, colour=False), "1.9.9.post1.dev42", dev=True)
    assert f"HEAD {dev.hexsha[:9]} · latest tag v1.12.2" in stream.getvalue()
    assert "1.9.9" not in stream.getvalue()


def test_dev_banner_handles_missing_git_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from git import Actor, Repo

    monkeypatch.setattr("qdash.runtime.server.checkout_root", lambda: tmp_path)
    stream = io.StringIO()
    ui.print_banner(ui.make_console(stream, colour=False), "1.2.3", dev=True)
    assert "v1.2.3" in stream.getvalue()
    with Repo.init(tmp_path) as repo:
        assert ui._checkout_revision() is None
        actor = Actor("Test", "test@example.com")
        head = repo.index.commit("base", author=actor, committer=actor, skip_hooks=True)
        assert ui._checkout_revision() == f"HEAD {head.hexsha[:9]}"


def test_lab_summary_keeps_the_data_and_highlights_the_ui() -> None:
    stream = io.StringIO()
    ui.print_dev_summary(
        ui.make_console(stream, colour=False),
        _summary(),
        home="/home/lab",
        login="config/admin-credentials.json",
        demo=None,
        persistent=True,
    )
    output = stream.getvalue()
    assert "Open QDash in your browser  http://127.0.0.1:5715" in output
    assert "data stays" in output
    assert "delete" not in output
    assert "config/admin-credentials.json" in output
