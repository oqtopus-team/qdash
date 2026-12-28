"""Plugin management targets the invoking environment and trusted source packages."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qdash.cli import main as cli
from qdash.cli import plugin as plugin_cli
from qdash.common.plugins import catalog as plugin_catalog


@pytest.fixture
def run_uv(monkeypatch: pytest.MonkeyPatch) -> Mock:
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(plugin_cli.shutil, "which", lambda _: "/tools/uv")
    monkeypatch.setattr(plugin_cli.subprocess, "run", run)
    monkeypatch.setattr(sys, "prefix", "/test/venv")
    monkeypatch.setattr(plugin_cli, "entry_points", lambda **_: [])
    return run


@pytest.mark.parametrize("action", ["list", "doctor"])
def test_inspect(action: str, capsys: pytest.CaptureFixture[str]) -> None:
    flags = ["--check-modules"] if action == "doctor" else []
    status = cli.main(["plugin", action, "--json", *flags])
    report = json.loads(capsys.readouterr().out)
    assert "plugins" in report
    assert status == (1 if action == "doctor" and not report["ok"] else 0)


@pytest.mark.parametrize("name", ["qibocal_emulator", "qibocal-emulator", "qdash-qibocal-emulator"])
def test_install_worker(name: str, run_uv: Mock) -> None:
    assert cli.main(["plugin", "install", name, "--worker"]) == 0
    cmd = run_uv.call_args.args[0]
    assert cmd[:-1] == ["/tools/uv", "pip", "install", "--python", sys.executable]
    assert cmd[-1].endswith("/plugins/qdash-qibocal-emulator[worker]")


def test_install_emulator_includes_local_dependency(run_uv: Mock) -> None:
    assert cli.main(["plugin", "install", "qubex_emulator"]) == 0
    paths = run_uv.call_args.args[0][-2:]
    assert paths[0].endswith("/plugins/qdash-qubex")
    assert paths[1].endswith("/plugins/qdash-qubex-emulator")


def test_invalid_targets(run_uv: Mock) -> None:
    assert cli.main(["plugin", "install", "missing"]) == 1
    assert cli.main(["plugin", "install", "slack", "--worker"]) == 1
    assert cli.main(["plugin", "uninstall", "app"]) == 1
    with pytest.raises(SystemExit, match="2"):
        cli.main(["plugin", "install", "../untrusted"])
    run_uv.assert_not_called()


def test_uninstall(monkeypatch: pytest.MonkeyPatch, run_uv: Mock) -> None:
    entries = [
        SimpleNamespace(name=name, dist=SimpleNamespace(name="qdash-" + name.replace("_", "-")))
        for name in ("qubex", "qubex_emulator")
    ]
    monkeypatch.setattr(plugin_cli, "entry_points", lambda **_: entries)
    assert cli.main(["plugin", "uninstall", "qubex"]) == 1
    run_uv.assert_not_called()
    run_uv.return_value.returncode = 7
    assert cli.main(["plugin", "uninstall", "qubex_emulator"]) == 7
    run_uv.assert_called_once_with(
        ["/tools/uv", "pip", "uninstall", "--python", sys.executable, "qdash-qubex-emulator"],
        check=False,
    )


def test_available_reports_sources_without_loading_plugins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], run_uv: Mock
) -> None:
    entries = [
        SimpleNamespace(
            name="slack",
            dist=SimpleNamespace(
                name="qdash-slack",
                version="0.1",
                read_text=lambda _: '{"dir_info":{"editable":true}}',
            ),
        ),
        SimpleNamespace(name="other", dist=SimpleNamespace(version="2", read_text=lambda _: None)),
    ]
    monkeypatch.setattr(plugin_cli, "entry_points", lambda **_: entries)
    assert cli.main(["plugin", "list", "--available", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["slack"]["source"] == "editable"
    assert rows["slack"]["installed"] == "0.1"
    assert rows["other"] == {"source": "unknown", "installed": "2"}
    assert "checkout" in rows["qm"]
    assert "installed" not in rows["qm"]
    assert cli.main(["plugin", "install", "slack"]) == 1
    run_uv.assert_not_called()


def test_index_requires_explicit_version(run_uv: Mock) -> None:
    assert cli.main(["plugin", "install", "slack", "--from-index", "latest"]) == 1
    assert cli.main(["plugin", "install", "app", "--from-index", "1"]) == 1
    run_uv.assert_not_called()
    assert cli.main(["plugin", "install", "slack", "--from-index", "0.1.0"]) == 0
    assert run_uv.call_args.args[0][-4:] == [
        "--no-sources",
        "--reinstall-package",
        "qdash-slack",
        "qdash-slack==0.1.0",
    ]


def test_wheel_catalog_matches_checkout(monkeypatch: pytest.MonkeyPatch, run_uv: Mock) -> None:
    assert plugin_catalog.load_catalog(None) == plugin_catalog.load_catalog(
        Path(__file__).resolve().parents[3]
    )
    monkeypatch.setattr(plugin_cli, "_checkout", lambda _: None)
    assert cli.main(["plugin", "list", "--available"]) == 0
    assert cli.main(["plugin", "install", "qm"]) == 1
    run_uv.assert_not_called()


def test_update_uses_registered_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], run_uv: Mock
) -> None:
    dist = SimpleNamespace(name="qdash-slack", version="0.9", read_text=lambda _: None)
    monkeypatch.setattr(
        plugin_cli, "entry_points", lambda **_: [SimpleNamespace(name="slack", dist=dist)]
    )
    record = plugin_catalog.PluginRecord(
        id="slack",
        package="qdash-slack",
        version="0.11",
        published_version="0.10",
        source="plugins/qdash-slack",
    )
    monkeypatch.setattr(
        plugin_cli, "load_catalog", lambda root=None: plugin_catalog.Catalog(plugins=[record])
    )
    assert cli.main(["plugin", "list", "--outdated", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["slack"]
    assert row["published_update"] == "0.10"
    assert row["checkout_update"] == "0.11"
    command = ["plugin", "update", "slack", "--from-index", "registered"]
    assert cli.main(command) == 0
    assert run_uv.call_args.args[0][-1] == "qdash-slack==0.10"
    dist.version = "0.11"
    assert cli.main(command) == 0
    run_uv.assert_called_once()


def test_mismatched_manifest_is_rejected(tmp_path: Path, run_uv: Mock) -> None:
    directory = tmp_path / "plugins" / "qdash-slack"
    directory.mkdir(parents=True)
    (directory / "pyproject.toml").write_text(
        '[project]\nname = "qdash-slack"\nversion = "1"\n'
        '[project.entry-points."qdash.plugins"]\nother = "other:PLUGIN"\n'
    )
    assert cli.main(["plugin", "install", "slack", "--source", str(tmp_path)]) == 1
    run_uv.assert_not_called()
