"""Tests for grouping a chip's executions under their calibration sessions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from qdash.api.services.calibration_session import groups as module
from qdash.api.services.calibration_session.agent_execution_links import ChipLinks

if TYPE_CHECKING:
    import pytest


def test_an_execution_without_a_start_sorts_before_started_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note = {"calibration_run_id": "run-1"}
    executions: list[dict[str, Any]] = [
        {"execution_id": "late", "start_at": datetime(2026, 12, 1, 2, tzinfo=UTC), "note": note},
        {"execution_id": "early", "start_at": datetime(2026, 12, 1, 1, tzinfo=UTC), "note": note},
        {"execution_id": "unstarted", "start_at": None, "note": note},
    ]
    monkeypatch.setattr(
        module.MongoCalibrationSessionRepository,
        "list_chip_rows",
        lambda *_: [{"calibration_session_id": "cs-1"}],
    )
    monkeypatch.setattr(
        module.children,
        "list_chip_session_runs",
        lambda *_: [{"run_id": "run-1", "calibration_session_id": "cs-1"}],
    )
    monkeypatch.setattr(module.children, "list_chip_run_executions", lambda *_: executions)

    groups = module.resolve_chip_calibration_groups("proj-1", "chip-1", ChipLinks())

    assert [entry.execution_id for entry in groups.run_executions["run-1"]] == [
        "unstarted",
        "early",
        "late",
    ]
