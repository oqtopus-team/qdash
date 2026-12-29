"""Tests for the internal CalibrationRuntime lifecycle, reservation and worker policy."""

import asyncio
import re
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, call

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, MuxMappingSnapshot
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service._internal.execution.steps_runner import run_steps
from qdash.workflow.service._internal.lifecycle import (
    is_cancellation as _is_cancellation,
)
from qdash.workflow.service._internal.lifecycle import (
    is_external_termination as _is_external_termination,
)
from qdash.workflow.service._internal.runtime import (
    CalibrationRuntime,
    RuntimeRepositories,
    borrowed_session,
)
from qdash.workflow.service._internal.runtime.publication import SyncedPush
from qdash.workflow.service._internal.settings import (
    GitHubPolicy,
    ReservationScope,
    RuntimeSettings,
    WorkerLease,
    WorkerSpec,
)
from qdash.workflow.service.steps import Step
from qdash.workflow.service.targets import QubitTargets

ONE_QUBIT_CALLS = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
]
TWO_QUBIT_CALLS = [
    TaskCall(name="CheckCrossResonance"),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
]

LIFECYCLE = "qdash.workflow.service._internal.runtime.execution_lifecycle"


class MockExecutionRecord:
    """Mock ExecutionRecord for testing."""

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)
        self.calib_data_path = kwargs.get("calib_data_path", "")
        self.calib_data: Any = type("obj", (object,), {"qubit": {}, "coupling": {}})()
        self.tags = kwargs.get("tags", [])
        self.project_id = kwargs.get("project_id", "test_project")
        self.completed = False

    def save(self):
        return self

    def start(self):
        return self

    def complete(self):
        self.completed = True
        return self

    def fail(self, error_message=""):
        return self

    def cancel(self):
        return self

    def reload(self):
        return self

    def merge_calib_data(self, calib_data):
        for qid, params in calib_data.qubit.items():
            self.calib_data.qubit.setdefault(qid, {}).update(params)
        for qid, params in calib_data.coupling.items():
            self.calib_data.coupling.setdefault(qid, {}).update(params)
        return self

    @classmethod
    def create(cls, **kwargs):
        return cls(**kwargs)


class MockTaskContext:
    """Mock TaskSession for testing."""

    def __init__(self, *args, **kwargs):
        self.id = "mock-task-session-id"
        self.calib_data = type("obj", (object,), {"qubit": {"0": {}}, "coupling": {}})()
        self.state = MagicMock()
        self.state.calib_data = self.calib_data

    def save(self):
        pass


class MockBackend:
    """Mock backend for testing."""

    def __init__(self, *args, **kwargs):
        self.name = "qubex_emulator"
        self.disconnect = MagicMock()

    def connect(self):
        pass


class MockExecutionRunner:
    """Mock ExecutionRunner for testing."""

    def __init__(
        self,
        config,
        github_integration=None,
        snapshot_loader=None,
        github_pull_fn=None,
        source_task_id=None,
    ):
        self.config = config
        self.source_task_id = source_task_id
        self._initialized = False
        self._execution_record = MockExecutionRecord(tags=config.tags or [])
        self._task_context = MockTaskContext()
        self._backend = MockBackend()

    @property
    def execution_record(self):
        return self._execution_record

    @property
    def current_execution_record(self):
        return self._execution_record

    def adopt_execution_record(self, record):
        self._execution_record = record

    @property
    def task_context(self):
        return self._task_context

    @property
    def current_task_context(self):
        return self._task_context

    @property
    def backend(self):
        return self._backend

    @property
    def current_backend(self):
        return self._backend

    @property
    def is_initialized(self):
        return self._initialized

    def initialize(self):
        self._initialized = True

    def forget_distributed_runs(self, task_name, invocation, qids):
        pass


class MockGitHubIntegration:
    """Mock GitHubIntegration for testing."""

    def __init__(self, *args, **kwargs):
        pass

    @staticmethod
    def check_credentials():
        return False


class MockExecutionLockRepository:
    """Mock ExecutionLockRepository for testing."""

    def __init__(self, locked: bool = False, owner: str | None = None) -> None:
        self.locked = locked
        self.owner = owner
        self.try_lock_calls: list[str | None] = []
        self.unlock_calls: list[str | None] = []

    def is_locked(self, project_id: str) -> bool:
        return self.locked

    def try_lock(
        self,
        project_id: str,
        execution_id: str | None = None,
        chip_id: str = "",
        resources: tuple[str, ...] = (),
        exclusive: bool = True,
    ) -> bool:
        self.try_lock_calls.append(execution_id)
        if self.locked and (execution_id is None or self.owner != execution_id):
            return False
        self.locked = True
        self.owner = execution_id
        return True

    def lock(self, project_id: str, execution_id: str | None = None) -> None:
        self.locked = True
        self.owner = execution_id

    def unlock(self, project_id: str, execution_id: str | None = None) -> None:
        self.unlock_calls.append(execution_id)
        if execution_id is not None and execution_id != self.owner:
            return
        self.locked = False
        self.owner = None


class MockUserRepository:
    """Mock UserRepository for testing."""

    def get_default_project_id(self, username: str) -> str | None:
        # Return None so tests must provide project_id explicitly
        return None


class FakeExecutionRepository:
    """Fake MongoExecutionRepository recording claim_scheduled_execution calls."""

    def __init__(self, claimed_execution_id: str | None) -> None:
        """Store the execution id this fake should return when a claim is attempted."""
        self.claimed_execution_id = claimed_execution_id
        self.calls: list[dict[str, str]] = []

    def claim_scheduled_execution(self, *, project_id: str, flow_run_id: str) -> str | None:
        """Record the call and return the pre-configured claimed execution id."""
        self.calls.append({"project_id": project_id, "flow_run_id": flow_run_id})
        return self.claimed_execution_id


class FakeExecutionCounterRepository:
    """Fake ExecutionCounterRepository returning a fixed next index without touching Mongo."""

    def __init__(self, next_index: int) -> None:
        """Store the fixed index this fake should return from get_next_index."""
        self.next_index = next_index

    def get_next_index(self, date: str, username: str, chip_id: str, project_id: str | None) -> int:
        """Return the pre-configured next index."""
        return self.next_index

    def get_dates_for_chip(self, project_id: str, chip_id: str) -> list[str]:
        """Return an empty list; unused by these tests."""
        return []


class IncrementingExecutionCounterRepository(FakeExecutionCounterRepository):
    """Counter handing out consecutive indices, so every minted execution ID is distinct."""

    @override
    def get_next_index(self, date: str, username: str, chip_id: str, project_id: str | None) -> int:
        index = self.next_index
        self.next_index += 1
        return index


def _settings(**overrides: Any) -> RuntimeSettings:
    """Session settings with test defaults; GitHub is off unless a test enables it."""
    values: dict[str, Any] = {
        "username": "test_user",
        "chip_id": "chip_1",
        "project_id": "test_project",
        "backend_name": "qubex",
        "github": GitHubPolicy.disabled(),
    }
    values.update(overrides)
    return RuntimeSettings(**values)


def _session(
    *,
    qids: list[str] | None = None,
    execution_id: str | None = None,
    lock_repo: Any = None,
    counter_repo: Any = None,
    **overrides: Any,
) -> CalibrationRuntime:
    """An owner session; ``qids`` initializes it the way a step's Execution opens."""
    session = CalibrationRuntime(
        _settings(**overrides),
        repositories=RuntimeRepositories(lock_repo=lock_repo, counter_repo=counter_repo),
    )
    session.execution_id = execution_id
    if qids is not None:
        session.initialize(qids)
    return session


def _worker(
    qids: list[str],
    *,
    execution_id: str = "20240101-001",
    reservation: Any = None,
    **overrides: Any,
) -> CalibrationRuntime:
    """A worker session borrowing ``execution_id``, initialized for ``qids``."""
    session = CalibrationRuntime(
        _settings(**overrides).for_worker(),
        lease=WorkerLease(
            execution_id=execution_id,
            reservation=ReservationScope.of(reservation) if reservation is not None else None,
        ),
        mux_mapping=MuxMapping.legacy(),
    )
    session.initialize(qids)
    return session


def _stub_prefect_flow_run_context(monkeypatch: pytest.MonkeyPatch, flow_run_id: str) -> None:
    """Register a fake prefect.context module exposing a flow run with the given id."""
    monkeypatch.setitem(
        sys.modules,
        "prefect.context",
        SimpleNamespace(
            get_run_context=lambda: SimpleNamespace(flow_run=SimpleNamespace(id=flow_run_id))
        ),
    )


@dataclass
class BoomStep(Step):
    """Step whose execute() always raises, to exercise the pipeline-abort logging path."""

    @property
    @override
    def name(self) -> str:
        """Return a fixed step name for identification."""
        return "boom"

    @override
    def execute(self, session: Any, targets: Any, ctx: Any) -> Any:
        """Raise a RuntimeError to simulate a step failing mid-pipeline."""
        raise RuntimeError("boom")


