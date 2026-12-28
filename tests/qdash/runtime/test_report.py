"""The addresses ``--json``, ``--ready-file``, and ``server status --json`` report."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.runtime.binaries.vite import VITE_SERVICE
from qdash.runtime.instance import InstanceState, SupervisorError
from qdash.runtime.local.caddy import CADDY_SERVICE
from qdash.runtime.local.mcp import MCP_SERVICE
from qdash.runtime.local.report import (
    MAX_READY_FILE_BYTES,
    ReadyReport,
    instance_urls,
    prepare_ready_file,
    write_ready_file,
)
from qdash.runtime.processes import ProcessRecord

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.runtime.instance import InstanceLayout


def _state(services: dict[str, str], **values: Any) -> InstanceState:
    records = [ProcessRecord(name, 1, None, address) for name, address in services.items()]
    supervisor = ProcessRecord("Supervisor", 1, None)
    return InstanceState(
        "m", "/h", True, 0.0, supervisor, records, {"api": 80}, **values
    )  # fmt: skip


PREFECT = {"Prefect server": "http://127.0.0.1:42"}
VITE = {VITE_SERVICE: "http://127.0.0.1:57"}
CADDY = {CADDY_SERVICE: "http://127.0.0.1:80"}


@pytest.mark.parametrize(
    ("state", "ui", "prefect", "mcp"),
    [
        (_state(PREFECT | VITE | CADDY), "", "/prefect", None),
        (_state(PREFECT | CADDY), None, "/prefect", None),
        (_state(PREFECT | CADDY | {MCP_SERVICE: "x"}, ui=True), "", "/prefect", "/mcp"),
        (_state(CADDY, agent_mcp=True), None, None, "/mcp"),
    ],
    ids=["dev", "no-ui", "mcp", "agent-mcp"],
)
def test_caddy_serves_everything_on_the_public_port(
    state: InstanceState, ui: str | None, prefect: str | None, mcp: str | None
) -> None:
    def public(path: str | None) -> str | None:
        return None if path is None else f"http://127.0.0.1:80{path}"

    assert instance_urls(state) == {
        "url": public(""),
        "api_url": public("/api"),
        "ui_url": public(ui),
        "prefect_url": public(prefect),
        "mcp_url": public(mcp),
    }


def test_without_a_proxy_each_service_has_its_own_address() -> None:
    urls = instance_urls(_state(PREFECT | VITE, host="::1"))
    assert urls == {
        "url": "http://[::1]:80",
        "api_url": "http://[::1]:80/api",
        "ui_url": "http://127.0.0.1:57",
        "prefect_url": "http://127.0.0.1:42",
        "mcp_url": None,
    }


REPORT: dict[str, Any] = dict.fromkeys(ReadyReport.__annotations__)


def _prepare_error(path: Path, layout: InstanceLayout) -> str:
    with pytest.raises(SupervisorError) as exc:
        prepare_ready_file(path, layout)
    return str(exc.value)


def test_only_an_earlier_report_is_removed(tmp_path: Path, layout: InstanceLayout) -> None:
    path = tmp_path / "ready.json"
    prepare_ready_file(path, layout)
    path.touch()
    prepare_ready_file(path, layout)
    assert path.exists(), "an empty file, as mktemp makes, keeps its name reserved"
    path.write_text(json.dumps(REPORT))
    prepare_ready_file(path, layout)
    assert not path.exists()

    for text in ("my notes", "{}", "[]", json.dumps({**REPORT, "extra": 1})):
        path.write_text(text)
        assert "is not a ready report" in _prepare_error(path, layout)
        assert path.read_text() == text


def test_a_large_file_that_starts_blank_is_kept(tmp_path: Path, layout: InstanceLayout) -> None:
    path = tmp_path / "ready.json"
    content = b" " * MAX_READY_FILE_BYTES + b"notes"
    path.write_bytes(content)
    assert "too large" in _prepare_error(path, layout)
    with pytest.raises(SupervisorError, match="too large"):
        write_ready_file(path, layout, cast("ReadyReport", REPORT))
    assert path.read_bytes() == content


@pytest.mark.parametrize("target", ["report", "missing"])
def test_a_linked_ready_file_is_refused(
    tmp_path: Path, layout: InstanceLayout, target: str
) -> None:
    victim, path = tmp_path / "victim", tmp_path / "ready.json"
    if target == "report":
        victim.write_text(json.dumps(REPORT))
    path.symlink_to(victim)
    assert "symbolic link" in _prepare_error(path, layout)
    with pytest.raises(SupervisorError, match="symbolic link"):
        write_ready_file(path, layout, cast("ReadyReport", REPORT))
    assert path.is_symlink()
    assert victim.exists() == (target == "report")


def test_a_ready_file_that_is_no_regular_file_is_refused(
    tmp_path: Path, layout: InstanceLayout
) -> None:
    os.mkfifo(tmp_path / "fifo")
    assert "not a regular file" in _prepare_error(tmp_path / "fifo", layout)
    assert "not a regular file" in _prepare_error(tmp_path, layout)


@pytest.mark.parametrize(
    "name",
    ["run/server.json", "run/server.lock", "run/ready.json", "config/admin-credentials.json",
     "config/mongo-credentials.json", "logs/server.log", ".env", "venv"],
)  # fmt: skip
def test_the_files_of_the_instance_are_protected(
    tmp_path: Path, layout: InstanceLayout, name: str
) -> None:
    linked_home = tmp_path / "alias"
    linked_home.symlink_to(layout.home)
    for path in (layout.home / name, linked_home / name):
        assert "a file of the instance" in _prepare_error(path, layout)
    prepare_ready_file(layout.home / "ready.json", layout)


def test_a_ready_file_is_private_and_ignores_a_planted_temporary_link(
    tmp_path: Path, layout: InstanceLayout
) -> None:
    victim, path = tmp_path / "victim", tmp_path / "ready.json"
    victim.write_text("keep")
    (tmp_path / f".ready.json.{os.getpid()}.tmp").symlink_to(victim)
    write_ready_file(path, layout, cast("ReadyReport", REPORT))
    assert json.loads(path.read_text()) == REPORT
    assert path.stat().st_mode & 0o777 == 0o600
    assert victim.read_text() == "keep"
    assert len(list(tmp_path.glob(".ready.json.*"))) == 1, "no temporary file is left"

    path.write_text("someone else's")
    with pytest.raises(SupervisorError, match="another program"):
        write_ready_file(path, layout, cast("ReadyReport", REPORT))
