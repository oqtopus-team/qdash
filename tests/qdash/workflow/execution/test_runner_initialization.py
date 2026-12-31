"""Regression tests for failures before calibration tasks start."""

from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.datamodel.execution import ExecutionStatusModel
from qdash.plugin_sdk import BackendCapability, BaseBackend, SharedResourceCapability
from qdash.repository.inmemory import InMemoryExecutionRepository
from qdash.workflow.backends import adapters
from qdash.workflow.execution.config import ExecutionConfig
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.runner import ExecutionRunner


@pytest.mark.parametrize("skip_execution", [False, True])
@pytest.mark.parametrize("failure_stage", ["create", "connect"])
def test_backend_initialization_failure_is_persisted(monkeypatch, skip_execution, failure_stage):
    """Owned executions record the traceback; isolated workers leave their parent alone."""
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        enable_github_pull=False,
        skip_execution=skip_execution,
    )
    repo = InMemoryExecutionRepository()
    record = ExecutionRecord.create(
        username=config.username,
        chip_id=config.chip_id,
        execution_id=config.execution_id,
        calib_data_path=config.calib_data_path,
        project_id=config.project_id,
        repository=repo,
    )
    record.save().start()
    runner = ExecutionRunner(config)
    monkeypatch.setattr(runner, "_create_directories", MagicMock())
    monkeypatch.setattr(runner, "_create_history_recorder", lambda: None)
    monkeypatch.setattr("qdash.workflow.execution.runner.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.execution.runner.TaskRunContext", MagicMock())
    monkeypatch.setattr(ExecutionRecord, "create", lambda **kwargs: record)
    error = ConnectionError("Instrument connection failed")
    backend = MagicMock()
    factory = MagicMock(return_value=backend)
    if failure_stage == "connect":
        backend.connect.side_effect = error
    else:
        factory.side_effect = error
    monkeypatch.setattr(runner, "_create_backend", factory)

    with pytest.raises(ConnectionError) as caught:
        runner.initialize()

    assert caught.value is error
    assert not runner.is_initialized
    if failure_stage == "connect":
        backend.disconnect.assert_called_once_with()
    saved = repo.find_by_id(config.execution_id)
    assert saved is not None
    if skip_execution:
        assert saved.status == ExecutionStatusModel.RUNNING
        assert saved.message == ""
    else:
        assert saved.status == ExecutionStatusModel.FAILED
        assert saved.end_at is not None
        assert "Traceback (most recent call last)" in saved.message
        assert "ConnectionError: Instrument connection failed" in saved.message
        # A later cleanup without a reason must retain the diagnostic.
        record.reload().fail()
        assert record.reload().message == saved.message


def test_delegating_session_keeps_execution_without_connecting_backend(monkeypatch):
    """A pipeline owner can keep its Execution while workers own hardware connections."""
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0", "1"],
        execution_id="exec-1",
        project_id="project-1",
        enable_github_pull=False,
        connect_backend=False,
    )
    repo = InMemoryExecutionRepository()
    record = ExecutionRecord.create(
        username=config.username,
        chip_id=config.chip_id,
        execution_id=config.execution_id,
        calib_data_path=config.calib_data_path,
        project_id=config.project_id,
        repository=repo,
    )
    runner = ExecutionRunner(config)
    monkeypatch.setattr(runner, "_create_directories", MagicMock())
    monkeypatch.setattr(runner, "_create_history_recorder", lambda: None)
    monkeypatch.setattr("qdash.workflow.execution.runner.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.execution.runner.TaskRunContext", MagicMock())
    monkeypatch.setattr(ExecutionRecord, "create", lambda **kwargs: record)
    backend = MagicMock()
    backend.name = "qubex"
    backend_factory = MagicMock(return_value=backend)
    monkeypatch.setattr("qdash.workflow.backends.factory.create_backend", backend_factory)

    runner.initialize()

    backend_factory.assert_called_once()
    backend.prepare_for_execution.assert_called_once()
    backend.connect.assert_not_called()
    assert runner.backend is backend
    execution = repo.find_by_id(config.execution_id)
    assert execution is not None
    assert execution.status == ExecutionStatusModel.RUNNING


class _LeasingBackend(BaseBackend):
    """Builds its lease from state ``connect()`` loads, as hardware backends do."""

    name = "leasing_lab"

    def __init__(self, *, declares_lease: bool) -> None:
        self.declares_lease = declares_lease
        self.resource_keys: tuple[str, ...] = ()

    @override
    def connect(self) -> None:
        self.resource_keys = ("cluster-a", "cluster-b")

    def get_instance(self) -> object:
        return object()

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        if not self.declares_lease:
            return self.capabilities
        return (
            *self.capabilities,
            SharedResourceCapability(
                resource_keys=self.resource_keys,
                mode="hardware",
                lock_scope="session",
                lock_timeout_s=12.5,
                cross_process=True,
            ),
        )


def _initialize_with(monkeypatch, backend: BaseBackend) -> MagicMock:
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        enable_github_pull=False,
        skip_execution=True,
    )
    runner = ExecutionRunner(config)
    run_logger = MagicMock()
    monkeypatch.setattr(runner, "_create_directories", MagicMock())
    monkeypatch.setattr(runner, "_create_history_recorder", lambda: None)
    monkeypatch.setattr("qdash.workflow.execution.runner.get_run_logger", lambda: run_logger)
    monkeypatch.setattr("qdash.workflow.execution.runner.TaskRunContext", MagicMock())
    monkeypatch.setattr(runner, "_create_backend", lambda: backend)
    monkeypatch.setattr(adapters, "iter_backend_specs", tuple)

    runner.initialize()

    assert runner.backend is backend
    return run_logger


def _lease_log_calls(run_logger: MagicMock) -> list[tuple[object, ...]]:
    return [
        call.args
        for call in run_logger.info.call_args_list
        if call.args and str(call.args[0]).startswith("Backend shared resource lease")
    ]


def test_connected_backend_logs_its_shared_resource_lease(monkeypatch):
    run_logger = _initialize_with(monkeypatch, _LeasingBackend(declares_lease=True))

    [args] = _lease_log_calls(run_logger)
    assert args[1:] == ("leasing_lab", "cluster-a,cluster-b", "hardware", "session", 12.5, True)
    assert "%s" in str(args[0])


def test_backend_without_a_lease_logs_nothing(monkeypatch):
    run_logger = _initialize_with(monkeypatch, _LeasingBackend(declares_lease=False))

    assert _lease_log_calls(run_logger) == []