@dataclass
class RaisingStep(Step):
    """Step that raises a caller-supplied exception, to exercise abort classification."""

    exc: BaseException = field(default_factory=lambda: RuntimeError("boom"))

    @property
    @override
    def name(self) -> str:
        """Return a fixed step name for identification."""
        return "raising"

    @override
    def execute(self, session: Any, targets: Any, ctx: Any) -> Any:
        """Raise the exception supplied at construction time."""
        raise self.exc


class CancelledRun(Exception):
    """Stand-in for prefect.exceptions.CancelledRun, which is matched by class name."""


class ExternalSignal(BaseException):
    """Stand-in for prefect.exceptions.ExternalSignal."""


class TerminationSignal(ExternalSignal):
    """Stand-in for prefect.exceptions.TerminationSignal."""


LEGACY_MAPPING = MuxMappingSnapshot.of(MuxMapping.legacy())
"""What an owner of a chip without a topology hands its workers."""


@pytest.fixture(autouse=True)
def chips_without_topology(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Store every chip of these tests as a legacy chip (no ``topology_id``).

    Only the chip document lookup is replaced: ``resolve_chip_mux_mapping``,
    the Qubex layout check and the scope checks still run, so sessions resolve
    the legacy mapping exactly as they do for such a chip in production. Tests
    about unusable topologies live in the MUX mapping test modules.
    """
    lookups: list[tuple[Any, ...]] = []

    def find_one(*args: Any, **kwargs: Any) -> Any:
        lookups.append(args)
        return SimpleNamespace(run=lambda: SimpleNamespace(topology_id=None))

    monkeypatch.setattr("qdash.dbmodel.hardware.chip.ChipDocument.find_one", find_one)
    return lookups


@pytest.fixture
def mock_lock_repo():
    """Create a mock lock repository."""
    return MockExecutionLockRepository()


@pytest.fixture
def mock_user_repo():
    """Create a mock user repository."""
    return MockUserRepository()


@pytest.fixture
def mock_flow_session_deps(monkeypatch, init_db):
    """Mock CalibrationRuntime dependencies; pulls and pushes lease the checkout in MongoDB."""
    monkeypatch.setattr(
        f"{LIFECYCLE}.ExecutionRunner",
        MockExecutionRunner,
    )
    monkeypatch.setattr(
        f"{LIFECYCLE}.GitHubIntegration",
        MockGitHubIntegration,
    )
    monkeypatch.setattr(
        "qdash.workflow.service._internal.runtime.publication.GitHubIntegration",
        MockGitHubIntegration,
    )
    # Patch the repository imports where they are lazily imported in CalibrationRuntime
    monkeypatch.setattr(
        "qdash.repository.MongoExecutionLockRepository",
        MockExecutionLockRepository,
    )
    monkeypatch.setattr(
        "qdash.repository.MongoUserRepository",
        MockUserRepository,
    )


class TestCalibrationRuntimeInitialization:
    """Owner and worker session initialization."""

    def test_owner_session_attributes(self, mock_flow_session_deps, mock_lock_repo):
        session = _session(execution_id="20240101-001", qids=["0", "1"], lock_repo=mock_lock_repo)

        assert session.username == "test_user"
        assert session.execution_id == "20240101-001"
        assert session.chip_id == "chip_1"
        assert session.backend_name == "qubex"
        assert session.qids == ["0", "1"]
        assert session.execution_record is not None
        assert session.backend is not None
        assert session._runner is not None
        assert session._runner.config.skip_execution is False

    def test_configuration_mode_is_applied_to_the_session_config(
        self, mock_flow_session_deps, mock_lock_repo
    ):
        session = _session(
            execution_id="20240101-001",
            qids=["0"],
            configuration_mode="ge-ef-fh",
            lock_repo=mock_lock_repo,
        )

        assert session.configuration_mode == "ge-ef-fh"
        assert session._runner is not None
        assert session._runner.config.configuration_mode == "ge-ef-fh"

    def test_resolved_configuration_mode_reaches_workers(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch
    ):
        """The backend's environment default is resolved once and inherited."""
        monkeypatch.setenv("QUBEX_CONFIGURATION_MODE", "ge-ef-cr")
        session = _session(execution_id="20240101-001", qids=["0"], lock_repo=mock_lock_repo)

        assert session.worker_spec().settings.configuration_mode == "ge-ef-cr"

    def test_worker_inherits_configuration_mode(self, mock_flow_session_deps):
        session = _worker(["0"], configuration_mode="ge-ef-fh")

        assert session.configuration_mode == "ge-ef-fh"
        assert session._runner is not None
        assert session._runner.config.configuration_mode == "ge-ef-fh"
        assert session._runner.config.skip_execution is True

    def test_worker_resolves_writeback_like_its_parent(self, mock_flow_session_deps):
        """Per-task write-back defaults reach the worker; calls still decide for themselves."""
        from qdash.workflow.engine.runner import ExecutionRunner

        session = _worker(
            ["0"], task_defaults={"CheckRabi": {"update_calibration_parameters": False}}
        )

        assert session._runner is not None
        resolve = ExecutionRunner(session._runner.config)._should_update_calibration_parameters
        assert resolve("CheckRabi", None) is False
        assert resolve("CheckRabi", {"update_calibration_parameters": True}) is True
        assert resolve("CheckT1", None) is True
        assert resolve("CheckT1", {"update_calibration_parameters": False}) is False

    def test_unknown_task_default_is_rejected_before_any_session(self):
        with pytest.raises(ValueError, match="CheckRabbi"):
            CalibrationRuntime(_settings(task_defaults={"CheckRabbi": {"run": {"shots": 1}}}))

    def test_session_tags_reach_the_execution(self, mock_flow_session_deps, mock_lock_repo):
        session = _session(
            execution_id="20240101-001",
            qids=["0"],
            tags=["python_flow"],
            lock_repo=mock_lock_repo,
        )

        assert session.execution_record is not None
        assert "python_flow" in session.execution_record.tags

    def test_initialize_adopts_claimed_scheduled_execution(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch
    ):
        """A scheduled execution claimed by flow_run_id is adopted as the session's execution_id."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        fake_repo = FakeExecutionRepository(claimed_execution_id="20240101-777")
        monkeypatch.setattr("qdash.repository.MongoExecutionRepository", lambda: fake_repo)

        session = _session(qids=["0"], lock_repo=mock_lock_repo)

        assert session.execution_id == "20240101-777"
        assert session._runner is not None
        assert (session._runner.config.note or {})["flow_run_id"] == "flow-run-9"
        assert fake_repo.calls == [{"project_id": "test_project", "flow_run_id": "flow-run-9"}]

    def test_initialize_generates_execution_id_when_nothing_claimed(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch
    ):
        """With no scheduled execution to claim, initialize falls back to generate_execution_id."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        fake_repo = FakeExecutionRepository(claimed_execution_id=None)
        monkeypatch.setattr("qdash.repository.MongoExecutionRepository", lambda: fake_repo)

        session = _session(
            qids=["0"],
            lock_repo=mock_lock_repo,
            counter_repo=FakeExecutionCounterRepository(next_index=7),
        )

        assert fake_repo.calls == [{"project_id": "test_project", "flow_run_id": "flow-run-9"}]
        assert session.execution_id is not None
        assert re.fullmatch(r"\d{8}-007", session.execution_id)

    def test_initialize_adopts_a_lock_claimed_by_the_api_for_this_execution(
        self, mock_flow_session_deps, monkeypatch
    ):
        """A lock the API claimed for the execution being claimed is adopted, not contested."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        monkeypatch.setattr(
            "qdash.repository.MongoExecutionRepository",
            lambda: FakeExecutionRepository(claimed_execution_id="20240101-777"),
        )
        lock_repo = MockExecutionLockRepository(locked=True, owner="20240101-777")

        session = _session(
            qids=["0"],
            lock_repo=lock_repo,
            counter_repo=FakeExecutionCounterRepository(next_index=7),
        )

        assert session.execution_id == "20240101-777"
        assert session._reservation.lock_acquired is True
        assert lock_repo.try_lock_calls == ["20240101-777"]
        assert lock_repo.owner == "20240101-777"
        assert session._runner is not None
        assert session._runner.config.skip_execution is False

    @pytest.mark.parametrize("owner", ["20240101-111", None])
    def test_initialize_refuses_a_lock_held_by_another_execution(
        self, mock_flow_session_deps, monkeypatch, owner
    ):
        """A lock owned by a different execution, or by no recorded owner, blocks the session."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        monkeypatch.setattr(
            "qdash.repository.MongoExecutionRepository",
            lambda: FakeExecutionRepository(claimed_execution_id="20240101-777"),
        )
        lock_repo = MockExecutionLockRepository(locked=True, owner=owner)

        with pytest.raises(RuntimeError, match="Calibration is already running"):
            _session(
                qids=["0"],
                lock_repo=lock_repo,
                counter_repo=FakeExecutionCounterRepository(next_index=7),
            )

        assert lock_repo.owner == owner

    @pytest.mark.parametrize("terminal", ["complete", "fail", "cancel"])
    def test_owner_closes_its_adopted_execution_and_releases_lock(
        self, mock_flow_session_deps, monkeypatch, terminal
    ):
        """The UI's row must reach a terminal state when its owner ends."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        monkeypatch.setattr(
            "qdash.repository.MongoExecutionRepository",
            lambda: FakeExecutionRepository(claimed_execution_id="20240101-777"),
        )
        lock_repo = MockExecutionLockRepository(locked=True, owner="20240101-777")
        session = _session(
            qids=["0"],
            lock_repo=lock_repo,
            counter_repo=FakeExecutionCounterRepository(next_index=7),
        )
        execution_record = MagicMock()
        session.execution_record = execution_record
        monkeypatch.setattr(
            f"{LIFECYCLE}.finalize_stale_running_tasks",
            MagicMock(),
        )
        monkeypatch.setattr(
            f"{LIFECYCLE}.finalize_tasks_on_cancel",
            MagicMock(),
        )

        if terminal == "complete":
            session.finish_calibration(update_chip_history=False, push_to_github=False)
        elif terminal == "fail":
            session.fail_calibration("measurement failed")
        else:
            session.cancel_calibration()

        getattr(execution_record.reload.return_value, terminal).assert_called_once()
        backend = session.backend
        assert isinstance(backend, MockBackend)
        backend.disconnect.assert_called_once_with()
        if terminal == "fail":
            execution_record.reload.return_value.fail.assert_called_once_with("measurement failed")
        assert lock_repo.locked is False
        assert session._reservation.lock_acquired is False

    def test_worker_does_not_claim_lock_or_finalize_its_owners_execution(
        self, mock_flow_session_deps, monkeypatch
    ):
        """Workers borrowing an owner's execution must not take over its lifecycle."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        fake_repo = FakeExecutionRepository(claimed_execution_id="20240101-777")
        monkeypatch.setattr("qdash.repository.MongoExecutionRepository", lambda: fake_repo)
        lock_repo = MockExecutionLockRepository(locked=True, owner="parent-execution")
        monkeypatch.setattr("qdash.repository.MongoExecutionLockRepository", lambda: lock_repo)
        session = _worker(["0"], execution_id="parent-execution")
        execution_record = MagicMock()
        session.execution_record = execution_record

        session.finish_calibration(update_chip_history=False, push_to_github=False)
        backend = session.backend
        assert isinstance(backend, MockBackend)
        backend.disconnect.assert_called_once_with()
        session.fail_calibration()
        session.cancel_calibration()
        with pytest.raises(RuntimeError, match="cannot own"), session.owned_execution(["0"]):
            pass

        assert fake_repo.calls == []
        assert session.execution_id == "parent-execution"
        assert lock_repo.try_lock_calls == []
        assert lock_repo.owner == "parent-execution"
        assert lock_repo.locked is True
        execution_record.reload.assert_not_called()

    @pytest.mark.parametrize("github", [{"enabled": False}, {"enabled": True}])
    def test_deployment_github_flag_gates_sync_despite_credentials(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch, github
    ):
        """Credentials alone do not enable sync; ``github.enabled`` gates pull and push."""
        integration = MagicMock()
        monkeypatch.setattr(
            "qdash.common.config.loader.ConfigLoader.load_workflow", lambda: {"github": github}
        )
        monkeypatch.setattr(
            "qdash.workflow.service._internal.runtime.publication.GitHubIntegration.check_credentials",
            staticmethod(lambda: True),
        )
        monkeypatch.setattr(
            "qdash.workflow.service._internal.runtime.publication.sync_backend_params_before_push",
            lambda context, _logger, _resources: SyncedPush(context.push_config),
        )

        session = _session(
            execution_id="20240101-001",
            qids=["0"],
            lock_repo=mock_lock_repo,
            github=GitHubPolicy.from_deployment("qubex"),
        )
        session.execution_record = cast("Any", MockExecutionRecord())
        session.github_integration = integration
        integration.push_files.return_value = {"calib_note": "abc"}

        monkeypatch.setattr(
            f"{LIFECYCLE}.finalize_stale_running_tasks",
            MagicMock(),
        )

        pushed = session.finish_calibration(update_chip_history=False)

        assert session._runner is not None
        assert session._runner.config.enable_github_pull is github["enabled"]
        assert integration.push_files.called is github["enabled"]
        assert (pushed is None) is not github["enabled"]

    @pytest.mark.parametrize("has_credentials", [True, False])
    def test_github_pull_warns_in_run_log_without_credentials(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch, has_credentials
    ):
        """The runner's pull callback reports skipped pulls in the Prefect run log."""
        run_logger = MagicMock()
        monkeypatch.setattr(
            f"{LIFECYCLE}.get_run_logger",
            lambda: run_logger,
        )
        monkeypatch.setattr(
            f"{LIFECYCLE}.GitHubIntegration.check_credentials",
            staticmethod(lambda: has_credentials),
        )
        session = _session(execution_id="20240101-001", qids=["0"], lock_repo=mock_lock_repo)
        integration = MagicMock()
        integration.pull_config.return_value = "abc123"
        session.github_integration = integration

        commit_id = session.pull_github_config()

        if has_credentials:
            assert commit_id == "abc123"
            run_logger.warning.assert_not_called()
        else:
            assert commit_id is None
            integration.pull_config.assert_not_called()
            run_logger.warning.assert_called_once_with(
                "GitHub credentials not configured, skipping pull"
            )

    def test_github_pull_is_skipped_while_another_writer_holds_the_checkout(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch, init_db
    ):
        """A pull would revert the files another transaction is changing."""
        from qdash.repository.backend_apply_lease import (
            BACKEND_APPLY_LEASE_TTL,
            LeaseHolder,
            MongoBackendApplyLeaseStore,
            ResourceClaim,
        )

        run_logger = MagicMock()
        monkeypatch.setattr(f"{LIFECYCLE}.get_run_logger", lambda: run_logger)
        monkeypatch.setattr(f"{LIFECYCLE}.PULL_WAIT_SECONDS", 0.0)
        monkeypatch.setattr(
            f"{LIFECYCLE}.GitHubIntegration.check_credentials", staticmethod(lambda: True)
        )
        session = _session(execution_id="20240101-001", qids=["0"], lock_repo=mock_lock_repo)
        integration = MagicMock()
        session.github_integration = integration
        MongoBackendApplyLeaseStore().try_acquire(
            ResourceClaim("config-repository", "shared"),
            LeaseHolder("m", "the manual edit m-1"),
            BACKEND_APPLY_LEASE_TTL,
        )

        assert session.pull_github_config() is None

        integration.pull_config.assert_not_called()
        run_logger.warning.assert_called_once()

    def test_borrowed_session_only_releases_its_backend(self, mock_flow_session_deps):
        settings = _settings(github=GitHubPolicy.pull_and_push())
        spec = WorkerSpec(
            settings=settings.for_worker(),
            lease=WorkerLease(execution_id="parent-execution"),
            mux_mapping=LEGACY_MAPPING,
        )

        with borrowed_session(spec, ["0"]) as session:
            execution_record = MagicMock()
            session.execution_record = execution_record
            backend = session.backend
            assert session._runner is not None
            assert session._runner.config.enable_github_pull is False
            assert session.github_push_config.enabled is False
            assert session._runner.config.skip_execution is True

        assert isinstance(backend, MockBackend)
        backend.disconnect.assert_called_once_with()
        execution_record.reload.assert_not_called()
        assert session._initialized is False

    def test_borrowed_session_collects_garbage_after_release(
        self, mock_flow_session_deps, monkeypatch
    ):
        """A long-lived Dask worker collects each MUX round's garbage once its backend is gone."""
        from qdash.workflow.service._internal.runtime import runtime as runtime_module

        settings = _settings()
        spec = WorkerSpec(
            settings=settings.for_worker(),
            lease=WorkerLease(execution_id="parent-execution"),
            mux_mapping=LEGACY_MAPPING,
        )
        events: list[str] = []
        monkeypatch.setattr(runtime_module.gc, "collect", lambda: events.append("gc") or 0)

        with borrowed_session(spec, ["0"]) as session:
            backend = session.backend
            assert isinstance(backend, MockBackend)
            backend.disconnect.side_effect = lambda: events.append("release")

        assert events == ["release", "gc"]

    def test_initialize_takes_a_free_lock_itself(self, mock_flow_session_deps, monkeypatch):
        """Runs that never went through the API, such as cron schedules, lock here."""
        _stub_prefect_flow_run_context(monkeypatch, flow_run_id="flow-run-9")
        monkeypatch.setattr(
            "qdash.repository.MongoExecutionRepository",
            lambda: FakeExecutionRepository(claimed_execution_id="20240101-777"),
        )
        lock_repo = MockExecutionLockRepository()

        session = _session(qids=["0"], lock_repo=lock_repo)

        assert lock_repo.try_lock_calls == ["20240101-777"]
        assert lock_repo.locked is True
        assert lock_repo.owner == session.execution_id


