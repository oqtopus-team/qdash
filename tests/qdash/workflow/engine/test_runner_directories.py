"""Tests for calibration directory creation."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from qdash.workflow.engine.runner import ExecutionRunner


def test_create_directories_creates_classifier_parents(tmp_path: Path) -> None:
    """A project's first classifier directory creates the full shared path."""
    runner = object.__new__(ExecutionRunner)
    runner.config = cast(
        "Any",
        SimpleNamespace(
            calib_data_path=str(tmp_path / "executions" / "exec-1"),
            classifier_dir=str(tmp_path / "shared" / "classifier"),
        ),
    )

    runner._create_directories()

    assert (tmp_path / "shared" / "classifier").is_dir()
