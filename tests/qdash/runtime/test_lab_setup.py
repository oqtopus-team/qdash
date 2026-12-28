"""Lab installs are isolated from the checkout's tooling and each other."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from qdash.runtime import lab_setup
from qdash.runtime.instance import (
    InstanceLayout,
    instance_lock,
    lock_is_held,
    read_venv_metadata,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


@pytest.fixture
def uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Stand in for uv: create the environment's Python and check what every call inherits."""
    monkeypatch.setenv("VIRTUAL_ENV", "/checkout/.venv")
    monkeypatch.setenv("UV_PYTHON", "/mise/python3.11")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")

    def create_env(cmd: list[str], *, cwd: Path, env: Mapping[str, str], check: bool) -> None:
        assert cwd == lab_setup.ROOT
        assert check
        assert "VIRTUAL_ENV" not in env
        assert "UV_PYTHON" not in env
        assert env["UV_PYTHON_DOWNLOADS"] == "automatic"
        assert env["UV_PROJECT_ENVIRONMENT"] == str(tmp_path / "venv")
        layout = InstanceLayout(tmp_path)
        assert lock_is_held(layout)
        assert read_venv_metadata(layout)["state"] == "installing"
        assert read_venv_metadata(layout)["fingerprint"] == ""
        python = layout.venv_python
        python.parent.mkdir(parents=True, exist_ok=True)
        python.touch()

    run = Mock(side_effect=create_env)
    monkeypatch.setattr(lab_setup.subprocess, "run", run)
    monkeypatch.setattr(lab_setup.shutil, "which", lambda _: "/tools/uv")
    return run


def _leftover(home: Path) -> Path:
    """A file that survives a sync in place but not a new environment."""
    path = home / "venv/leftover"
    path.touch()
    return path


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator", "tergite_emulator", "laboneq"])
def test_worker_install(tmp_path: Path, uv: Mock, backend: str) -> None:
    record = lab_setup.backends()[backend]
    python = lab_setup.install(tmp_path, record)
    assert python == InstanceLayout(tmp_path).venv_python
    calls = uv.call_count
    assert lab_setup.install(tmp_path, record) == python
    assert uv.call_count == calls
    metadata = json.loads((tmp_path / "venv/.qdash-venv.json").read_text())
    fingerprint = metadata.pop("fingerprint")
    assert fingerprint
    assert metadata == {
        "state": "ready",
        "backend": backend,
        "package": record.package,
        "worker_python": record.worker_python,
        "checkout": str(lab_setup.ROOT),
    }
    assert not lock_is_held(InstanceLayout(tmp_path))
    venv, sync, *plugin = [call.args[0] for call in uv.call_args_list]
    assert venv[1:2] + venv[-2:] == ["venv", record.worker_python, str(tmp_path / "venv")]
    assert "--locked" in sync
    assert sync[sync.index("--python") + 1] == record.worker_python
    if backend.startswith("qubex"):
        assert sync[-3:] == [record.package, "--extra", "worker"]
        assert plugin == []
    else:
        [install] = plugin
        assert str(python) in install
        assert f"{lab_setup.ROOT / record.source}[worker]" in install
        assert ("--build-constraints" in install) == (backend == "laboneq")


@pytest.mark.parametrize("change", ["backend", "worker_python", "interrupted", "corrupt"])
def test_incompatible_environment_is_replaced(tmp_path: Path, uv: Mock, change: str) -> None:
    record = lab_setup.backends()["qubex"]
    lab_setup.install(tmp_path, record)
    leftover = _leftover(tmp_path)
    metadata = InstanceLayout(tmp_path).venv_metadata_file
    if change == "backend":
        record = lab_setup.backends()["qubex_emulator"]
    elif change == "worker_python":
        record = record.model_copy(update={"worker_python": "3.13"})
    elif change == "interrupted":
        metadata.write_text(metadata.read_text().replace("ready", "installing"))
    else:
        metadata.write_text("[")
    lab_setup.install(tmp_path, record)
    assert not leftover.exists()
    assert [call.args[0][1] for call in uv.call_args_list] == ["venv", "sync"] * 2
    saved = json.loads(metadata.read_text())
    assert (saved["backend"], saved["worker_python"]) == (record.id, record.worker_python)


def test_lock_change_syncs_in_place(
    tmp_path: Path, uv: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = lab_setup.backends()["qubex"]
    lab_setup.install(tmp_path, record)
    leftover = _leftover(tmp_path)
    monkeypatch.setattr(lab_setup, "_fingerprint", lambda _: "changed")
    lab_setup.install(tmp_path, record)
    assert [call.args[0][1] for call in uv.call_args_list] == ["venv", "sync", "sync"]
    assert leftover.exists()
    assert read_venv_metadata(InstanceLayout(tmp_path))["fingerprint"] == "changed"


@pytest.mark.parametrize("installed", [False, True], ids=["first", "update"])
def test_failed_install_is_marked_and_repaired(
    tmp_path: Path, uv: Mock, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    record = lab_setup.backends()["qubex"]
    if installed:
        lab_setup.install(tmp_path, record)
        monkeypatch.setattr(lab_setup, "_fingerprint", lambda _: "changed")
    create_env = uv.side_effect

    def fail_after_creating(*args: Any, **kwargs: Any) -> None:
        create_env(*args, **kwargs)
        raise subprocess.CalledProcessError(1, "uv")

    uv.side_effect = fail_after_creating
    with pytest.raises(subprocess.CalledProcessError):
        lab_setup.install(tmp_path, record)
    layout = InstanceLayout(tmp_path)
    assert read_venv_metadata(layout)["state"] == "installing"
    assert not lock_is_held(layout)
    leftover = _leftover(tmp_path)
    uv.side_effect = create_env
    lab_setup.install(tmp_path, record)
    assert read_venv_metadata(layout)["state"] == "ready"
    assert not leftover.exists()


def test_environment_of_the_user_is_never_touched(tmp_path: Path, uv: Mock) -> None:
    python = InstanceLayout(tmp_path).venv_python
    python.parent.mkdir(parents=True)
    python.write_text("mine")
    with pytest.raises(ValueError, match="not created by mise run lab"):
        lab_setup.install(tmp_path, lab_setup.backends()["qubex"])
    assert python.read_text() == "mine"
    assert [path.name for path in tmp_path.iterdir()] == ["venv"]
    uv.assert_not_called()


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_locked_instance_keeps_its_environment(tmp_path: Path, uv: Mock, backend: str) -> None:
    lab_setup.install(tmp_path, lab_setup.backends()["qubex"])
    leftover = _leftover(tmp_path)
    calls = uv.call_count
    with (
        instance_lock(InstanceLayout(tmp_path)),
        pytest.raises(ValueError, match="is running, or its Python environment"),
    ):
        lab_setup.install(tmp_path, lab_setup.backends()[backend])
    assert leftover.exists()
    assert uv.call_count == calls


def test_filter_and_select() -> None:
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("emul\x1b[B\r")
        assert lab_setup.choose_backend(lab_setup.backends()) == "qubex_emulator"
