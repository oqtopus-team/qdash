"""Where the workflow connects to MongoDB: at its runtime boundaries, never on import."""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest

from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.dbmodel import initialize as dbmodel_initialize
from qdash.repository.initialize import initialize_repository
from qdash.repository.inmemory import (
    InMemoryExecutionCounterRepository,
    InMemoryExecutionRepository,
)
from qdash.workflow import CalibrationSession, generate_execution_id, resolve_calib_context
from qdash.workflow.engine import CRScheduler, ExecutionConfig, ExecutionRunner
from qdash.workflow.engine.execution import ExecutionRecord
from qdash.workflow.service._internal import lifecycle
from qdash.workflow.service._internal.runtime import runtime
from qdash.workflow.service.context import CalibContextResolver
from qdash.workflow.service.targets import MuxTargets
from qdash.workflow.user_flow_storage import pull_user_flow
from tests.qdash.workflow.context_helpers import granted_context

if TYPE_CHECKING:
    from collections.abc import Callable

SRC_ROOT = Path(__file__).resolve().parents[3] / "src"

# Fails on any client or initialization, so the outcome does not depend on a reachable MongoDB.
_FORBID_DATABASE = """
import pymongo

def _forbidden(*args, **kwargs):
    raise AssertionError("connected to MongoDB")

pymongo.MongoClient.__init__ = _forbidden
from qdash.dbmodel import initialize as dbmodel_initialize
from qdash.repository import initialize as repository_initialize
dbmodel_initialize.initialize = _forbidden
repository_initialize.initialize_repository = _forbidden
"""

_IN_MEMORY_LIFECYCLE = """
from qdash.repository.inmemory import InMemoryExecutionRepository
from qdash.workflow.engine.execution import ExecutionRecord

repository = InMemoryExecutionRepository()
record = ExecutionRecord.create(
    username="alice",
    execution_id="20240101-001",
    calib_data_path="/calib",
    chip_id="chip-1",
    project_id="project-1",
    repository=repository,
)
record.save().start().complete()
loaded = ExecutionRecord.from_existing("20240101-001", repository=repository)
assert loaded is not None
assert loaded.status.value == "completed"
"""


