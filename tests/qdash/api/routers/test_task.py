"""Tests for task API routes."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from qdash.api.routers.task import quick_run_task
from qdash.api.routers.task_result import re_execute_task_result
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.schemas.task import QuickRunTaskRequest
from qdash.api.schemas.task_file import ListTaskInfoResponse, TaskInfo
from qdash.api.services.calibration_session_service import PipelineDispatch
from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.run import RunIdentity
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

PLACEHOLDER = ExecuteFlowResponse(
    execution_id="flow-run-0",
    flow_run_id="flow-run-0",
    flow_run_url="http://prefect/runs/flow-run/flow-run-0",
    qdash_ui_url="http://qdash/execution/flow-run-0",
    message="started",
)


class _Sessions:
    """Records nothing: validates, then dispatches with a fixed run identity.

    Stands in for the run ledger, which ``launch_run`` builds from the sessions it is given.
    """

    identity = RunIdentity(calibration_session_id="cs-test", run_id="cpr-test")

    async def launch(self, *, validate: Any, dispatch: Any, **_: Any) -> PipelineDispatch:
        dispatched = await dispatch(validate(), self.identity)
        response = dispatched if isinstance(dispatched, ExecuteFlowResponse) else PLACEHOLDER
        return PipelineDispatch(
            response=response.model_dump(mode="json"),
            run_id=self.identity.run_id,
            replayed=False,
            calibration_session_id=self.identity.calibration_session_id,
        )


@pytest.fixture(autouse=True)
def _ledger_is_the_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.api.services.run_ledger import RunLedger

    monkeypatch.setattr(
        "qdash.api.services.calibration_run_launch.RunLedger",
        lambda sessions: sessions if isinstance(sessions, _Sessions) else RunLedger(sessions),
    )


def _stub(**attrs: Any) -> Any:
    return SimpleNamespace(**attrs)


def _task_results() -> Any:
    """A task result service whose lookup reads the (patched) task result document."""
    return _stub(find_task_result=TaskResultService.find_task_result)


def _sessions() -> Any:
    return _Sessions()


def _no_user_tasks() -> Any:
    """A project task service for a project that registered no tasks."""
    return _stub(catalog_tasks=lambda _project_id, _backend: [])


def _project_context() -> Any:
    return SimpleNamespace(
        project_id="project-1",
        user=SimpleNamespace(username="alice"),
    )


def _task_file_service(*tasks: TaskInfo) -> Any:
    return SimpleNamespace(
        list_task_info=lambda *_args, **_kwargs: ListTaskInfoResponse(tasks=list(tasks))
    )


def _task_info() -> TaskInfo:
    return TaskInfo(
        name="CheckRabi",
        class_name="CheckRabi",
        task_type="qubit",
        file_path="fake/fake_check_rabi.py",
        input_parameters={
            "qubit_frequency": {"user_override": "allowed", "value_type": "float"},
        },
        run_parameters={
            "shots": {"value_type": "int"},
            "readout_duration": {"value_type": "float"},
            "frequency_range": {"value_type": "np.arange"},
            "resonator_assignment_order": {"value_type": "list"},
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source_error", [None, "owner", "target", "missing"])
async def test_catalog_run_source_is_provenance_only(
    monkeypatch: pytest.MonkeyPatch, source_error: str | None
) -> None:
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    execute = AsyncMock()
    source = SimpleNamespace(
        username="bob" if source_error == "owner" else "alice",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="1" if source_error == "target" else "0",
        tags=["calibration"],
    )
    lookup = Mock(return_value=source)
    if source_error == "missing":
        lookup.side_effect = HTTPException(status_code=404, detail="Not found")
    kwargs: dict[str, Any] = {
        "task_name": "CheckRabi",
        "body": QuickRunTaskRequest(
            chip_id="chip-1", qid="0", backend_name="qubex_emulator", source_task_id="source-1"
        ),
        "ctx": _project_context(),
        "flow_service": SimpleNamespace(execute_single_task_from_snapshot=execute),
        "task_service": SimpleNamespace(get_task_result=lookup),
        "task_file_service": _task_file_service(_task_info()),
        "sessions": _Sessions(),
        "user_tasks": _no_user_tasks(),
    }
    if source_error is not None:
        with pytest.raises(HTTPException) as exc:
            await quick_run_task(**kwargs)
        assert exc.value.status_code == {"owner": 403, "target": 400, "missing": 404}[source_error]
        execute.assert_not_awaited()
    else:
        await quick_run_task(**kwargs)
        lookup.assert_called_once_with("project-1", "source-1")
        sent = execute.await_args_list[0].kwargs
        assert sent["source_task_id"] == "source-1"
        assert sent["source_execution_id"] is None
        assert sent["task_run_parameters"] == {"CheckRabi": {}}
        assert sent["default_run_parameters"] == {
            "readout_duration": {"value": 1024, "value_type": "float"}
        }
        assert sent["parameter_overrides"] == {"input": {}}
        assert sent["tags"] == ["calibration"]


@pytest.mark.asyncio
async def test_quick_run_passes_readout_duration_to_task_and_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    execute = AsyncMock()

    await quick_run_task(
        task_name="CheckRabi",
        body=QuickRunTaskRequest(
            chip_id="chip-1",
            qid="0",
            backend_name="qubex_emulator",
            run_parameter_overrides={"readout_duration": 2048},
        ),
        ctx=_project_context(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_service=_stub(),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
        user_tasks=_no_user_tasks(),
    )

    sent = execute.await_args_list[0].kwargs
    assert sent["default_run_parameters"] == {
        "readout_duration": {"value": 2048, "value_type": "float"}
    }
    assert sent["task_run_parameters"] == {"CheckRabi": {"readout_duration": {"value": 2048}}}


@pytest.mark.asyncio
async def test_quick_run_passes_sweep_form_to_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sweep parameter may run in another form; the type travels with the value."""
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    execute = AsyncMock()

    await quick_run_task(
        task_name="CheckRabi",
        body=QuickRunTaskRequest(
            chip_id="chip-1",
            qid="0",
            backend_name="qubex_emulator",
            run_parameter_overrides={
                "frequency_range": {"value": [5.75, 6.75, 11], "value_type": "np.linspace"},
                "resonator_assignment_order": [3, 0, 2, 1],
                "readout_duration": {"value": 1024},
            },
        ),
        ctx=_project_context(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_service=_stub(),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
        user_tasks=_no_user_tasks(),
    )

    sent = execute.await_args_list[0].kwargs
    assert sent["default_run_parameters"] == {
        "readout_duration": {"value": 1024, "value_type": "float"}
    }
    assert sent["task_run_parameters"] == {
        "CheckRabi": {
            "frequency_range": {"value": [5.75, 6.75, 11], "value_type": "np.linspace"},
            "resonator_assignment_order": {"value": [3, 0, 2, 1]},
            "readout_duration": {"value": 1024},
        }
    }


@pytest.mark.asyncio
async def test_quick_run_task_rejects_disabled_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: False
    )
    flow_service = _stub(execute_single_task_from_snapshot=AsyncMock())

    with pytest.raises(HTTPException, match="not enabled") as exc_info:
        await quick_run_task(
            task_name="DisabledTask",
            body=QuickRunTaskRequest(chip_id="chip-1", qid="0", backend_name="qubex_emulator"),
            ctx=_project_context(),
            flow_service=flow_service,
            task_service=_stub(),
            task_file_service=_task_file_service(),
            sessions=_sessions(),
            user_tasks=_no_user_tasks(),
        )

    assert exc_info.value.status_code == 400
    flow_service.execute_single_task_from_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_quick_run_task_resolves_and_validates_default_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_default_backend", lambda: "qubex_emulator"
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    response = ExecuteFlowResponse(
        execution_id="flow-run-1",
        flow_run_id="flow-run-1",
        flow_run_url="http://prefect/runs/flow-run/flow-run-1",
        qdash_ui_url="http://qdash/execution/flow-run-1",
        message="started",
    )
    execute = AsyncMock(return_value=response)
    flow_service = _stub(execute_single_task_from_snapshot=execute)

    result = await quick_run_task(
        task_name="CheckRabi",
        body=QuickRunTaskRequest(chip_id="chip-1", qid="0"),
        ctx=_project_context(),
        flow_service=flow_service,
        task_service=_stub(),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
        user_tasks=_no_user_tasks(),
    )

    assert result == response.model_copy(
        update={"calibration_session_id": "cs-test", "calibration_run_id": "cpr-test"}
    )
    execute.assert_awaited_once()
    # The worker stamps the recorded run on the execution.
    assert execute.await_args_list[0].kwargs["calibration_run"] == _Sessions.identity
    assert execute.await_args_list[0].kwargs["backend_name"] == "qubex_emulator"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                input_parameter_overrides={"typo": 1.0},
            ),
            "unknown input parameters: typo",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={"shotz": 100},
            ),
            "unknown run parameters: shotz",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                input_parameter_overrides={"readout_duration": 1024},
            ),
            "unknown input parameters: readout_duration",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                input_parameter_overrides={"qubit_frequency": "5.0"},
                run_parameter_overrides={"shots": 100.5},
            ),
            "invalid parameter types: input.qubit_frequency must be float, run.shots must be int",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={"resonator_assignment_order": "[3, 0, 2, 1]"},
            ),
            "invalid parameter types: run.resonator_assignment_order must be list",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={"frequency_range": [5.75, 6.75]},
            ),
            "invalid parameter types: run.frequency_range must be np.arange",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={
                    "frequency_range": {"value": [5.75, 6.75], "value_type": "np.linspace"}
                },
            ),
            "invalid parameter types: run.frequency_range must be np.linspace",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={"shots": {"value": [0, 1, 2], "value_type": "range"}},
            ),
            "invalid parameter types: run.shots declares int and cannot take range",
        ),
        (
            QuickRunTaskRequest(
                chip_id="chip-1",
                qid="0",
                backend_name="qubex_emulator",
                run_parameter_overrides={"frequency_range": {"value": 6.0, "value_type": "float"}},
            ),
            "invalid parameter types: run.frequency_range declares np.arange and cannot take float",
        ),
    ],
)
async def test_quick_run_task_rejects_invalid_overrides(
    monkeypatch: pytest.MonkeyPatch,
    body: QuickRunTaskRequest,
    message: str,
) -> None:
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    flow_service = _stub(execute_single_task_from_snapshot=AsyncMock())

    with pytest.raises(HTTPException, match=message) as exc_info:
        await quick_run_task(
            task_name="CheckRabi",
            body=body,
            ctx=_project_context(),
            flow_service=flow_service,
            task_service=_stub(),
            task_file_service=_task_file_service(_task_info()),
            sessions=_sessions(),
            user_tasks=_no_user_tasks(),
        )

    assert exc_info.value.status_code == 400
    flow_service.execute_single_task_from_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("override", "expected"), [(None, 2048), (1024, 1024)])
