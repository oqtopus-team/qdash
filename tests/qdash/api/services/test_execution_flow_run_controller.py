"""Execution services drive flow runs through an injected ``FlowRunController``."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from qdash.api.lib.errors import (
    ConflictError,
    OperationFailedError,
    PermissionDeniedError,
    ValidationError,
)
from qdash.api.services.execution import cancellation, reconciliation
from qdash.api.services.execution.cancellation import cancel_flow_run
from qdash.api.services.orchestration import FlowRunController, FlowRunSnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID


class _FakeFlowRuns:
    """An in-memory flow run controller that records what it was asked to do."""

    def __init__(
        self,
        runs: dict[UUID, FlowRunSnapshot] | None = None,
        *,
        read_error: Exception | None = None,
    ) -> None:
        self._runs = runs or {}
        self._read_error = read_error
        self.cancelled: list[UUID] = []
        self.state_reads: list[tuple[list[str], float]] = []

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        if self._read_error is not None:
            raise self._read_error
        return self._runs[flow_run_id]

    async def request_cancellation(self, flow_run_id: UUID) -> None:
        self.cancelled.append(flow_run_id)

    def read_flow_run_states(
        self, flow_run_ids: Sequence[str], *, timeout: float
    ) -> dict[str, str | None]:
        self.state_reads.append((list(flow_run_ids), timeout))
        return {
            str(run_id): run.state
            for run_id, run in self._runs.items()
            if str(run_id) in flow_run_ids
        }

    def request_cancellation_blocking(self, flow_run_id: UUID, *, timeout: float) -> None:
        self.cancelled.append(flow_run_id)

    def read_flow_run_error_logs(
        self, flow_run_id: str, *, timeout: float, limit: int = 10
    ) -> list[str]:
        return []


def _snapshot(run_id: UUID, state: str | None, project_id: str = "proj-1") -> FlowRunSnapshot:
    return FlowRunSnapshot(
        id=run_id, deployment_id=None, parameters={"project_id": project_id}, state=state
    )


def test_fake_satisfies_the_protocol() -> None:
    controller: FlowRunController = _FakeFlowRuns()

    assert controller.read_flow_run_states([], timeout=1.0) == {}


@pytest.fixture
def marked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def mark(*, project_id: str, flow_run_id: str) -> None:
        calls.append((project_id, flow_run_id))

    monkeypatch.setattr(cancellation, "mark_executions_cancelling_by_flow_run_id", mark)
    return calls


@pytest.mark.asyncio
async def test_cancel_requests_cancellation_and_marks_executions(
    marked: list[tuple[str, str]],
) -> None:
    run_id = uuid.uuid4()
    controller = _FakeFlowRuns({run_id: _snapshot(run_id, "RUNNING")})

    response = await cancel_flow_run(str(run_id), "proj-1", controller)

    assert response.status == "cancelling"
    assert controller.cancelled == [run_id]
    assert marked == [("proj-1", str(run_id))]


@pytest.mark.asyncio
async def test_cancel_refuses_another_projects_run(marked: list[tuple[str, str]]) -> None:
    run_id = uuid.uuid4()
    controller = _FakeFlowRuns({run_id: _snapshot(run_id, "RUNNING", project_id="other")})

    with pytest.raises(PermissionDeniedError):
        await cancel_flow_run(str(run_id), "proj-1", controller)

    assert controller.cancelled == []
    assert marked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["COMPLETED", None])
async def test_cancel_refuses_a_run_that_is_not_active(
    marked: list[tuple[str, str]], state: str | None
) -> None:
    run_id = uuid.uuid4()
    controller = _FakeFlowRuns({run_id: _snapshot(run_id, state)})

    with pytest.raises(ConflictError, match=f"current state is '{state or 'UNKNOWN'}'"):
        await cancel_flow_run(str(run_id), "proj-1", controller)

    assert controller.cancelled == []


@pytest.mark.asyncio
async def test_cancel_rejects_a_malformed_id_before_reading() -> None:
    controller = _FakeFlowRuns(read_error=AssertionError("must not be read"))

    with pytest.raises(ValidationError):
        await cancel_flow_run("not-a-uuid", "proj-1", controller)


@pytest.mark.asyncio
async def test_cancel_reports_an_unreachable_orchestrator() -> None:
    controller = _FakeFlowRuns(read_error=RuntimeError("down"))

    with pytest.raises(OperationFailedError) as exc_info:
        await cancel_flow_run(str(uuid.uuid4()), "proj-1", controller)

    assert exc_info.value.code == "execution_cancel_failed"
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_read_flow_run_states_uses_the_reconcile_timeout() -> None:
    run_id = uuid.uuid4()
    controller = _FakeFlowRuns({run_id: _snapshot(run_id, "FAILED")})

    states = reconciliation.read_flow_run_states([str(run_id)], controller)

    assert states == {str(run_id): "FAILED"}
    assert controller.state_reads == [([str(run_id)], reconciliation.RECONCILE_TIMEOUT_SECONDS)]