def _run_in_production(code: str) -> None:
    env = {**os.environ, "ENV": "production", "MONGO_HOST": "mongo.invalid"}
    result = subprocess.run(  # noqa: S603 - the interpreter running the tests, on fixed code
        [sys.executable, "-c", _FORBID_DATABASE + code],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _workflow_modules() -> list[str]:
    modules = []
    for path in sorted((SRC_ROOT / "qdash" / "workflow").rglob("*.py")):
        parts = path.relative_to(SRC_ROOT).with_suffix("").parts
        modules.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return modules


def test_importing_the_workflow_never_connects() -> None:
    modules = _workflow_modules()
    assert {
        "qdash.workflow",
        "qdash.workflow.engine",
        "qdash.workflow.engine.execution",
        "qdash.workflow.engine.execution.record",
        "qdash.workflow.engine.prefect_tasks",
    } <= set(modules)

    _run_in_production(
        f"import importlib, json\nfor name in json.loads({json.dumps(modules)!r}):\n"
        "    importlib.import_module(name)\n"
    )


def test_an_injected_repository_needs_no_database() -> None:
    _run_in_production(_IN_MEMORY_LIFECYCLE)


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Initialize as outside tests, recording each client and ODM binding."""
    events: list[str] = []

    def client(host: str, **_: Any) -> MagicMock:
        events.append(f"client:{host}")
        return MagicMock()

    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("MONGO_HOST", "mongo.invalid")
    monkeypatch.setattr(dbmodel_initialize, "MongoClient", client)
    monkeypatch.setattr(dbmodel_initialize, "_client", None)
    monkeypatch.setattr(dbmodel_initialize, "_initialized", False)
    monkeypatch.setattr(dbmodel_initialize, "_prepare_flow_indexes", lambda _: None)
    monkeypatch.setattr(dbmodel_initialize, "_prepare_parameter_version_indexes", lambda _: None)
    monkeypatch.setattr(dbmodel_initialize, "init_odm", lambda **_: events.append("odm"))
    return events


ONE_CONNECTION = ["client:mongo.invalid", "odm"]


def test_repeated_initialization_connects_once(connections: list[str]) -> None:
    initialize_repository()
    initialize_repository()

    assert connections == ONE_CONNECTION


def test_concurrent_initialization_connects_once(connections: list[str]) -> None:
    barrier = Barrier(8)

    def first_use(_: int) -> None:
        barrier.wait(timeout=10)
        initialize_repository()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(first_use, range(8)))

    assert connections == ONE_CONNECTION


def test_a_failed_initialization_is_raised_and_retried(
    connections: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bind = MagicMock(side_effect=[ConnectionError("mongo is down"), None])
    monkeypatch.setattr(dbmodel_initialize, "init_odm", bind)

    with pytest.raises(ConnectionError, match="mongo is down"):
        initialize_repository()
    initialize_repository()
    initialize_repository()

    assert bind.call_count == 2
    assert connections == ["client:mongo.invalid"]


def test_a_concurrent_reinitialization_leaves_a_connected_state(
    connections: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    binding, release = Event(), Event()

    def bind(**_: Any) -> None:
        connections.append("odm")
        binding.set()
        assert release.wait(timeout=10)

    monkeypatch.setattr(dbmodel_initialize, "init_odm", bind)
    with ThreadPoolExecutor(2) as pool:
        try:
            first = pool.submit(initialize_repository)
            assert binding.wait(timeout=10)
            client = dbmodel_initialize._client
            second = pool.submit(dbmodel_initialize.force_reinitialize)
            # Long enough for an unguarded reset to clear the client being bound.
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
            assert dbmodel_initialize._client is client
        finally:
            release.set()
        first.result(timeout=10)
        second.result(timeout=10)

    assert dbmodel_initialize._initialized is True
    assert dbmodel_initialize._client is not None
    assert dbmodel_initialize._client is not client
    assert connections == [*ONE_CONNECTION, *ONE_CONNECTION]


# A spawned child imports this file again, which installs the fake client there too. A fork is
# made here rather than in pytest, whose own threads and patches it would copy.
_WORKER_PROCESS = """
import multiprocessing
import os
import sys
import threading
from unittest.mock import MagicMock

from qdash.dbmodel import initialize as dbmodel
from qdash.dbmodel.document_models import document_models
from qdash.repository.initialize import initialize_repository


def connect(host, **_):
    client = MagicMock()
    client.pid = os.getpid()
    client.__getitem__.return_value.__getitem__.return_value.owner = client
    return client


dbmodel.MongoClient = connect


def owners():
    return {model.get_collection().owner.pid for model in document_models()}


def work(action, parent):
    assert os.getpid() != parent
    assert dbmodel._client is None
    assert dbmodel._initialized is False
    getattr(dbmodel, action)()
    client = dbmodel._client
    assert client.pid == os.getpid()
    assert owners() == {os.getpid()}
    initialize_repository()
    assert dbmodel._client is client


def main(method, action, lock_held):
    initialize_repository()
    client = dbmodel._client
    worker = multiprocessing.get_context(method).Process(target=work, args=(action, os.getpid()))
    if lock_held:
        held, release = threading.Event(), threading.Event()

        def hold():
            with dbmodel._init_lock:
                held.set()
                release.wait()

        threading.Thread(target=hold, daemon=True).start()
        assert held.wait(10)
        worker.start()
        release.set()
    else:
        worker.start()
    worker.join(60)
    if worker.is_alive():
        worker.kill()
        sys.exit("the worker process deadlocked")
    assert worker.exitcode == 0
    assert dbmodel._client is client
    assert owners() == {os.getpid()}


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3] == "held")
"""


@pytest.mark.parametrize("action", ["initialize", "force_reinitialize"])
@pytest.mark.parametrize(
    ("method", "lock"), [("fork", "free"), ("fork", "held"), ("spawn", "free")]
)
def test_a_worker_process_opens_its_own_connection(
    tmp_path: Path, method: str, lock: str, action: str
) -> None:
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"this platform cannot {method}")
    script = tmp_path / "worker_process.py"
    script.write_text(_WORKER_PROCESS, encoding="utf-8")

    result = subprocess.run(  # noqa: S603 - the interpreter running the tests, on fixed code
        [sys.executable, str(script), method, action, lock],
        env={**os.environ, "ENV": "production", "MONGO_HOST": "mongo.invalid"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr


class _EmptyRepository(InMemoryExecutionRepository):
    def __len__(self) -> int:
        return 0


def test_an_empty_injected_repository_is_used(connections: list[str]) -> None:
    repository = _EmptyRepository()
    assert not repository
    record = ExecutionRecord.create(
        username="alice",
        execution_id="20240101-001",
        calib_data_path="/calib",
        chip_id="chip-1",
        repository=repository,
    )
    record.save()
    loaded = ExecutionRecord.from_existing("20240101-001", repository=repository)

    assert record.repository is repository
    assert loaded is not None
    assert loaded.repository is repository
    assert connections == []


def test_an_injected_directory_resolves_without_connecting(connections: list[str]) -> None:
    assert granted_context().project_id == "project-1"
    assert connections == []


class _DatabaseDownError(Exception):
    """Raised in place of connecting, so a boundary stops where it initializes."""


def _database_down() -> None:
    raise _DatabaseDownError


def _resolve_context() -> None:
    resolve_calib_context("alice", "chip-1", project_id="project-1")


def _resolve_context_directly() -> None:
    CalibContextResolver().resolve("alice", "chip-1", project_id="project-1")


def _resolve_default_project() -> None:
    CalibContextResolver().resolve("alice", "chip-1")


def _resolve_mux_couplings() -> None:
    MuxTargets([0]).to_coupling_ids("chip-1", project_id="project-1")


def _run_session() -> None:
    CalibrationSession.from_context(granted_context()).run(
        targets=QubitTargets(["0"]),
        steps=[OneQubit(step_id="rabi", tasks=[TaskCall(name="CheckRabi")])],
    )


def _borrow_worker_session() -> None:
    with runtime.borrowed_session(cast("Any", SimpleNamespace()), ["0"]):
        pytest.fail("the worker session opened without a database")


def _initialize_runner() -> None:
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="20240101-001",
        project_id="project-1",
    )
    ExecutionRunner(config).initialize()


def _schedule_pairs() -> None:
    CRScheduler(username="alice", chip_id="chip-1").generate()


def _mint_execution_id() -> None:
    generate_execution_id("alice", "chip-1")


def _pull_saved_flow() -> None:
    pull_user_flow("project-1", "my_flow")


@pytest.mark.parametrize(
    "boundary",
    [
        _resolve_context,
        _resolve_context_directly,
        _resolve_default_project,
        _resolve_mux_couplings,
        _run_session,
        _borrow_worker_session,
        _initialize_runner,
        _schedule_pairs,
        _mint_execution_id,
        _pull_saved_flow,
    ],
)
def test_a_boundary_raises_a_connection_failure_before_using_the_database(
    boundary: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dbmodel_initialize, "initialize", _database_down)

    with pytest.raises(_DatabaseDownError):
        boundary()


@pytest.mark.parametrize(
    "hook", [lifecycle.on_flow_cancellation, lifecycle.on_flow_failure, lifecycle.on_flow_crashed]
)
def test_a_terminal_hook_initializes_before_closing_executions(
    hook: Callable[[Any, Any, Any], None],
    connections: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "qdash.repository.execution_finalizer.finalize_executions_by_flow_run_id",
        lambda **_: connections.append("finalize"),
    )
    flow_run = SimpleNamespace(id="flow-run-1", parameters={"project_id": "project-1"})

    hook(None, flow_run, None)
    hook(None, flow_run, None)

    assert connections == [*ONE_CONNECTION, "finalize", "finalize"]


def test_an_injected_counter_mints_an_id_without_connecting(connections: list[str]) -> None:
    minted = generate_execution_id(
        "alice", "chip-1", "project-1", counter_repo=InMemoryExecutionCounterRepository()
    )

    assert minted.endswith("-000")
    assert connections == []