class TestCalibrationRuntimeParameterManagement:
    """Test parameter get/set operations."""

    def test_set_and_get_parameter(self, mock_flow_session_deps, mock_lock_repo, mock_user_repo):
        """Test setting and getting parameters."""
        session = _session(
            execution_id="20240101-001",
            qids=["0"],
            lock_repo=mock_lock_repo,
        )

        # Set parameter
        session.set_parameter("0", "qubit_frequency", 5.0)

        # Get parameter
        freq = session.get_parameter("0", "qubit_frequency")
        assert freq == 5.0

    def test_get_nonexistent_parameter(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo
    ):
        """Test getting a parameter that doesn't exist."""
        session = _session(
            execution_id="20240101-001",
            qids=["0"],
            lock_repo=mock_lock_repo,
        )

        # Get nonexistent parameter
        result = session.get_parameter("0", "nonexistent")
        assert result is None


class TestOwnedExecution:
    """The one lifecycle every owned Execution goes through."""

    def test_success_completes_and_releases_without_a_finish_call(
        self, mock_flow_session_deps, mock_lock_repo
    ):
        session = _session(execution_id="20240101-001", lock_repo=mock_lock_repo)

        with session.owned_execution(["0"]) as owned:
            assert owned is session
            assert mock_lock_repo.locked is True

        assert session.execution_record is not None
        assert cast("MockExecutionRecord", session.execution_record).completed is True
        assert mock_lock_repo.locked is False
        backend = session.backend
        assert isinstance(backend, MockBackend)
        backend.disconnect.assert_called_once_with()

    @pytest.mark.parametrize(
        ("exc", "handler"),
        [
            (RuntimeError("boom"), "fail_calibration"),
            (CancelledRun("cancelled"), "cancel_calibration"),
            (TerminationSignal("SIGTERM"), "abandon_calibration"),
        ],
    )
    def test_abort_routes_to_one_handler(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch, exc, handler
    ):
        session = _session(execution_id="20240101-001", lock_repo=mock_lock_repo)
        handlers = {
            name: MagicMock()
            for name in ("fail_calibration", "cancel_calibration", "abandon_calibration")
        }
        for name, mock in handlers.items():
            monkeypatch.setattr(session, name, mock)

        def abort():
            with session.owned_execution(["0"]):
                raise exc

        with pytest.raises(type(exc)):
            abort()

        for name, mock in handlers.items():
            assert mock.called is (name == handler)

    def test_abort_is_kept_when_cleanup_fails(
        self, mock_flow_session_deps, mock_lock_repo, monkeypatch
    ):
        session = _session(execution_id="20240101-001", lock_repo=mock_lock_repo)
        monkeypatch.setattr(
            session, "fail_calibration", MagicMock(side_effect=RuntimeError("cleanup"))
        )

        with pytest.raises(ValueError, match="measurement"), session.owned_execution(["0"]):
            raise ValueError("measurement")


