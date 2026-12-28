"""Async run handlers keep synchronous database and file work off the event loop."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from qdash.api.routers import calibration_run
from qdash.api.routers.task_result import re_execute_task_result
from qdash.api.schemas.calibration_run import (
    ExecuteCalibrationSpecRequest,
    ValidateCalibrationSpecResponse,
)
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.launch_origin import LaunchSource, ReportedLaunchOrigin
from qdash.datamodel.run import RunIdentity
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

DISPATCHED = ExecuteFlowResponse(
    execution_id="exec-1",
    flow_run_id="flow-run-1",
    flow_run_url="http://prefect/runs/flow-run/flow-run-1",
    qdash_ui_url="http://qdash/execution/exec-1",
    message="started",
)
IDENTITY = RunIdentity(calibration_session_id="cs-1", run_id="cpr-1")


def _stub(**attrs: Any) -> Any:
    return SimpleNamespace(**attrs)


def _on_event_loop_thread() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class _Ledger:
    """Validates, dispatches, and answers like the run ledger, recording nothing."""

    def __init__(self, _sessions: object) -> None:
        pass

    async def launch(
        self, *, validate: Any, dispatch: Any, response: Any, **_: Any
    ) -> SimpleNamespace:
        validated = validate()
        dispatched = await dispatch(validated, IDENTITY)
        return SimpleNamespace(
            response=response(validated, dispatched),
            calibration_session_id=IDENTITY.calibration_session_id,
            run_id=IDENTITY.run_id,
            replayed=False,
        )


@pytest.mark.asyncio
async def test_execute_spec_records_the_launch_in_a_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bool, dict[str, Any]]] = []

    def record(**kwargs: Any) -> None:
        calls.append((_on_event_loop_thread(), kwargs))

    monkeypatch.setattr(calibration_run, "RunLedger", _Ledger)
    monkeypatch.setattr(calibration_run, "record_run_launch", record)
    origin = ReportedLaunchOrigin(source=LaunchSource.AGENT_TOOL, tool="qdash_run_calibration")
    validated = ValidateCalibrationSpecResponse(
        valid=True, backend_name="qubex_emulator", spec={"name": "p"}
    )

    response = await calibration_run.execute_calibration_spec(
        request=ExecuteCalibrationSpecRequest(
            chip_id="chip-1", spec={"name": "p"}, reported_origin=origin
        ),
        ctx=_stub(project_id="project-1", user=_stub(username="alice")),
        service=_stub(validate=lambda **_: validated),
        flows=_stub(execute_calibration_spec=AsyncMock(return_value=DISPATCHED)),
        sessions=_stub(),
    )

    assert response.flow_run_id == "flow-run-1"
    assert len(calls) == 1
    on_loop, kwargs = calls[0]
    assert on_loop is False
    assert kwargs["reported_origin"] == origin
    assert kwargs["dispatched"] == DISPATCHED


@pytest.mark.asyncio
async def test_re_execute_reads_the_source_and_task_definition_in_worker_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread = threading.get_ident()
    threads: dict[str, int] = {}
    doc = SimpleNamespace(
        username="alice",
        name="CheckRabi",
        qid="0",
        chip_id="",
        execution_id="exec-1",
        tags=[],
        input_parameters={},
        run_parameters={},
    )

    def run() -> SimpleNamespace:
        threads["find_one"] = threading.get_ident()
        return doc

    def list_task_info(*_args: object, **_kwargs: object) -> object:
        threads["task_definition"] = threading.get_ident()
        raise LookupError("stop after the definition was read")

    monkeypatch.setattr(
        TaskResultHistoryDocument, "find_one", lambda *_args: SimpleNamespace(run=run)
    )

    with pytest.raises(LookupError):
        await re_execute_task_result(
            task_id="task-1",
            ctx=_stub(project_id="project-1", user=_stub(username="alice")),
            service=_stub(find_task_result=TaskResultService.find_task_result),
            flow_service=_stub(),
            task_file_service=_stub(list_task_info=list_task_info),
            sessions=_stub(),
            parameter_overrides={"run": {"shots": 1}},
        )

    assert set(threads) == {"find_one", "task_definition"}
    assert loop_thread not in threads.values()
