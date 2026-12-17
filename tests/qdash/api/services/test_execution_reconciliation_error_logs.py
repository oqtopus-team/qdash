"""Reconciliation reports why a flow run crashed or failed, from its Prefect error logs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from qdash.api.services.execution.reconciliation import (
    RECONCILE_TIMEOUT_SECONDS,
    reconcile_with_prefect,
)
from tests.qdash.api.services.test_execution_service import (
    _make_execution,
    _make_task,
    _reload_execution,
    _reload_task,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from qdash.api.services.orchestration import FlowRunController, FlowRunSnapshot

_IMPORT_FAILURE = """Unexpected exception encountered when trying to load flow
Traceback (most recent call last):
  File "/tmp/ONE.py", line 17, in <module>
    from qdash.calibration import (
ImportError: OneQubitCheck was removed in pipeline spec v3

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "prefect/engine.py", line 112, in <module>
prefect.exceptions.ScriptError: Script at 'ONE.py' encountered an exception
"""


class _FlowRuns:
    """A flow run controller with fixed run states and error logs."""

    def __init__(
        self,
        states: dict[str, str | None],
        logs: list[str] | None = None,
        *,
        log_error: Exception | None = None,
    ) -> None:
        self._states = states
        self._logs = logs or []
        self._log_error = log_error
        self.log_reads: list[tuple[str, float]] = []

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        raise NotImplementedError

    async def request_cancellation(self, flow_run_id: UUID) -> None:
        raise NotImplementedError

    def read_flow_run_states(
        self, flow_run_ids: Sequence[str], *, timeout: float
    ) -> dict[str, str | None]:
        return {key: value for key, value in self._states.items() if key in flow_run_ids}

    def request_cancellation_blocking(self, flow_run_id: UUID, *, timeout: float) -> None:
        raise NotImplementedError

    def read_flow_run_error_logs(
        self, flow_run_id: str, *, timeout: float, limit: int = 10
    ) -> list[str]:
        self.log_reads.append((flow_run_id, timeout))
        if self._log_error is not None:
            raise self._log_error
        return self._logs


@pytest.mark.parametrize(
    ("state", "base_message"),
    [
        ("CRASHED", "Flow run crashed before the execution was closed"),
        ("FAILED", "Flow run failed before the execution was closed"),
    ],
)
def test_a_crashed_or_failed_run_reports_its_error_log(
    init_db: Any, state: str, base_message: str
) -> None:
    flow_run_id = str(uuid4())
    doc = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id}
    )
    _make_task(task_id="task-1", execution_id="exec-1", status="running")
    flow_runs = _FlowRuns(
        {flow_run_id: state}, ["Process exited with status code 1", _IMPORT_FAILURE]
    )

    reconcile_with_prefect([doc], flow_runs)

    expected = f"{base_message}: ImportError: OneQubitCheck was removed in pipeline spec v3"
    assert flow_runs.log_reads == [(flow_run_id, RECONCILE_TIMEOUT_SECONDS)]
    assert doc.status == "failed"
    assert doc.message == expected
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert (reloaded.status, reloaded.message) == ("failed", expected)


def test_an_unreadable_error_log_still_closes_the_execution(init_db: Any) -> None:
    flow_run_id = str(uuid4())
    doc = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id}
    )
    _make_task(task_id="task-1", execution_id="exec-1", status="running")
    flow_runs = _FlowRuns({flow_run_id: "CRASHED"}, log_error=TimeoutError("prefect timed out"))

    reconcile_with_prefect([doc], flow_runs)

    expected = "Flow run crashed before the execution was closed"
    assert doc.message == expected
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert (reloaded.status, reloaded.message) == ("failed", expected)
    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_the_fake_satisfies_the_protocol() -> None:
    controller: FlowRunController = _FlowRuns({})

    assert controller.read_flow_run_error_logs("run", timeout=1.0) == []


def test_an_empty_error_log_keeps_the_generic_message(init_db: Any) -> None:
    flow_run_id = str(uuid4())
    doc = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id}
    )

    reconcile_with_prefect([doc], _FlowRuns({flow_run_id: "CRASHED"}, ["  "]))

    assert doc.message == "Flow run crashed before the execution was closed"


@pytest.mark.parametrize(
    ("state", "status"),
    [("CANCELLED", "cancelled"), ("COMPLETED", "failed"), ("RUNNING", "running")],
)
def test_other_states_do_not_read_error_logs(init_db: Any, state: str, status: str) -> None:
    flow_run_id = str(uuid4())
    doc = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id}
    )
    flow_runs = _FlowRuns({flow_run_id: state}, [_IMPORT_FAILURE])

    reconcile_with_prefect([doc], flow_runs)

    assert flow_runs.log_reads == []
    assert doc.status == status