class TestRunStepsFailureLogging:
    """Test that run_steps logs the abort reason and re-raises on step failure."""

    def test_run_steps_logs_and_reraises_on_step_failure(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo
    ):
        """A step raising during execute() propagates after the abort is logged."""
        session = _session(execution_id="20240101-001", lock_repo=mock_lock_repo)

        with pytest.raises(RuntimeError, match="boom"):
            run_steps(session, QubitTargets(["0"]), [BoomStep()])


@pytest.fixture
def run_execution_env(mock_flow_session_deps, monkeypatch):
    """Exercise real pipeline/strategy lifecycle without hardware or database I/O."""
    records = []
    lock = MockExecutionLockRepository(locked=True, owner="exec-reserved")
    # Only the first claim adopts the API reservation; later steps mint their own IDs.
    claims = MagicMock(side_effect=["exec-reserved", *[None] * 9])
    monkeypatch.setattr(
        "qdash.workflow.service._internal.run_identity.read_flow_run_id_from_context",
        lambda: "flow-1",
    )
    monkeypatch.setattr(
        "qdash.repository.MongoExecutionRepository",
        lambda: SimpleNamespace(claim_scheduled_execution=claims),
    )

    class RecordingRunner(MockExecutionRunner):
        @override
        def initialize(self):
            super().initialize()
            record = SimpleNamespace(config=self.config, status="running")
            records.append(record)
            for method, status in (
                ("complete", "completed"),
                ("fail", "failed"),
                ("cancel", "cancelled"),
            ):

                def close(*args, status=status):
                    assert lock.locked  # No stage may release the pipeline lock.
                    record.status = status
                    return self._execution_record

                setattr(self._execution_record, method, close)

    monkeypatch.setattr(
        f"{LIFECYCLE}.ExecutionRunner",
        RecordingRunner,
    )

    class RecordingTransformExecution:
        """A transform step's Execution: recorded like a step, with no runner."""

        note: Any
        record: Any

        @classmethod
        def create(cls, **kwargs):
            execution = cls()
            from qdash.workflow.engine.execution.models import ExecutionNote

            execution.note = ExecutionNote.from_dict(kwargs["note"])
            execution.record = SimpleNamespace(
                config=SimpleNamespace(
                    execution_id=kwargs["execution_id"],
                    flow_name=kwargs["name"],
                    note=kwargs["note"],
                    tags=kwargs["tags"],
                    skip_execution=False,
                    connect_backend=False,
                ),
                status="scheduled",
                execution=execution,
            )
            records.append(execution.record)
            return execution

        def save(self):
            return self

        def start(self):
            self.record.status = "running"
            return self

        def reload(self):
            return self

        def _close(self, status):
            assert lock.locked  # A transform never releases the pipeline lock.
            self.record.status = status
            self.record.persisted_note = self.note.to_dict()
            return self

        def complete(self):
            return self._close("completed")

        def fail(self, error_message=""):
            self.record.message = error_message
            return self._close("failed")

        def cancel(self):
            return self._close("cancelled")

    monkeypatch.setattr(
        "qdash.workflow.service._internal.runtime.execution_config.ExecutionRecord",
        RecordingTransformExecution,
    )
    runtime_mocks = {"record_stage_result": MagicMock()}
    monkeypatch.setattr(
        CalibrationRuntime, "record_stage_result", runtime_mocks["record_stage_result"]
    )
    # Publication and task finalization are module-level collaborators of the lifecycle.
    for collaborator in (
        "finalize_stale_running_tasks",
        "finalize_tasks_on_cancel",
        "publish_chip_history",
        "push_to_github_if_configured",
    ):
        runtime_mocks[collaborator] = MagicMock()
        monkeypatch.setattr(
            f"{LIFECYCLE}.{collaborator}",
            runtime_mocks[collaborator],
        )
    schedule = SimpleNamespace(
        stages=[SimpleNamespace(box_type="A", parallel_groups=[["0", "1"]])],
        rounds=[SimpleNamespace(box_type="A", parallel_qids=["0", "1"], round_index=0)],
        total_rounds=1,
        # Batch steps of simultaneous_spectroscopy.
        steps=[SimpleNamespace(box_type="A", parallel_qids=["0", "1"], step_index=0)],
        metadata={"strategy": "test"},
    )
    scheduler = MagicMock()
    scheduler.generate_from_mux.return_value = schedule
    scheduler.generate_rounds_from_mux.return_value = schedule
    scheduler.generate_simultaneous_spectroscopy_batches_from_mux.return_value = schedule
    monkeypatch.setattr(
        "qdash.workflow.service._internal.execution.one_qubit_strategy.OneQubitScheduler",
        lambda **kw: scheduler,
    )
    return SimpleNamespace(records=records, lock=lock, claims=claims, runtime=runtime_mocks)


@pytest.mark.parametrize(
    "mode", ["parallel_by_round", "parallel_by_mux", "sequential", "simultaneous_spectroscopy"]
)
def test_pipeline_owns_one_execution_per_calibration_step(run_execution_env, monkeypatch, mode):
    from qdash.workflow.service.steps import FilterByStatus, OneQubit

    env = run_execution_env
    worker_ids = []

    def run_workers(*, plan, qids=None, mux_groups=None, worker=None, session=None):
        assert env.lock.owner == "exec-reserved"
        assert all(record.status == "completed" for record in env.records[:-1])
        assert plan.step_id in {"one_qubit_check", "one_qubit_fine_tune"}
        # In-session paths run in the step's own session; workers borrow its Execution.
        if worker is None:
            assert session is not None
            worker_ids.append(session.execution_id)
        else:
            worker_ids.append(worker.lease.execution_id)
        return {"0": {"status": "success"}, "1": {"status": "success"}}

    for method in ("run_qubit_calibrations_parallel", "calibrate_mux_qubits_in_session"):
        monkeypatch.setattr(
            f"qdash.workflow.service._internal.execution.one_qubit_strategy.{method}", run_workers
        )
    monkeypatch.setattr(
        "qdash.workflow.service._internal.execution.one_qubit_stage_runner.run_mux_calibrations_parallel",
        run_workers,
    )

    def run_batch(self, name, qids, **kwargs):
        invocation = kwargs["invocation"]
        run_workers(plan=SimpleNamespace(step_id=invocation.step_id), session=self)
        return {qid: {"status": "success", "task_id": f"{name}-{qid}"} for qid in qids}

    monkeypatch.setattr(CalibrationRuntime, "execute_task_batch", run_batch)
    # The batch path runs only qubit-level tasks that implement batch_run.
    check_task, fine_task = (
        ("CheckQubitSpectroscopy", "CheckControlAmplitude")
        if mode == "simultaneous_spectroscopy"
        else ("CheckRabi", "CheckRamsey")
    )
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        flow_name="one",
        lock_repo=env.lock,
        counter_repo=IncrementingExecutionCounterRepository(2),
    )

    run_steps(
        session,
        QubitTargets(["0", "1"]),
        steps=[
            OneQubit(
                step_id="one_qubit_check",
                execution_mode=mode,
                tasks=[TaskCall(name=check_task)],
            ),
            FilterByStatus(),
            OneQubit(
                step_id="one_qubit_fine_tune",
                execution_mode=mode,
                tasks=[TaskCall(name=fine_task)],
            ),
        ],
    )

    assert len(env.records) == 3
    first, transform, second = env.records
    assert first.config.execution_id == "exec-reserved"
    assert len({record.config.execution_id for record in env.records}) == 3
    assert worker_ids == [first.config.execution_id, second.config.execution_id]
    assert [record.status for record in env.records] == ["completed"] * 3
    assert [record.config.flow_name for record in env.records] == [
        "one_one_qubit_check",
        "one_filter_by_status",
        "one_one_qubit_fine_tune",
    ]
    assert [record.config.note["step_index"] for record in env.records] == [1, 2, 3]
    assert [record.config.note["step_kind"] for record in env.records] == [
        "calibration",
        "transform",
        "calibration",
    ]
    assert transform.persisted_note["transform_result"]["output_qids"] == ["0", "1"]
    assert session.run_execution_ids == [r.config.execution_id for r in env.records]
    assert all(record.config.note["flow_run_id"] == "flow-1" for record in env.records)
    assert all(record.config.skip_execution is False for record in env.records)
    assert env.lock.try_lock_calls == ["exec-reserved"]
    assert env.lock.unlock_calls == ["exec-reserved"]
    assert env.lock.locked is False
    assert session.flow_name == "one"