async def test_re_execute_passes_snapshot_or_override_duration_to_session(
    monkeypatch: pytest.MonkeyPatch,
    override: int | None,
    expected: int,
) -> None:
    doc = SimpleNamespace(
        username="alice",
        name="CheckRabi",
        qid="0",
        chip_id="chip-1",
        execution_id="exec-1",
        tags=["calibration"],
        input_parameters={"readout_duration": {"value": 4096}},
        run_parameters={"readout_duration": {"value": 2048}},
    )
    query = SimpleNamespace(run=lambda: doc)
    monkeypatch.setattr(TaskResultHistoryDocument, "find_one", lambda *_args: query)
    execute = AsyncMock()
    parameter_overrides = {"run": {"readout_duration": override}} if override is not None else None

    await re_execute_task_result(
        task_id="task-1",
        ctx=_project_context(),
        service=_task_results(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
        parameter_overrides=parameter_overrides,
    )

    sent = execute.await_args_list[0].kwargs
    assert sent["default_run_parameters"] == {
        "readout_duration": {"value": expected, "value_type": "float"}
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("input_parameters", "expected"),
    [
        ({"readout_duration": {"value": 1536}}, 1536),
        (
            {
                "control_readout_duration": {"value": 3072},
                "target_readout_duration": {"value": 3072.0},
            },
            3072,
        ),
    ],
)
async def test_re_execute_restores_legacy_snapshot_duration(
    monkeypatch: pytest.MonkeyPatch,
    input_parameters: dict[str, object],
    expected: int,
) -> None:
    doc = SimpleNamespace(
        username="alice",
        name="CheckRabi",
        qid="0",
        chip_id="chip-1",
        execution_id="exec-1",
        tags=["calibration"],
        input_parameters=input_parameters,
        run_parameters={},
    )
    monkeypatch.setattr(
        TaskResultHistoryDocument,
        "find_one",
        lambda *_args: SimpleNamespace(run=lambda: doc),
    )
    execute = AsyncMock()

    await re_execute_task_result(
        task_id="task-1",
        ctx=_project_context(),
        service=_task_results(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
    )

    assert execute.await_args_list[0].kwargs["default_run_parameters"] == {
        "readout_duration": {"value": expected, "value_type": "float"}
    }


@pytest.mark.asyncio
async def test_re_execute_rejects_conflicting_legacy_two_qubit_durations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = SimpleNamespace(
        username="alice",
        name="CheckZX90",
        qid="0-1",
        chip_id="chip-1",
        execution_id="exec-1",
        tags=["calibration"],
        input_parameters={
            "control_readout_duration": {"value": 1024},
            "target_readout_duration": {"value": 2048},
        },
        run_parameters={},
    )
    monkeypatch.setattr(
        TaskResultHistoryDocument,
        "find_one",
        lambda *_args: SimpleNamespace(run=lambda: doc),
    )
    execute = AsyncMock()

    with pytest.raises(HTTPException, match="cannot be reproduced") as exc_info:
        await re_execute_task_result(
            task_id="task-1",
            ctx=_project_context(),
            service=_task_results(),
            flow_service=_stub(execute_single_task_from_snapshot=execute),
            task_file_service=_task_file_service(_task_info()),
            sessions=_sessions(),
        )

    assert exc_info.value.status_code == 400
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_re_execute_on_backend_without_session_duration_skips_qubex_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Conflicting legacy durations matter only to a session-wide readout_duration."""
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["my_backend"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    doc = SimpleNamespace(
        username="alice",
        name="CheckRabi",
        qid="0",
        chip_id="chip-1",
        execution_id="exec-1",
        tags=["calibration"],
        input_parameters={
            "control_readout_duration": {"value": 1024},
            "target_readout_duration": {"value": 2048},
        },
        run_parameters={},
    )
    monkeypatch.setattr(
        TaskResultHistoryDocument,
        "find_one",
        lambda *_args: SimpleNamespace(run=lambda: doc),
    )
    execute = AsyncMock()

    await re_execute_task_result(
        task_id="task-1",
        ctx=_project_context(),
        service=_task_results(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_file_service=_task_file_service(_task_info()),
        sessions=_sessions(),
        parameter_overrides={"run": {"readout_duration": 512}},
    )

    sent = execute.await_args_list[0].kwargs
    assert sent["default_run_parameters"] is None
    assert sent["parameter_overrides"] == {"input": {}, "run": {"readout_duration": 512}}


def _reexecution_doc(monkeypatch: pytest.MonkeyPatch, name: str = "CheckRabi") -> None:
    doc = SimpleNamespace(
        username="alice",
        name=name,
        qid="0",
        chip_id="chip-1",
        execution_id="exec-1",
        tags=["calibration"],
        input_parameters={},
        run_parameters={"readout_duration": {"value": 2048}},
    )
    monkeypatch.setattr(
        TaskResultHistoryDocument,
        "find_one",
        lambda *_args: SimpleNamespace(run=lambda: doc),
    )


@pytest.mark.parametrize(
    ("parameter_overrides", "expected_detail"),
    [
        (
            {"run": {"shotz": 100}},
            "Invalid parameter overrides: unknown run parameters: shotz",
        ),
        (
            {"input": {"unknown_input": 1.0}},
            "Invalid parameter overrides: unknown input parameters: unknown_input",
        ),
        (
            {"inputs": {"qubit_frequency": 5.0}},
            "Invalid parameter overrides: unknown keys ['inputs']",
        ),
    ],
)
def test_re_execute_rejects_overrides_the_task_cannot_apply_via_http(
    test_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    parameter_overrides: dict[str, dict[str, Any]],
    expected_detail: str,
) -> None:
    from qdash.api.dependencies import (
        get_flow_service,
        get_task_file_service,
        get_task_result_service,
    )
    from qdash.api.lib.auth import get_current_active_user
    from qdash.api.lib.project import get_project_context_editor
    from qdash.api.main import app

    _reexecution_doc(monkeypatch)
    execute = AsyncMock()
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_active_user] = lambda: _project_context().user
    app.dependency_overrides[get_project_context_editor] = _project_context
    app.dependency_overrides[get_task_result_service] = _task_results
    app.dependency_overrides[get_flow_service] = lambda: SimpleNamespace(
        execute_single_task_from_snapshot=execute
    )
    app.dependency_overrides[get_task_file_service] = lambda: _task_file_service(_task_info())
    try:
        response = test_client.post(
            "/task-results/task-1/re-execute",
            json={"parameter_overrides": parameter_overrides},
        )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)

    assert response.status_code == 400
    assert response.json() == {"detail": expected_detail}
    execute.assert_not_awaited()


@pytest.mark.parametrize("invalid_duration", ["invalid", True])
def test_re_execute_rejects_invalid_session_duration_via_http(
    test_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    invalid_duration: Any,
) -> None:
    from qdash.api.dependencies import (
        get_flow_service,
        get_task_file_service,
        get_task_result_service,
    )
    from qdash.api.lib.auth import get_current_active_user
    from qdash.api.lib.project import get_project_context_editor
    from qdash.api.main import app

    _reexecution_doc(monkeypatch, name="CheckQubitSpectroscopy")
    task = _task_info().model_copy(
        update={
            "name": "CheckQubitSpectroscopy",
            "run_parameters": {"shots": {"value_type": "int"}},
        }
    )
    execute = AsyncMock()
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_active_user] = lambda: _project_context().user
    app.dependency_overrides[get_project_context_editor] = _project_context
    app.dependency_overrides[get_task_result_service] = _task_results
    app.dependency_overrides[get_flow_service] = lambda: SimpleNamespace(
        execute_single_task_from_snapshot=execute
    )
    app.dependency_overrides[get_task_file_service] = lambda: _task_file_service(task)
    try:
        response = test_client.post(
            "/task-results/task-1/re-execute",
            json={"parameter_overrides": {"run": {"readout_duration": invalid_duration}}},
        )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Invalid parameter overrides: invalid parameter types: "
        "run.readout_duration must be float"
    }
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_re_execute_keeps_session_duration_out_of_undeclared_run_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reexecution_doc(monkeypatch, name="CheckQubitSpectroscopy")
    task = _task_info().model_copy(
        update={
            "name": "CheckQubitSpectroscopy",
            "run_parameters": {"shots": {"value_type": "int"}},
        }
    )
    execute = AsyncMock()

    await re_execute_task_result(
        task_id="task-1",
        ctx=_project_context(),
        service=_task_results(),
        flow_service=_stub(execute_single_task_from_snapshot=execute),
        task_file_service=_task_file_service(task),
        sessions=_sessions(),
        parameter_overrides={"run": {"readout_duration": 1024, "shots": 256}},
    )

    sent = execute.await_args_list[0].kwargs
    assert sent["parameter_overrides"] == {"input": {}, "run": {"shots": 256}}
    assert sent["default_run_parameters"] == {
        "readout_duration": {"value": 1024, "value_type": "float"}
    }


def _no_task_service() -> SimpleNamespace:
    return SimpleNamespace()


def _quick_run_client(
    execute: AsyncMock, monkeypatch: pytest.MonkeyPatch, ensure: Mock | None = None
) -> Any:
    """Return a client that posts quick runs through the real router, schema, and ledger.

    ``ensure`` stands in for the hardware availability check; by default the hardware is free.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from qdash.api.dependencies import get_flow_service, get_task_file_service, get_task_service
    from qdash.api.lib.project import get_project_context_editor
    from qdash.api.routers.task import router

    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.get_available_backends", lambda: ["qubex_emulator"]
    )
    monkeypatch.setattr(
        "qdash.api.services.catalog_task_run.is_task_available", lambda *_args: True
    )
    execute.return_value = ExecuteFlowResponse(
        execution_id="exec-1", flow_run_id="run-1", flow_run_url="", qdash_ui_url="", message="ok"
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_project_context_editor] = _project_context
    app.dependency_overrides[get_flow_service] = lambda: SimpleNamespace(
        execute_single_task_from_snapshot=execute,
        ensure_hardware_available=ensure or Mock(),
    )
    app.dependency_overrides[get_task_file_service] = lambda: _task_file_service(_task_info())
    app.dependency_overrides[get_task_service] = _no_task_service
    return TestClient(app)


def _busy() -> Mock:
    from qdash.api.services.flow.execution import EXECUTION_IN_PROGRESS_DETAIL

    return Mock(side_effect=HTTPException(status_code=409, detail=EXECUTION_IN_PROGRESS_DETAIL))


def _recorded() -> tuple[int, int]:
    from qdash.dbmodel.calibration_session import CalibrationSessionDocument
    from qdash.dbmodel.run import RunDocument

    sessions = CalibrationSessionDocument.find_all().count()
    runs = RunDocument.find_all().count()
    return sessions, runs


@pytest.mark.parametrize("key", [None, "quick-1"])
def test_quick_run_on_busy_hardware_records_nothing(
    init_db: Any, monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    execute = AsyncMock()
    ensure = _busy()
    client = _quick_run_client(execute, monkeypatch, ensure)

    body: dict[str, Any] = {"chip_id": "chip-1", "qid": "0", "backend_name": "qubex_emulator"}
    if key is not None:
        body["idempotency_key"] = key
    response = client.post("/tasks/CheckRabi/execute", json=body)

    assert response.status_code == 409
    assert "overlapping hardware resources" in response.json()["detail"]
    # Only the qubit's hardware is checked, so a run on disjoint hardware is not refused.
    ensure.assert_called_once_with(
        project_id="project-1", chip_id="chip-1", parameters={"qid": "0"}, workflow=False
    )
    execute.assert_not_awaited()
    assert _recorded() == (0, 0)


def test_quick_run_on_free_hardware_is_recorded_and_dispatched(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = AsyncMock()
    ensure = Mock()
    client = _quick_run_client(execute, monkeypatch, ensure)

    response = client.post(
        "/tasks/CheckRabi/execute",
        json={
            "chip_id": "chip-1",
            "qid": "4",
            "backend_name": "qubex_emulator",
            "idempotency_key": "k",
        },
    )

    assert response.status_code == 200, response.text
    ensure.assert_called_once_with(
        project_id="project-1", chip_id="chip-1", parameters={"qid": "4"}, workflow=False
    )
    execute.assert_awaited_once()
    assert _recorded() == (1, 1)


def test_quick_run_invalid_overrides_are_refused_before_the_hardware_check(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = AsyncMock()
    ensure = _busy()
    client = _quick_run_client(execute, monkeypatch, ensure)

    response = client.post(
        "/tasks/CheckRabi/execute",
        json={
            "chip_id": "chip-1",
            "qid": "0",
            "backend_name": "qubex_emulator",
            "run_parameter_overrides": {"shotz": 1},
        },
    )

    assert response.status_code == 400
    ensure.assert_not_called()
    assert _recorded() == (0, 0)


def test_re_execute_on_busy_hardware_records_nothing(
    test_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.api.dependencies import (
        get_flow_service,
        get_task_file_service,
        get_task_result_service,
    )
    from qdash.api.lib.auth import get_current_active_user
    from qdash.api.lib.project import get_project_context_editor
    from qdash.api.main import app

    _reexecution_doc(monkeypatch)
    execute = AsyncMock()
    ensure = _busy()
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_active_user] = lambda: _project_context().user
    app.dependency_overrides[get_project_context_editor] = _project_context
    app.dependency_overrides[get_task_result_service] = _task_results
    app.dependency_overrides[get_flow_service] = lambda: SimpleNamespace(
        execute_single_task_from_snapshot=execute, ensure_hardware_available=ensure
    )
    app.dependency_overrides[get_task_file_service] = lambda: _task_file_service(_task_info())
    try:
        response = test_client.post(
            "/task-results/task-1/re-execute", json={"idempotency_key": "again-1"}
        )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)

    assert response.status_code == 409
    ensure.assert_called_once_with(
        project_id="project-1", chip_id="chip-1", parameters={"qid": "0"}, workflow=False
    )
    execute.assert_not_awaited()
    assert _recorded() == (0, 0)


@pytest.mark.parametrize(
    ("fields", "expected", "deprecated"),
    [
        ({}, False, False),
        ({"update_calibration_parameters": True}, True, False),
        ({"update_calibration_parameters": False}, False, False),
        # Old clients keep working, explicit False included.
        ({"persist_output_parameters": True}, True, True),
        ({"persist_output_parameters": False}, False, True),
        ({"persist_output_parameters": None}, False, False),
        (
            {"update_calibration_parameters": True, "persist_output_parameters": True},
            True,
            True,
        ),
        (
            {"update_calibration_parameters": False, "persist_output_parameters": False},
            False,
            True,
        ),
    ],
)
def test_quick_run_resolves_update_calibration_parameters(
    init_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fields: dict[str, Any],
    expected: bool,
    deprecated: bool,
) -> None:
    execute = AsyncMock()
    client = _quick_run_client(execute, monkeypatch)

    with caplog.at_level("WARNING", logger="qdash.api.schemas.task"):
        response = client.post(
            "/tasks/CheckRabi/execute",
            json={"chip_id": "chip-1", "qid": "0", "backend_name": "qubex_emulator", **fields},
        )

    assert response.status_code == 200, response.text
    sent = execute.await_args_list[0].kwargs
    assert sent["update_calibration_parameters"] is expected
    assert "persist_output_parameters" not in sent
    assert ("persist_output_parameters is deprecated" in caplog.text) is deprecated


@pytest.mark.parametrize(
    "fields",
    [
        {"update_calibration_parameters": True, "persist_output_parameters": False},
        {"update_calibration_parameters": False, "persist_output_parameters": True},
    ],
)
def test_quick_run_rejects_conflicting_update_aliases(
    init_db: Any, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    execute = AsyncMock()
    client = _quick_run_client(execute, monkeypatch)

    response = client.post(
        "/tasks/CheckRabi/execute",
        json={"chip_id": "chip-1", "qid": "0", "backend_name": "qubex_emulator", **fields},
    )

    assert response.status_code == 422
    assert "conflicts with the deprecated persist_output_parameters" in response.text
    execute.assert_not_awaited()


def test_quick_run_schema_marks_the_old_name_deprecated() -> None:
    schema = QuickRunTaskRequest.model_json_schema()
    assert schema["properties"]["update_calibration_parameters"]["default"] is False
    assert schema["properties"]["persist_output_parameters"]["deprecated"] is True
    dumped = QuickRunTaskRequest.model_validate(
        {"chip_id": "chip-1", "qid": "0", "persist_output_parameters": True}
    ).model_dump()
    assert dumped["update_calibration_parameters"] is True
    assert "persist_output_parameters" not in dumped
