"""The ``qdash`` command line: parsing, ``qdash version``, and the qdash-sdk hand-off."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qdash.runtime import cli
from qdash.runtime.server import ServerOptions
from qdash.runtime.worker import WorkerOptions
from qdash.workflow import start_worker


@pytest.fixture(autouse=True)
def _isolated_path_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands write these variables to os.environ; restore them after each test.

    ``delenv(raising=False)`` alone records nothing for an unset variable, so a value the
    command sets would outlive the test; ``setenv`` first records the original state.
    """
    for name in ("QDASH_CONFIG_DIR", "QDASH_LOG_DIR", "CALIB_DATA_PATH", "QDASH_HOME"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _run_module(code: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this interpreter with fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=cwd
    )


def test_help_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for command in ("server", "worker", "version", "config"):
        assert command in out


@pytest.mark.parametrize(
    ("argv", "options"),
    [
        (["server", "start", "--help"], ("--host", "--port", "--workers", "--reload")),
        (["server", "start", "--help"], ("--skip-migrations", "--config-dir", "--log-dir")),
        (["server", "start", "--help"], ("--ui", "--no-ui", "--ui-dir")),
        (["worker", "start", "--help"], ("--pool", "--role", "--backend-only")),
        (["worker", "start", "--help"], ("--config-dir", "--log-dir", "--calib-data-dir")),
    ],
)
def test_start_help_lists_options(
    argv: list[str], options: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for option in options:
        assert option in out


@pytest.mark.parametrize(
    "argv",
    [[], ["bogus"], ["server"], ["server", "stop"], ["worker", "start", "--role", "nope"]],
)
def test_invalid_command_lines_are_usage_errors(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == cli.EXIT_USAGE
    assert "usage: qdash" in capsys.readouterr().err


def test_version_prints_versions_and_plugins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "qdash_version", lambda: "9.8.7")
    monkeypatch.setattr(cli, "plugin_names", lambda: ["qdash-qubex", "qdash-slack"])
    assert cli.main(["version"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["QDash", "version:", "9.8.7"]
    assert lines[1].startswith("Python version:")
    assert lines[2].split(maxsplit=1) == ["Plugins:", "qdash-qubex, qdash-slack"]


def test_version_without_plugins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "plugin_names", list)
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.splitlines()[2].split() == ["Plugins:", "none"]


def test_plugin_names_read_entry_points_without_loading_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def entry_points(*, group: str) -> list[SimpleNamespace]:
        assert group == "qdash.plugins"
        return [SimpleNamespace(name=name) for name in ("slack", "qubex", "slack")]

    monkeypatch.setattr(cli, "entry_points", entry_points)
    assert cli.plugin_names() == ["qubex", "slack"]


def test_config_is_handed_to_the_sdk_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert cli.main(["config", "init", "--project-id", "p1"]) == 0
    path = tmp_path / "xdg" / "qdash" / "config.toml"
    assert 'project_id = "p1"' in path.read_text(encoding="utf-8")
    assert str(path) in capsys.readouterr().out


def test_config_help_is_the_sdk_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["config", "init", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: qdash config init")
    assert "--api-token-env" in out


def test_config_usage_error_keeps_the_sdk_status(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def sdk_main(argv: list[str]) -> int:
        received.append(argv)
        return 2

    monkeypatch.setattr(cli, "_sdk_main", sdk_main)
    assert cli.main(["config", "init", "--profile", ""]) == 2
    assert received == [["config", "init", "--profile", ""]]


def test_server_start_builds_options_and_applies_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)

    argv = [
        "server", "start", "--host", "192.0.2.10", "--port", "8080", "--workers", "3",
        "--skip-migrations", "--config-dir", "conf", "--log-dir", "logs",
        "--calib-data-dir", str(tmp_path / "calib"),
    ]  # fmt: skip
    assert cli.main(argv) == 0

    assert started == [
        ServerOptions(host="192.0.2.10", port=8080, workers=3, reload=False, skip_migrations=True)
    ]
    assert Path(os.environ["QDASH_CONFIG_DIR"]) == tmp_path.resolve() / "conf"
    assert Path(os.environ["QDASH_LOG_DIR"]) == tmp_path.resolve() / "logs"
    assert Path(os.environ["CALIB_DATA_PATH"]) == (tmp_path / "calib").resolve()


def test_server_start_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)
    assert cli.main(["server", "start"]) == 0
    assert started == [ServerOptions()]
    assert started[0].host == "127.0.0.1"


@pytest.mark.parametrize(
    ("argv", "ui", "ui_dir"),
    [
        ([], None, None),
        (["--ui"], True, None),
        (["--no-ui"], False, None),
        (["--ui-dir", "ui/dist"], None, Path("ui/dist")),
        (["--ui", "--ui-dir", "ui/dist"], True, Path("ui/dist")),
    ],
)
def test_server_start_ui_options(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], ui: bool | None, ui_dir: Path | None
) -> None:
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)
    assert cli.main(["server", "start", *argv]) == 0
    assert started == [ServerOptions(ui=ui, ui_dir=ui_dir)]


def test_server_start_reports_a_missing_ui(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["server", "start", "--ui-dir", str(tmp_path / "missing"), "--skip-migrations"]
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "holds no built UI" in capsys.readouterr().err


def test_server_start_reports_invalid_options(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["server", "start", "--reload", "--workers", "2"]) == cli.EXIT_USAGE
    assert "--reload" in capsys.readouterr().err


def test_worker_start_forwards_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    started: list[WorkerOptions] = []
    monkeypatch.setattr("qdash.runtime.worker.start_worker", started.append)

    argv = ["worker", "start", "--pool", "lab-pool", "--backend-only", "--config-dir", "conf"]
    assert cli.main(argv) == 0

    assert started == [WorkerOptions(pool="lab-pool", role=None, backend_only=True)]
    assert Path(os.environ["QDASH_CONFIG_DIR"]) == tmp_path.resolve() / "conf"


def test_worker_roles_match_the_worker() -> None:
    assert cli.WORKER_ROLES == start_worker._ROLES


def test_entrypoint_exits_with_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "main", lambda: 3)
    with pytest.raises(SystemExit) as exc:
        cli.entrypoint()
    assert exc.value.code == 3


def test_entrypoint_turns_an_interrupt_into_status_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted() -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "main", interrupted)
    with pytest.raises(SystemExit) as exc:
        cli.entrypoint()
    assert exc.value.code == cli.EXIT_INTERRUPTED


def test_import_and_version_load_no_server_or_workflow_code(tmp_path: Path) -> None:
    """A fresh interpreter: the test session itself has already imported those modules."""
    code = (
        "import contextlib, io, json, sys\n"
        "from qdash.runtime import cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    cli.main(['version'])\n"
        "heavy = ('qdash.api', 'qdash.workflow', 'qdash.dbmodel', 'qdash.sdk', 'uvicorn',"
        " 'prefect', 'fastapi', 'pymongo')\n"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if any(m == h or m.startswith(h + '.') for h in heavy))))\n"
    )
    loaded = json.loads(_run_module(code, tmp_path).stdout)
    assert loaded == []


def test_python_m_runs_the_command_from_any_directory(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "qdash.runtime", "--help"],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert result.stdout.startswith("usage: qdash")