def test_pipeline_preflight_rejects_bringupv2_under_simultaneous_spectroscopy(
    run_execution_env, monkeypatch
):
    """The batch-mode check runs at pipeline preflight, before ConfigureAll or the backend.

    Regression: the check ran only inside the strategy, after ConfigureAll had
    configured the boxes and the step's Execution had connected the backend.
    """
    import importlib

    from qdash.datamodel.task_call import normalize_calls
    from qdash.workflow.service.steps import BringUp, ConfigureAll

    bringupv2 = importlib.import_module("qdash_qubex.templates.bringupv2")
    env = run_execution_env
    configure = MagicMock(side_effect=AssertionError("ConfigureAll must not run"))
    monkeypatch.setattr(ConfigureAll, "execute", configure)
    session = _session(lock_repo=env.lock, counter_repo=IncrementingExecutionCounterRepository(2))

    with pytest.raises(ValueError, match="simultaneous_spectroscopy cannot run this step") as error:
        run_steps(
            session,
            QubitTargets(["0", "1", "2", "3"]),
            steps=[
                ConfigureAll(mux_ids=[0]),
                BringUp(
                    execution_mode="simultaneous_spectroscopy",
                    tasks=list(normalize_calls(bringupv2.BRINGUPV2_TASKS)),
                ),
            ],
        )

    assert "(CheckResonatorQubitMapping): task is MUX-level" in str(error.value)
    configure.assert_not_called()
    # No step Execution was opened, so no backend was connected.
    assert env.records == []


def test_pipeline_preflight_rejects_parallel_batch_bringup_on_qubit_targets(
    run_execution_env, monkeypatch
):
    """BringUp's parallel_batch runs MUX targets only; the pipeline rejects others up front."""
    from qdash.workflow.service.steps import BringUp, ConfigureAll

    env = run_execution_env
    configure = MagicMock(side_effect=AssertionError("ConfigureAll must not run"))
    monkeypatch.setattr(ConfigureAll, "execute", configure)
    session = _session(lock_repo=env.lock, counter_repo=IncrementingExecutionCounterRepository(2))

    with pytest.raises(ValueError, match="parallel_batch needs MUX targets, got QubitTargets"):
        run_steps(
            session,
            QubitTargets(["0", "1", "2", "3"]),
            steps=[
                ConfigureAll(mux_ids=[0]),
                BringUp(
                    execution_mode="parallel_batch",
                    tasks=[TaskCall(name="CheckResonatorSpectroscopy")],
                ),
            ],
        )

    configure.assert_not_called()
    assert env.records == []


def test_pipeline_preflight_rejects_parallel_batch_targets_without_a_representative(
    run_execution_env, monkeypatch
):
    """A MUX-level batch call needs the representative of every MUX it keeps members of."""
    from qdash.workflow.service.steps import ConfigureAll, OneQubit

    env = run_execution_env
    configure = MagicMock(side_effect=AssertionError("ConfigureAll must not run"))
    monkeypatch.setattr(ConfigureAll, "execute", configure)
    session = _session(lock_repo=env.lock, counter_repo=IncrementingExecutionCounterRepository(2))

    with pytest.raises(ValueError, match="parallel_batch cannot run these targets") as error:
        run_steps(
            session,
            QubitTargets(["1", "2", "3"]),
            steps=[
                ConfigureAll(mux_ids=[0]),
                OneQubit(
                    execution_mode="parallel_batch",
                    tasks=[TaskCall(name="CheckResonatorSpectroscopy")],
                ),
            ],
        )

    assert "MUX 0 keeps qubits ['1', '2', '3'] but excludes its representative 0" in str(
        error.value
    )
    configure.assert_not_called()
    assert env.records == []


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("transform_failure", [False, True])
def test_pipeline_failure_preserves_completed_steps(run_execution_env, cancel, transform_failure):
    from qdash.workflow.service.steps.base import TransformStep

    env = run_execution_env

    class CancelledRun(BaseException):
        pass

    class FirstStep(BoomStep):
        @override
        def execute(self, session, targets, ctx):
            return ctx

    class FailureStep(BoomStep):
        @override
        def execute(self, session, targets, ctx):
            assert env.lock.locked
            assert env.records[0].status == "completed"
            raise CancelledRun() if cancel else RuntimeError("boom")

    class FailureTransform(FailureStep, TransformStep):
        pass

    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        lock_repo=env.lock,
        counter_repo=FakeExecutionCounterRepository(2),
    )
    with pytest.raises(CancelledRun if cancel else RuntimeError):
        run_steps(
            session,
            QubitTargets(["0"]),
            steps=[
                FirstStep(),
                FailureTransform() if transform_failure else FailureStep(),
            ],
        )
    # A failing transform step closes its own Execution like a calibration step.
    expected = ["completed", "cancelled" if cancel else "failed"]
    assert [record.status for record in env.records] == expected
    assert env.lock.locked is False


def test_single_step_without_api_reservation_creates_one_execution(run_execution_env, monkeypatch):
    from qdash.workflow.service.steps import OneQubit

    env = run_execution_env
    env.lock.unlock("project-1")
    env.claims.side_effect = [None]
    worker = MagicMock(return_value={"0": {"status": "success"}})
    monkeypatch.setattr(
        "qdash.workflow.service._internal.execution.one_qubit_strategy.run_qubit_calibrations_parallel",
        worker,
    )
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        lock_repo=env.lock,
        counter_repo=FakeExecutionCounterRepository(2),
    )
    run_steps(session, QubitTargets(["0"]), steps=[OneQubit(tasks=[TaskCall(name="CheckRabi")])])

    assert len(env.records) == 1
    assert env.records[0].status == "completed"
    assert env.records[0].config.skip_execution is False
    assert (
        worker.call_args.kwargs["worker"].lease.execution_id == env.records[0].config.execution_id
    )
    assert env.lock.locked is False


def test_two_qubit_steps_reuse_their_pipeline_execution(run_execution_env, monkeypatch):
    from qdash.workflow.service.steps import TwoQubit

    env = run_execution_env
    scheduler = MagicMock()
    scheduler.generate.return_value = SimpleNamespace(parallel_groups=[[("0", "1")]])
    monkeypatch.setattr("qdash.workflow.engine.CRScheduler", lambda *a, **kw: scheduler)
    worker = MagicMock(return_value={"0-1": {"status": "success"}})
    monkeypatch.setattr(
        "qdash.workflow.service._internal.execution.parallel_tasks.run_coupling_calibrations_parallel",
        worker,
    )
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        backend_name="qubex_emulator",
        lock_repo=env.lock,
        counter_repo=FakeExecutionCounterRepository(2),
        default_run_parameters={"interval": {"value": 1024, "value_type": "int"}},
        task_defaults={"CheckRabi": {"run": {"shots": {"value": 2048, "value_type": "int"}}}},
    )
    run_steps(
        session,
        QubitTargets(["0", "1"]),
        steps=[
            TwoQubit(tasks=[TaskCall(name="CheckCrossResonance")]),
            TwoQubit(step_id="two_qubit_calibration", tasks=TWO_QUBIT_CALLS),
        ],
    )
    assert len(env.records) == 2
    specs = [call.kwargs["worker"] for call in worker.call_args_list]
    assert [spec.lease.execution_id for spec in specs] == [
        record.config.execution_id for record in env.records
    ]
    assert all(spec.settings.backend_name == "qubex_emulator" for spec in specs)
    assert all(
        spec.settings.default_run_parameters == session.default_run_parameters for spec in specs
    )
    assert all(spec.settings.task_defaults == session.task_parameters for spec in specs)
    assert all(spec.settings.github == GitHubPolicy.disabled() for spec in specs)
    assert [record.status for record in env.records] == ["completed", "completed"]
    assert env.lock.locked is False


