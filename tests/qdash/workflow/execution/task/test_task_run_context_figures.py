"""Figure paths a task context records for figures a flow saves itself."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.workflow.execution.task.context import TaskRunContext

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_a_relative_savedir_is_recorded_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path in a record means the calibration data root, not the working directory."""
    monkeypatch.chdir(tmp_path)
    context = TaskRunContext(
        username="alice", execution_id="20261226-001", qids=["0"], calib_dir=str(tmp_path / "run")
    )
    context.state.ensure_task_exists("CheckRabi", "qubit", "0")

    context.save_figures(
        [b"\x89PNG\r\n\x1a\nPNG"], "CheckRabi", "qubit", savedir="figures", qid="0"
    )

    saved = tmp_path / "figures" / "CheckRabi_0_0.png"
    assert saved.is_file()
    assert context.get_task("CheckRabi", "qubit", "0").figure_path == [str(saved)]
