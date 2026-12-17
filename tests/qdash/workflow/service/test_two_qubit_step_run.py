"""Tests for the run shared by the two-qubit steps."""

from unittest.mock import MagicMock

import pytest

from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.steps import two_qubit
from qdash.workflow.service.steps.pipeline import StepContext
from qdash.workflow.service.steps.two_qubit import TwoQubit


def _step(*, manual: bool) -> TwoQubit:
    if manual:
        return TwoQubit(
            execution_mode="manual",
            rounds=[[("0", "1")]],
            tasks=[TaskCall(name="CheckBellState")],
        )
    return TwoQubit(tasks=[TaskCall(name="CheckBellState")])


@pytest.fixture(autouse=True)
def _logger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(two_qubit, "get_run_logger", MagicMock)


@pytest.mark.parametrize("manual", [True, False])
def test_records_stage_and_builds_result(monkeypatch: pytest.MonkeyPatch, manual: bool) -> None:
    raw = {"0-1": {"status": "success"}}
    step = _step(manual=manual)
    monkeypatch.setattr(step, "_run_manual", lambda *a: raw)
    monkeypatch.setattr(step, "_run_automatic", lambda *a: raw)
    session = MagicMock()

    result = step._run(session, MagicMock(), StepContext(), MagicMock())

    assert result.step_id == "two_qubit"
    assert result.successful_couplings() == ["0-1"]
    session.record_stage_result.assert_called_once_with("two_qubit", raw)


def test_no_automatic_pair_returns_empty_result_without_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step = _step(manual=False)
    monkeypatch.setattr(step, "_run_automatic", lambda *a: None)
    session = MagicMock()

    result = step._run(session, MagicMock(), StepContext(), MagicMock())

    assert result.step_id == "two_qubit"
    assert result.couplings == {}
    session.record_stage_result.assert_not_called()