@pytest.fixture
def run_wiring(tmp_path, monkeypatch):
    from qdash_qubex.config import paths as qubex_paths

    path = tmp_path / "chip-1" / "config" / "wiring.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "chip-1:\n"
        + "".join(
            f"  - mux: {mux}\n    ctrl: [C{mux}-1]\n    read_out: R{mux}-1\n" for mux in range(4)
        )
    )
    monkeypatch.setattr(qubex_paths, "resolve_qubex_config_dir", lambda: tmp_path)
    return path


def test_pipeline_plan_includes_later_configuration_and_target_pairs(run_wiring):
    from qdash.workflow.service._internal.run_resources import plan_run_resources
    from qdash.workflow.service.steps import ConfigureAll, OneQubit, TwoQubit
    from qdash.workflow.service.targets import CouplingTargets

    scope = plan_run_resources(
        "chip-1",
        CouplingTargets([("0", "1"), ("8", "12")]),
        [
            OneQubit(tasks=ONE_QUBIT_CALLS),
            ConfigureAll(mux_ids=[1]),
            TwoQubit(tasks=TWO_QUBIT_CALLS),
        ],
    )
    assert not scope.exclusive
    assert {r for r in scope.resources if r.startswith("mux:")} == {
        "mux:0",
        "mux:1",
        "mux:2",
        "mux:3",
    }


def test_coupling_override_plans_only_the_selected_pairs(run_wiring):
    """Source pairs replaced by a pair override no longer reserve their qubits."""
    from qdash.datamodel.flow_targets import FlowTargetOverride
    from qdash.workflow.service._internal.flow_targets import override_run
    from qdash.workflow.service._internal.run_resources import plan_run_resources
    from qdash.workflow.service.steps import TwoQubit
    from qdash.workflow.service.targets import CouplingTargets

    targets, steps = override_run(
        CouplingTargets([("8", "12")]),
        [TwoQubit(tasks=TWO_QUBIT_CALLS)],
        FlowTargetOverride(coupling_pairs=[["1", "0"]]),
    )
    scope = plan_run_resources("chip-1", targets, steps)
    assert not scope.exclusive
    assert {r for r in scope.resources if r.startswith("mux:")} == {"mux:0"}


def test_unknown_step_plan_is_chip_exclusive(run_wiring):
    from qdash.workflow.service._internal.run_resources import plan_run_resources

    scope = plan_run_resources("chip-1", QubitTargets(["0"]), [BoomStep()])
    assert scope.exclusive


def test_pipeline_blocks_on_later_step_resources_before_running_any_step(
    run_execution_env,
    run_wiring,
    monkeypatch,
):
    from qdash.repository.inmemory.execution_lock import InMemoryExecutionLockRepository
    from qdash.workflow.service.steps import ConfigureAll, OneQubit

    repo = InMemoryExecutionLockRepository()
    assert repo.try_lock("project-1", "other-run", "chip-1", ("mux:1",), False)
    run_step = MagicMock()
    monkeypatch.setattr(OneQubit, "execute", run_step)
    session = _session(username="alice", chip_id="chip-1", project_id="project-1", lock_repo=repo)
    with pytest.raises(RuntimeError, match="already running"):
        run_steps(
            session,
            QubitTargets(["0"]),
            [OneQubit(tasks=[TaskCall(name="CheckRabi")]), ConfigureAll(mux_ids=[1])],
        )
    run_step.assert_not_called()
    assert repo.is_locked("project-1")
    assert not repo.try_lock("project-1", "third", "chip-1", ("mux:1",), False)


@pytest.mark.parametrize("fail", [False, True])
def test_pipeline_retains_whole_plan_and_releases_its_original_owner(
    run_execution_env,
    run_wiring,
    monkeypatch,
    fail,
):
    from qdash.repository.inmemory.execution_lock import InMemoryExecutionLockRepository
    from qdash.workflow.service.steps import ConfigureAll, OneQubit

    repo = InMemoryExecutionLockRepository()
    assert repo.try_lock("project-1", "exec-reserved", "chip-1", ("mux:0",), False)
    assert repo.try_lock("project-1", "other-chip", "chip-2", ("mux:0",), False)
    seen = []

    def first(self, session, targets, ctx):
        seen.append(session.execution_id)
        assert not repo.try_lock("project-1", "intruder", "chip-1", ("mux:1",), False)
        return ctx

    def second(self, session, targets, ctx):
        seen.append(session.execution_id)
        assert not repo.try_lock("project-1", "intruder", "chip-1", ("mux:0",), False)
        assert not repo.try_lock("project-1", "intruder", "chip-1", ("mux:1",), False)
        if fail:
            raise RuntimeError("second step failed")
        return ctx

    monkeypatch.setattr(OneQubit, "execute", first)
    monkeypatch.setattr(ConfigureAll, "execute", second)
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        lock_repo=repo,
        counter_repo=FakeExecutionCounterRepository(2),
    )
    if fail:
        with pytest.raises(RuntimeError, match="second step failed"):
            run_steps(
                session,
                QubitTargets(["0"]),
                [OneQubit(tasks=[TaskCall(name="CheckRabi")]), ConfigureAll(mux_ids=[1])],
            )
    else:
        run_steps(
            session,
            QubitTargets(["0"]),
            [OneQubit(tasks=[TaskCall(name="CheckRabi")]), ConfigureAll(mux_ids=[1])],
        )
    assert seen[0] == "exec-reserved"
    assert seen[1] != seen[0]
    assert [record.config.connect_backend for record in run_execution_env.records] == [
        False,
        True,
    ]
    assert repo.try_lock("project-1", "next-run", "chip-1", (), True)
    assert not repo.try_lock("project-1", "other", "chip-2", ("mux:0",), False)


def test_pipeline_rejects_unplanned_targets_before_later_hardware_step(
    run_execution_env,
    run_wiring,
    monkeypatch,
):
    from qdash.workflow.service.steps import GenerateCRSchedule, OneQubit

    def change_targets(self, session, targets, ctx):
        ctx.candidate_qids = ["12"]  # The declared targets only reserved MUX 0.
        return ctx

    run_step = MagicMock()
    monkeypatch.setattr(GenerateCRSchedule, "execute", change_targets)
    monkeypatch.setattr(OneQubit, "execute", run_step)
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        lock_repo=run_execution_env.lock,
    )
    with pytest.raises(RuntimeError, match="outside the workflow"):
        run_steps(
            session,
            QubitTargets(["0", "1"]),
            [GenerateCRSchedule(), OneQubit(tasks=[TaskCall(name="CheckRabi")])],
        )
    run_step.assert_not_called()
    assert not run_execution_env.lock.locked


def _borrowing_worker(scope: Any, **overrides: Any) -> CalibrationRuntime:
    """A worker session of the reservation ``scope`` that has not opened a backend."""
    return CalibrationRuntime(
        _settings(username="alice", chip_id="chip-1", project_id="project-1", **overrides),
        lease=WorkerLease(execution_id="child", reservation=ReservationScope.of(scope)),
        mux_mapping=MuxMapping.legacy(),
    )


def test_task_and_isolated_worker_reject_unreserved_hardware(run_wiring, mock_flow_session_deps):
    from qdash.common.execution_resources import resolve_execution_resource_scope

    scope = resolve_execution_resource_scope("chip-1", {"qid": "0"}, wiring_path=run_wiring)
    session = _borrowing_worker(scope)
    runner = MagicMock()
    session._runner = runner
    with pytest.raises(RuntimeError, match="outside the workflow"):
        session.execute_task("CheckRabi", "4")
    with pytest.raises(RuntimeError, match="outside the workflow"):
        session.execute_task_batch("CheckRabi", ["0", "4"])
    with pytest.raises(RuntimeError, match="outside the workflow"):
        session.execute_task("ConfigureAll", "", parameters={"run": {"mux_ids": {"value": [1]}}})
    runner.run_task.assert_not_called()
    runner.run_task_batch.assert_not_called()
    spec = WorkerSpec(
        settings=_settings(username="alice", chip_id="chip-1", project_id="project-1"),
        lease=WorkerLease(execution_id="child", reservation=ReservationScope.of(scope)),
        mux_mapping=LEGACY_MAPPING,
    )
    with pytest.raises(RuntimeError, match="outside the workflow"), borrowed_session(spec, ["4"]):
        pass


