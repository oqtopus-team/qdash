"""The QM runtime runner's port, queue, and result handling, on stand-ins for qm-qua.

``QMRuntimeRunner`` takes the manager and the QuAM machine as arguments, and each request
carries its own program builder, so these tests drive its shared-cluster logic without qm-qua
or QuAM installed.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pytest
from typing_extensions import override

from qdash_qm.backend.config import (
    QMBackendOptions,
    QuamState,
    QuamStateError,
    resolve_cluster_target,
)
from qdash_qm.backend.runtime import QMRuntimeRunner, load_quam_machine
from qdash_qm.backend.session import BuiltProgram, ClusterBusyError, QuaProgramRequest

QUBIT_Q0 = object()
BUILT_FOR: list[Any] = []


def builder(qubit: Any) -> BuiltProgram:
    BUILT_FOR.append(qubit)
    return BuiltProgram(program="prog", metadata={"resonator_rf_frequency_hz": 7.0e9})


EXPERIMENT = QuaProgramRequest(
    name="qm.qua.t1",
    qubit="q0",
    build=builder,
    axes={"delay_ns": np.array([16, 1016, 2016])},
)


class PortsTaken(Exception):
    """Stands in for qm.exceptions.QmQuaException from open_qm."""


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class FakeHandle:
    values: np.ndarray

    def fetch_all(self) -> np.ndarray:
        return self.values


@dataclass
class FakeHandles:
    ready: bool = True
    # qm-qua 1.2 raises TimeoutError instead of returning False.
    raises_timeout: bool = False
    waited: list[float] = field(default_factory=list)

    def wait_for_all_values(self, timeout: float) -> bool:
        self.waited.append(timeout)
        if self.raises_timeout:
            raise TimeoutError("results not ready")
        return self.ready

    def get(self, name: str) -> FakeHandle:
        return FakeHandle(np.array([1.0, 2.0, 3.0]) * (1 if name == "I" else 10))


@dataclass
class FakeJob:
    starts: bool = True
    handles: FakeHandles = field(default_factory=FakeHandles)
    cancelled: bool = False
    id: str = "job-1"

    @property
    def result_handles(self) -> FakeHandles:
        return self.handles

    def wait_until(self, states: Any, timeout: float) -> None:
        if not self.starts:
            raise TimeoutError("still queued")

    def cancel(self) -> None:
        self.cancelled = True


@dataclass
class FakeQM:
    job: FakeJob
    closed: bool = False
    programs: list[Any] = field(default_factory=list)

    def add_to_queue(self, program: Any) -> FakeJob:
        self.programs.append(program)
        return self.job

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeManager:
    job: FakeJob = field(default_factory=FakeJob)
    busy_attempts: int = 0
    opened: list[FakeQM] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False

    def open_qm(self, config: Any, **kwargs: Any) -> FakeQM:
        self.kwargs.append(kwargs)
        if self.busy_attempts > 0:
            self.busy_attempts -= 1
            raise PortsTaken("ports in use by another machine")
        qm = FakeQM(self.job)
        self.opened.append(qm)
        return qm

    def close(self) -> None:
        self.closed = True


class FakeMachine:
    def __init__(self) -> None:
        self.qubits = {"q0": QUBIT_Q0}


def make_runner(manager: FakeManager, clock: FakeClock | None = None, **options: Any):
    clock = clock or FakeClock()
    return QMRuntimeRunner(
        QMBackendOptions(host="qm", poll_interval_s=1.0, **options),
        machine=FakeMachine(),
        manager=manager,
        qua_config={"version": 1},
        open_errors=(PortsTaken,),
        cluster_key="qm/default",
        clock=clock,
        sleep=clock.sleep,
    )


def test_a_run_never_closes_other_machines_and_returns_complex_iq():
    manager = FakeManager()
    result = make_runner(manager).run(EXPERIMENT)
    assert manager.kwargs == [{"close_other_machines": False}]
    np.testing.assert_allclose(result.iq(), [1 + 10j, 2 + 20j, 3 + 30j])
    assert result.request is EXPERIMENT
    assert BUILT_FOR[-1] is QUBIT_Q0
    # The builder's metadata is kept next to the job id.
    assert result.metadata == {"resonator_rf_frequency_hz": 7.0e9, "job_id": "job-1"}
    assert result.metadata["job_id"] == "job-1"


def test_execution_scope_closes_the_machine_after_each_program():
    manager = FakeManager()
    runner = make_runner(manager)
    runner.run(EXPERIMENT)
    runner.run(EXPERIMENT)
    assert len(manager.opened) == 2
    assert all(qm.closed for qm in manager.opened)


def test_session_scope_keeps_the_machine_open_until_close():
    manager = FakeManager()
    runner = make_runner(manager, lock_scope="session")
    runner.run(EXPERIMENT)
    runner.run(EXPERIMENT)
    assert len(manager.opened) == 1
    assert not manager.opened[0].closed
    runner.close()
    assert manager.opened[0].closed
    assert manager.closed


def test_taken_ports_are_retried_until_they_free_up():
    manager = FakeManager(busy_attempts=3)
    clock = FakeClock()
    make_runner(manager, clock).run(EXPERIMENT)
    assert len(manager.kwargs) == 4
    assert clock.sleeps == [1.0, 1.0, 1.0]


def test_ports_that_stay_taken_raise_cluster_busy():
    manager = FakeManager(busy_attempts=1_000)
    clock = FakeClock()
    with pytest.raises(ClusterBusyError, match="free controller ports") as caught:
        make_runner(manager, clock, queue_timeout_s=5.0).run(EXPERIMENT)
    assert caught.value.waited_s >= 5.0
    assert isinstance(caught.value.__cause__, PortsTaken)


def test_a_program_stuck_in_the_queue_is_cancelled():
    manager = FakeManager(job=FakeJob(starts=False))
    with pytest.raises(ClusterBusyError, match="the QM queue"):
        make_runner(manager).run(EXPERIMENT)
    assert manager.job.cancelled
    assert manager.opened[0].closed


def test_missing_results_time_out_and_cancel_the_job():
    manager = FakeManager(job=FakeJob(handles=FakeHandles(ready=False)))
    with pytest.raises(TimeoutError, match="returned no results within 7 s"):
        make_runner(manager, result_timeout_s=7.0).run(EXPERIMENT)
    assert manager.job.cancelled
    assert manager.job.handles.waited == [7.0]


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_a_raised_result_timeout_cancels_the_job(scope):
    manager = FakeManager(job=FakeJob(handles=FakeHandles(raises_timeout=True)))
    runner = make_runner(manager, result_timeout_s=7.0, lock_scope=scope)
    with pytest.raises(TimeoutError, match="returned no results within 7 s") as caught:
        runner.run(EXPERIMENT)
    assert isinstance(caught.value.__cause__, TimeoutError)
    assert manager.job.cancelled
    [qm] = manager.opened
    # Execution scope frees the ports at once; session scope keeps the machine until close().
    assert qm.closed is (scope == "execution")
    runner.close()
    assert qm.closed


def test_the_legacy_queue_api_is_used_when_add_to_queue_is_missing():
    job = FakeJob()

    class Pending:
        def __init__(self) -> None:
            self.cancelled = False

        def wait_for_execution(self, timeout: float) -> FakeJob:
            return job

        def cancel(self) -> None:
            self.cancelled = True

    class LegacyQM:
        closed = False

        def __init__(self) -> None:
            self.queue = types.SimpleNamespace(add=lambda program: Pending())

        def close(self) -> None:
            self.closed = True

    class LegacyManager(FakeManager):
        @override
        def open_qm(self, config: Any, **kwargs: Any) -> Any:
            return LegacyQM()

    result = make_runner(LegacyManager()).run(EXPERIMENT)
    assert result.metadata["job_id"] == "job-1"


def test_the_manager_address_comes_from_options_then_quam_network():
    state = QuamState(
        document={
            "qubits": {"q0": {}},
            "network": {"host": "10.0.0.5", "port": 9510, "cluster_name": "lab"},
        },
        source="<test>",
    )
    assert resolve_cluster_target(QMBackendOptions(), state).manager_kwargs() == {
        "host": "10.0.0.5",
        "port": 9510,
        "cluster_name": "lab",
    }
    overridden = resolve_cluster_target(QMBackendOptions(host="qm.lab", cluster_name="c2"), state)
    assert overridden.manager_kwargs() == {"host": "qm.lab", "port": 9510, "cluster_name": "c2"}
    no_network = QuamState(document={"qubits": {"q0": {}}}, source="<test>")
    with pytest.raises(QuamStateError, match=r"needs backend_options\.host"):
        resolve_cluster_target(QMBackendOptions(), no_network).manager_kwargs()


def test_the_quam_root_class_comes_from_options_or_the_state(monkeypatch):
    loaded: list[dict[str, Any]] = []

    class Root:
        @classmethod
        def load(cls, document: dict[str, Any]) -> str:
            loaded.append(document)
            return "machine"

    module = types.ModuleType("fake_quam_root")
    module.Root = Root  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, "fake_quam_root", module)
    state = QuamState(
        document={"__class__": "fake_quam_root.Root", "qubits": {"q0": {"xy": {}}}},
        source="<test>",
    )
    assert load_quam_machine(QMBackendOptions(), state) == "machine"
    assert load_quam_machine(QMBackendOptions(quam_root_class="fake_quam_root:Root"), state)
    # QuAM receives a deep copy it may mutate freely.
    loaded[0]["qubits"]["q0"]["xy"]["changed"] = True
    assert "changed" not in state.document["qubits"]["q0"]["xy"]


def test_an_unknown_quam_root_class_is_reported():
    state = QuamState(document={"qubits": {"q0": {}}}, source="<test>")
    with pytest.raises(QuamStateError, match="records no __class__"):
        load_quam_machine(QMBackendOptions(), state)
    with pytest.raises(QuamStateError, match="Cannot import QuAM root class"):
        load_quam_machine(QMBackendOptions(quam_root_class="no_such_module:Root"), state)
