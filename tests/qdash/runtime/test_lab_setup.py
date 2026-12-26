"""Lab installs are isolated from the checkout's tooling and each other."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from qdash.runtime import lab_setup

if TYPE_CHECKING:
    from collections.abc import Mapping


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator", "tergite_emulator", "laboneq"])
def test_worker_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    def create_env(cmd: list[str], *, cwd: Path, env: Mapping[str, str], check: bool) -> None:
        assert cwd == lab_setup.ROOT
        assert check
        assert "VIRTUAL_ENV" not in env
        python = Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin/python"
        assert python.is_relative_to(tmp_path)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.touch()

    run = Mock(side_effect=create_env)
    monkeypatch.setattr(lab_setup.subprocess, "run", run)
    monkeypatch.setattr(lab_setup.shutil, "which", lambda _: "/tools/uv")
    record = lab_setup.backends()[backend]
    python = lab_setup.install(tmp_path, record)
    assert lab_setup.install(tmp_path, record) == python
    sync = run.call_args_list[0].args[0]
    assert "--locked" in sync
    assert sync[sync.index("--python") + 1] == record.worker_python
    if backend.startswith("qubex"):
        assert sync[-3:] == [record.package, "--extra", "worker"]
        run.assert_called_once()
    else:
        assert run.call_count == 2
        install = run.call_args_list[1].args[0]
        assert str(python) in install
        assert f"{lab_setup.ROOT / record.source}[worker]" in install
        assert ("--build-constraints" in install) == (backend == "laboneq")


def test_filter_and_select() -> None:
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("emul\x1b[B\r")
        assert lab_setup.choose_backend(lab_setup.backends()) == "qubex_emulator"