def test_rejected_task_forgets_its_previous_distributed_runs(run_wiring, mock_flow_session_deps):
    """A rerun rejected before it reaches the runner still drops stale MUX outcomes."""
    from qdash.common.execution_resources import resolve_execution_resource_scope
    from qdash.datamodel.task_invocation import TaskInvocation

    scope = resolve_execution_resource_scope("chip-1", {"qid": "0"}, wiring_path=run_wiring)
    session = _borrowing_worker(scope)
    runner = MagicMock()
    session._runner = runner
    invocation = TaskInvocation(step_id="bringup", call_id="reso")

    with pytest.raises(RuntimeError, match="outside the workflow"):
        session.execute_task("CheckResonatorSpectroscopy", "4", invocation=invocation)
    with pytest.raises(RuntimeError, match="outside the workflow"):
        session.execute_task_batch("CheckResonatorSpectroscopy", ["0", "4"], invocation=invocation)

    assert runner.forget_distributed_runs.call_args_list == [
        call("CheckResonatorSpectroscopy", invocation, ["4"]),
        call("CheckResonatorSpectroscopy", invocation, ["0", "4"]),
    ]
    runner.run_task.assert_not_called()
    runner.run_task_batch.assert_not_called()


def test_configure_all_scope_uses_session_task_defaults(run_wiring):
    """Per-task MUX defaults are used for operation scope validation."""
    from qdash.common.execution_resources import resolve_execution_resource_scope

    scope = resolve_execution_resource_scope("chip-1", {"mux_ids": [0]}, wiring_path=run_wiring)
    session = _borrowing_worker(scope, task_defaults={"ConfigureAll": {"run": {"mux_ids": [0]}}})
    runner = MagicMock()
    session._runner = runner

    session.execute_task("ConfigureAll", "")

    runner.run_task.assert_called_once()


def test_pipeline_keeps_supplied_reservation_owner(run_execution_env, monkeypatch):
    from qdash.workflow.service.steps import OneQubit

    monkeypatch.setattr(OneQubit, "execute", lambda self, session, targets, ctx: ctx)
    session = _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        execution_id="exec-reserved",
        lock_repo=run_execution_env.lock,
    )
    run_steps(session, QubitTargets(["0"]), [OneQubit(tasks=[TaskCall(name="CheckRabi")])])
    assert run_execution_env.lock.try_lock_calls == ["exec-reserved"]
    assert run_execution_env.lock.unlock_calls == ["exec-reserved"]
    with pytest.raises(RuntimeError, match="No hardware reservation"):
        session.execute_task("CheckRabi", "0")


class TestAbortClassification:
    """Test _is_cancellation and _is_external_termination exception matching."""

    def test_bare_cancelled_run_is_a_cancellation(self):
        """A bare CancelledRun is a cancellation and not an external termination."""
        exc = CancelledRun("cancelled")
        assert _is_cancellation(exc) is True
        assert _is_external_termination(exc) is False

    def test_bare_termination_signal_is_an_external_termination(self):
        """A bare TerminationSignal is an external termination and not a cancellation."""
        exc = TerminationSignal("SIGTERM")
        assert _is_external_termination(exc) is True
        assert _is_cancellation(exc) is False

    def test_unrelated_exception_is_neither(self):
        """A plain RuntimeError is neither a cancellation nor an external termination."""
        exc = RuntimeError("boom")
        assert _is_cancellation(exc) is False
        assert _is_external_termination(exc) is False

    def test_cancelled_run_as_cause_is_recognised(self):
        """A CancelledRun attached as __cause__ of a RuntimeError is still a cancellation."""

        def raise_wrapped() -> None:
            try:
                raise CancelledRun("cancelled")  # noqa: TRY301  # real raise builds the exception chain
            except CancelledRun as cause:
                raise RuntimeError("wrapped") from cause

        with pytest.raises(RuntimeError) as excinfo:
            raise_wrapped()
        assert _is_cancellation(excinfo.value) is True

    def test_cancelled_run_nested_in_exception_group_is_recognised(self):
        """A CancelledRun nested in an ExceptionGroup alongside a ValueError is still recognised."""
        group = ExceptionGroup("multiple errors", [CancelledRun("cancelled"), ValueError("other")])
        assert _is_cancellation(group) is True

    def test_termination_signal_as_cause_is_recognised(self):
        """A TerminationSignal attached as __cause__ is an external termination.

        This matches Prefect's async path, which raises
        ``TerminationSignal(...) from exc``.
        """

        def raise_termination() -> None:
            try:
                raise RuntimeError("original")  # noqa: TRY301  # real raise builds the exception chain
            except RuntimeError as cause:
                raise TerminationSignal("SIGTERM") from cause

        with pytest.raises(TerminationSignal) as excinfo:
            raise_termination()
        assert _is_external_termination(excinfo.value) is True

    def test_context_is_not_followed(self):
        """__context__ is not followed: a real failure while handling a cancellation is not mistaken for one."""

        def raise_while_handling() -> None:
            try:
                raise CancelledRun("cancelled")  # noqa: TRY301  # real raise builds the exception chain
            except CancelledRun:
                raise RuntimeError("real failure") from None

        with pytest.raises(RuntimeError, match="real failure") as excinfo:
            raise_while_handling()
        assert excinfo.value.__context__ is not None
        assert _is_cancellation(excinfo.value) is False

    def test_self_referencing_cause_does_not_hang(self):
        """A self-referencing __cause__ does not hang the exception chain walk."""
        exc = RuntimeError("boom")
        exc.__cause__ = exc
        assert _is_cancellation(exc) is False
        assert _is_external_termination(exc) is False


def _build_abort_handling_session(mock_lock_repo, mock_user_repo) -> CalibrationRuntime:
    """Build a CalibrationRuntime the same way TestRunStepsFailureLogging does."""
    return _session(
        execution_id="20240101-001",
        qids=["0"],
        lock_repo=mock_lock_repo,
    )


