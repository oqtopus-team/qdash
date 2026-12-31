"""Tests for calibration directory creation."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from qdash.workflow.execution.runner import ExecutionRunner


def test_create_directories_creates_only_backend_neutral_directories(tmp_path: Path) -> None:
    """The runner creates the shared data parents but leaves backend directories to backends."""
    calib_data_path = tmp_path / "executions" / "exec-1"
    runner = object.__new__(ExecutionRunner)
    runner.config = cast(
        "Any",
        SimpleNamespace(
            calib_data_path=str(calib_data_path),
            shared_data_dir=str(tmp_path / "shared"),
        ),
    )

    runner._create_directories()

    assert sorted(p.name for p in calib_data_path.iterdir()) == ["calib", "fig", "task"]
    assert (tmp_path / "shared").is_dir()
    assert list((tmp_path / "shared").iterdir()) == []
