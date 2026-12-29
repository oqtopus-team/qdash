"""Regression tests for failures before calibration tasks start."""

from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.datamodel.execution import ExecutionStatusModel
from qdash.dbmodel.calibration.backend_apply_lease import BackendApplyLeaseDocument
from qdash.plugin_sdk import BackendCapability, BaseBackend, SharedResourceCapability
from qdash.repository import backend_apply_lease
from qdash.repository.backend_apply_lease import (
    BACKEND_APPLY_LEASE_TTL,
    BackendApplyLeaseLostError,
    LeaseHolder,
    LeaseMode,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
)
from qdash.repository.inmemory import InMemoryExecutionRepository
from qdash.workflow.backends import adapters
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine.config import ExecutionConfig
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.runner import ExecutionRunner

# A starting session leases the configuration checkout in MongoDB.
pytestmark = pytest.mark.usefixtures("init_db")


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
    monkeypatch.setattr("qdash.workflow.engine.runner.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.engine.runner.TaskRunContext", MagicMock())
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
    monkeypatch.setattr("qdash.workflow.engine.runner.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.engine.runner.TaskRunContext", MagicMock())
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
    monkeypatch.setattr("qdash.workflow.engine.runner.get_run_logger", lambda: run_logger)
    monkeypatch.setattr("qdash.workflow.engine.runner.TaskRunContext", MagicMock())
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


class _LoadingBackend(BaseBackend):
    """Runs a check when it prepares and connects, the time a backend loads its files."""

    name = "loading_lab"

    def __init__(self, during) -> None:
        self.during = during
        self.disconnected = False

    @override
    def prepare_for_execution(self, config, task_manager_id) -> None:
        self.during("prepare")

    @override
    def connect(self) -> None:
        self.during("connect")

    @override
    def disconnect(self) -> None:
        self.disconnected = True

    def get_instance(self) -> object:
        return object()


def _take(mode: LeaseMode) -> object:
    return MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim("config-repository", mode),
        LeaseHolder("other", "a configuration pull"),
        BACKEND_APPLY_LEASE_TTL,
    )


def _loading_runner(monkeypatch, backend: BaseBackend, *, in_repository: bool = True):
    runner = ExecutionRunner(
        ExecutionConfig(
            username="alice",
            chip_id="chip-1",
            qids=["0"],
            execution_id="exec-1",
            project_id="project-1",
            enable_github_pull=False,
            skip_execution=True,
        )
    )
    module = "qdash.workflow.engine.runner"
    monkeypatch.setattr(runner, "_create_directories", MagicMock())
    monkeypatch.setattr(runner, "_create_history_recorder", lambda: None)
    monkeypatch.setattr(f"{module}.get_run_logger", MagicMock())
    monkeypatch.setattr(f"{module}.TaskRunContext", MagicMock())
    monkeypatch.setattr(f"{module}.backend_in_config_repository", lambda _cls: in_repository)
    monkeypatch.setattr(
        "qdash.workflow.backends.factory.create_backend", MagicMock(return_value=backend)
    )
    return runner


def test_the_checkout_cannot_be_rewritten_while_a_session_loads_it(init_db, monkeypatch):
    """A pull or a push reset would replace the params files the backend just prepared."""
    seen: list[tuple[str, bool, bool]] = []

    def during(stage: str) -> None:
        rewritten = _take("exclusive") is not None
        seen.append((stage, rewritten, _take("shared") is not None))

    runner = _loading_runner(monkeypatch, _LoadingBackend(during))
    runner.initialize()

    # Other sessions and writers of single chips are not held up.
    assert seen == [("prepare", False, True), ("connect", False, True)]
    MongoBackendApplyLeaseStore().release_holder("other")
    assert _take("exclusive") is not None


def test_a_session_waits_for_a_rewrite_of_the_checkout(init_db, monkeypatch):
    loaded = MagicMock()
    runner = _loading_runner(monkeypatch, _LoadingBackend(loaded))
    _take("exclusive")

    def finish_the_rewrite(_seconds: float) -> None:
        loaded.assert_not_called()
        MongoBackendApplyLeaseStore().release_holder("other")

    monkeypatch.setattr(backend_apply_lease.time, "sleep", finish_the_rewrite)
    runner.initialize()

    assert [call.args for call in loaded.call_args_list] == [("prepare",), ("connect",)]


def test_a_session_whose_files_were_rewritten_while_loading_does_not_start(init_db, monkeypatch):
    def lose_the_lease(stage: str) -> None:
        if stage == "connect":
            [document] = BackendApplyLeaseDocument.find({}).run()
            MongoBackendApplyLeaseStore().release_holder(document.shared[0].holder_id)
            assert _take("exclusive") is not None

    backend = _LoadingBackend(lose_the_lease)
    runner = _loading_runner(monkeypatch, backend)

    with pytest.raises(BackendApplyLeaseLostError):
        runner.initialize()

    assert not runner.is_initialized
    assert backend.disconnected


def test_a_backend_outside_the_checkout_starts_during_a_rewrite(init_db, monkeypatch):
    loaded = MagicMock()
    runner = _loading_runner(monkeypatch, _LoadingBackend(loaded), in_repository=False)
    _take("exclusive")

    runner.initialize()

    assert loaded.call_count == 2


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_the_workspace_backends_keep_their_files_in_the_checkout(name):
    assert adapters.backend_in_config_repository(backend_class(name))