def _mock_terminal_handlers(
    session: CalibrationRuntime, monkeypatch: pytest.MonkeyPatch
) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Replace the three terminal handlers so the abort branch can be observed."""
    fail, cancel, abandon = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(session, "fail_calibration", fail)
    monkeypatch.setattr(session, "cancel_calibration", cancel)
    monkeypatch.setattr(session, "abandon_calibration", abandon)
    return fail, cancel, abandon


class TestRunStepsAbortHandling:
    """Test that _run_pipeline routes aborts to the correct terminal handler."""

    def test_unrelated_exception_calls_fail_calibration(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo, monkeypatch
    ):
        """A plain RuntimeError routes to fail_calibration only."""
        session = _build_abort_handling_session(mock_lock_repo, mock_user_repo)
        fail, cancel, abandon = _mock_terminal_handlers(session, monkeypatch)
        exc = RuntimeError("boom")

        with pytest.raises(RuntimeError):
            run_steps(session, QubitTargets(["0"]), [RaisingStep(exc=exc)])

        fail.assert_called_once()
        cancel.assert_not_called()
        abandon.assert_not_called()

    def test_cancelled_run_calls_cancel_calibration(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo, monkeypatch
    ):
        """A CancelledRun routes to cancel_calibration only."""
        session = _build_abort_handling_session(mock_lock_repo, mock_user_repo)
        fail, cancel, abandon = _mock_terminal_handlers(session, monkeypatch)
        exc = CancelledRun("cancelled")

        with pytest.raises(CancelledRun):
            run_steps(session, QubitTargets(["0"]), [RaisingStep(exc=exc)])

        cancel.assert_called_once()
        fail.assert_not_called()
        abandon.assert_not_called()

    def test_termination_signal_calls_abandon_calibration(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo, monkeypatch
    ):
        """A TerminationSignal routes to abandon_calibration only."""
        session = _build_abort_handling_session(mock_lock_repo, mock_user_repo)
        fail, cancel, abandon = _mock_terminal_handlers(session, monkeypatch)
        exc = TerminationSignal("SIGTERM")

        with pytest.raises(TerminationSignal):
            run_steps(session, QubitTargets(["0"]), [RaisingStep(exc=exc)])

        abandon.assert_called_once()
        fail.assert_not_called()
        cancel.assert_not_called()

    def test_abandon_calibration_releases_lock_without_closing_execution(
        self, mock_flow_session_deps, mock_lock_repo, mock_user_repo
    ):
        """abandon_calibration releases the lock and resets state without a terminal write."""
        session = _build_abort_handling_session(mock_lock_repo, mock_user_repo)
        session._reservation.lock_acquired = True
        execution_record = MagicMock()
        session.execution_record = execution_record

        session.abandon_calibration()

        assert session._reservation.lock_acquired is False
        assert session._initialized is False
        execution_record.complete.assert_not_called()
        execution_record.fail.assert_not_called()
        execution_record.cancel.assert_not_called()


@pytest.mark.parametrize("signal", [TerminationSignal("SIGTERM"), asyncio.CancelledError()])
def test_initialization_interrupt_releases_the_reservation(
    mock_flow_session_deps, monkeypatch, signal
):
    """An interrupted initialization frees its claim before the caller can close anything."""
    lock = MockExecutionLockRepository()

    def interrupt(self):
        """Interrupt initialization after its reservation has been acquired."""
        assert lock.locked
        raise signal

    monkeypatch.setattr(MockExecutionRunner, "initialize", interrupt)
    with pytest.raises(type(signal)) as raised:
        _session(
            qids=["0"],
            execution_id="20261022-008",
            lock_repo=lock,
        )
    assert raised.value is signal
    assert not lock.locked
    assert lock.unlock_calls == ["20261022-008"]


# =============================================================================
# One settings record: what parent, step, worker, single-task and rerun share
# =============================================================================


def _rerun_settings(**overrides: Any) -> RuntimeSettings:
    from qdash.workflow.service._internal.settings import SnapshotSource

    values: dict[str, Any] = {
        "flow_name": "rerun",
        "tags": ["t"],
        "note": {"k": "v"},
        "default_run_parameters": {"interval": 8},
        "task_defaults": {"CheckRabi": {"run": {"shots": 256}}},
        "configuration_mode": "ge-ef-cr",
        "snapshot": SnapshotSource(
            execution_id="exec-src", task_id="task-src", exempt_tasks=frozenset({"Configure"})
        ),
        "github": GitHubPolicy.pull_and_push(),
    }
    values.update(overrides)
    return _settings(**values)


def test_worker_spec_inherits_every_measurement_setting(mock_flow_session_deps, mock_lock_repo):
    """Snapshot source and exempt tasks reach workers; GitHub does not."""
    import pickle

    from qdash.common.execution_resources import resolve_execution_resource_scope
    from qdash.workflow.backends.adapters import resource_wiring_path

    owner = CalibrationRuntime(
        _rerun_settings(), repositories=RuntimeRepositories(lock_repo=mock_lock_repo)
    )
    owner.execution_id = "exec-step"
    owner.initialize(["0"])

    spec = owner.worker_spec()

    assert spec.settings == owner.settings.model_copy(update={"github": GitHubPolicy.disabled()})
    assert spec.settings.snapshot == owner.settings.snapshot
    assert spec.lease.execution_id == "exec-step"
    assert spec.lease.reservation == ReservationScope.of(
        resolve_execution_resource_scope(
            "chip_1", {"qids": ["0"]}, wiring_path=resource_wiring_path("chip_1")
        )
    )
    # Prefect and Dask move the spec to worker processes unchanged.
    assert pickle.loads(pickle.dumps(spec)) == spec  # noqa: S301


def test_workers_apply_the_inherited_snapshot(mock_flow_session_deps, monkeypatch):
    loaders: list[dict[str, Any]] = []

    class RecordingLoader:
        def __init__(self, **kwargs: Any) -> None:
            loaders.append(kwargs)

    monkeypatch.setattr(
        "qdash.workflow.engine.task.inputs.snapshot_loader.SnapshotParameterLoader", RecordingLoader
    )
    spec = WorkerSpec(
        settings=_rerun_settings().for_worker(),
        lease=WorkerLease(execution_id="exec-step"),
        mux_mapping=LEGACY_MAPPING,
    )

    with borrowed_session(spec, ["0"]) as worker:
        assert worker._runner is not None
        config = worker._runner.config
        assert config.configuration_mode == "ge-ef-cr"
        assert config.task_parameters == spec.settings.task_defaults
        assert config.default_run_parameters == spec.settings.default_run_parameters
        assert config.enable_github_pull is False
        assert config.skip_execution is True

    assert loaders == [
        {
            "source_execution_id": "exec-src",
            "project_id": "test_project",
            "source_task_id": "task-src",
            "snapshot_exempt_tasks": {"Configure"},
        }
    ]


def test_without_a_snapshot_no_loader_is_created(mock_flow_session_deps, monkeypatch):
    loader = MagicMock()
    monkeypatch.setattr(
        "qdash.workflow.engine.task.inputs.snapshot_loader.SnapshotParameterLoader", loader
    )

    _worker(["0"])

    loader.assert_not_called()


def test_pipeline_steps_share_settings_except_their_metadata(run_execution_env, monkeypatch):
    """Every step session and its workers see the run's settings, step by step."""
    from qdash.workflow.service.steps import OneQubit

    seen: list[tuple[RuntimeSettings, WorkerSpec]] = []

    def capture(self, session, targets, ctx):
        seen.append((session.settings, session.worker_spec()))
        return ctx

    monkeypatch.setattr(OneQubit, "execute", capture)
    base = _rerun_settings(github=GitHubPolicy.disabled())
    session = CalibrationRuntime(
        base,
        repositories=RuntimeRepositories(
            lock_repo=run_execution_env.lock,
            counter_repo=FakeExecutionCounterRepository(2),
        ),
    )

    run_steps(
        session,
        QubitTargets(["0"]),
        [
            OneQubit(step_id="first", tasks=[TaskCall(name="CheckRabi")]),
            OneQubit(step_id="second", tasks=[TaskCall(name="CheckRabi")]),
        ],
    )

    assert len(seen) == 2
    for step_settings, spec in seen:
        unchanged = step_settings.model_copy(update={"flow_name": None, "note": None})
        assert unchanged == base.model_copy(update={"flow_name": None, "note": None})
        assert spec.settings == step_settings.for_worker()
    assert [s.flow_name for s, _ in seen] == ["rerun_first", "rerun_second"]
    assert seen[0][1].lease.execution_id != seen[1][1].lease.execution_id
    assert session.settings == base


def test_configure_all_layout_reaches_later_steps_and_their_workers(run_execution_env, monkeypatch):
    from qdash.workflow.service.steps import ConfigureAll, OneQubit

    modes: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(ConfigureAll, "execute", lambda self, session, targets, ctx: ctx)

    def capture(self, session, targets, ctx):
        assert session._runner is not None
        modes.append(
            (
                session._runner.config.configuration_mode,
                session.worker_spec().settings.configuration_mode,
            )
        )
        return ctx

    monkeypatch.setattr(OneQubit, "execute", capture)
    session = _session(
        lock_repo=run_execution_env.lock, counter_repo=FakeExecutionCounterRepository(2)
    )

    run_steps(
        session,
        QubitTargets(["0"]),
        [
            ConfigureAll(
                mux_ids=[0],
                call=TaskCall(name="ConfigureAll", run={"configuration_mode": "ge-ef-fh"}),
            ),
            OneQubit(tasks=[TaskCall(name="CheckRabi")]),
        ],
    )

    assert modes == [("ge-ef-fh", "ge-ef-fh")]
    configure_record = run_execution_env.records[0]
    assert configure_record.config.configuration_mode == "ge-ef-fh"
    assert session.settings.configuration_mode is None


# =============================================================================
# The public run owns cleanup: no finish call, success, failure or cancellation
# =============================================================================


@pytest.fixture
def public_run_env(run_execution_env, monkeypatch):
    from itertools import count

    ids = count(1)
    monkeypatch.setattr(
        "qdash.repository.MongoExecutionLockRepository", lambda: run_execution_env.lock
    )
    monkeypatch.setattr(
        "qdash.workflow.service._internal.runtime.reservation.generate_execution_id",
        lambda *args, **kwargs: f"exec-generated-{next(ids)}",
    )
    monkeypatch.setattr(
        "qdash.workflow.service._internal.runs.load_flow_default_run_parameters",
        lambda project_id, flow_name: {},
    )
    return run_execution_env


@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled"])
def test_public_run_closes_every_execution_without_a_finish_call(public_run_env, outcome):
    from qdash.workflow.service import CalibrationSession
    from qdash.workflow.service.steps import OneQubit
    from tests.qdash.workflow.context_helpers import granted_context

    class Last(OneQubit):
        @override
        def execute(self, session, targets, ctx):
            if outcome == "failed":
                raise RuntimeError("measurement failed")
            if outcome == "cancelled":
                raise CancelledRun("cancelled")
            return ctx

    class First(OneQubit):
        @override
        def execute(self, session, targets, ctx):
            return ctx

    session = CalibrationSession.from_context(granted_context(project_id="project-1"))
    steps = [
        First(step_id="first", tasks=[TaskCall(name="CheckRabi")]),
        Last(step_id="last", tasks=[TaskCall(name="CheckRabi")]),
    ]
    if outcome == "completed":
        session.run(QubitTargets(["0"]), steps=steps, name="run")
    else:
        with pytest.raises((RuntimeError, CancelledRun)):
            session.run(QubitTargets(["0"]), steps=steps, name="run")

    assert [record.status for record in public_run_env.records] == ["completed", outcome]
    assert public_run_env.lock.locked is False
    assert public_run_env.lock.unlock_calls == ["exec-reserved"]


def test_public_run_leaves_a_terminated_execution_to_the_flow_hooks(public_run_env, monkeypatch):
    from qdash.workflow.service import CalibrationSession
    from qdash.workflow.service.steps import OneQubit
    from tests.qdash.workflow.context_helpers import granted_context

    def terminated(self, session, targets, ctx):
        raise TerminationSignal("SIGTERM")

    monkeypatch.setattr(OneQubit, "execute", terminated)
    session = CalibrationSession.from_context(granted_context(project_id="project-1"))

    with pytest.raises(TerminationSignal):
        session.run(QubitTargets(["0"]), steps=[OneQubit(tasks=[TaskCall(name="CheckRabi")])])

    # Prefect's on_cancellation/on_crashed hooks record the outcome; the run
    # only releases its backend and reservation.
    assert [record.status for record in public_run_env.records] == ["running"]
    assert public_run_env.lock.locked is False
