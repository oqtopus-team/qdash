"""Tests for calibration directory creation."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from qdash.workflow.engine.runner import ExecutionRunner


def test_create_directories_creates_only_backend_neutral_directories(tmp_path: Path) -> None:
    """The runner leaves the note and classifier directories to the backends that use them."""
    calib_data_path = tmp_path / "executions" / "exec-1"
    runner = object.__new__(ExecutionRunner)
    runner.config = cast(
        "Any",
        SimpleNamespace(
            calib_data_path=str(calib_data_path),
            classifier_dir=str(tmp_path / "shared" / "classifier"),
        ),
    )

    runner._create_directories()

    assert sorted(p.name for p in calib_data_path.iterdir()) == ["calib", "fig", "task"]
    assert not (tmp_path / "shared").exists()
