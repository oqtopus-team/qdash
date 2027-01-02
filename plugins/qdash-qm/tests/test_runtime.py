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
from qdash_qm.backend.runtime import (
    QMRuntimeRunner,
    config_error_types,
    convert_int_keys,
    fetch_stream,
    load_quam_machine,
)
from qdash_qm.backend.session import (
    BuiltProgram,
    ClusterBusyError,
    QuaBatchRequest,
    QuaProgramRequest,
)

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
    handles: Any = field(default_factory=FakeHandles)
    cancelled: bool = False
    id: str = "job-1"

    @property
    def result_handles(self) -> Any:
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


class FlatStructHandle:
    """qm-qua 1.2+: ``flat_struct=True`` returns plain values instead of a ``value`` field."""

    def __init__(self, values: np.ndarray) -> None:
        self.values = values
        self.calls: list[dict[str, Any]] = []

    def fetch_all(self, flat_struct: bool = False) -> np.ndarray:
        self.calls.append({"flat_struct": flat_struct})
        if flat_struct:
            return self.values
        structured = np.zeros(self.values.size, dtype=[("value", float), ("timestamp", int)])
        structured["value"] = self.values
        return structured


def test_save_all_streams_are_fetched_flat():
    handle = FlatStructHandle(np.array([0.1, 0.2, 0.3]))
    np.testing.assert_allclose(fetch_stream(handle), [0.1, 0.2, 0.3])
    assert handle.calls == [{"flat_struct": True}]


def test_a_structured_stream_without_flat_struct_is_unwrapped():
    structured = np.zeros(3, dtype=[("value", float), ("timestamp", int)])
    structured["value"] = [1.0, 2.0, 3.0]
    values = fetch_stream(FakeHandle(structured))
    assert values.dtype.names is None
    np.testing.assert_allclose(values, [1.0, 2.0, 3.0])


@dataclass
class StreamHandles:
    """Result handles of a finished job; ``get`` returns ``None`` for an unknown stream."""

    handles: dict[str, Any]

    def wait_for_all_values(self, timeout: float) -> bool:
        return True

    def get(self, name: str) -> Any:
        return self.handles.get(name)


def test_a_missing_result_stream_is_reported():
    handles = StreamHandles({"I": FakeHandle(np.array([1.0, 2.0, 3.0]))})
    manager = FakeManager(job=FakeJob(handles=handles))
    with pytest.raises(KeyError, match="no 'Q' stream"):
        make_runner(manager).run(EXPERIMENT)


def test_a_batch_runs_one_program_on_its_qubits_and_splits_its_streams():
    qubit_q1 = object()
    built_for: list[Any] = []

    def build(qubits: Any) -> BuiltProgram:
        built_for.append(list(qubits))
        return BuiltProgram(
            program="batch-prog", metadata={"q0": {"x": 0}, "q1": {"x": 1}, "shared": True}
        )

    second = QuaProgramRequest(
        name="qm.qua.t1", qubit="q1", build=builder, axes={"delay_ns": np.array([16, 1016, 2016])}
    )
    batch = QuaBatchRequest((EXPERIMENT, second), build=build)
    handles = StreamHandles(
        {
            name: FakeHandle(np.array([1.0, 2.0, 3.0]) * scale)
            for name, scale in (("I_0", 1), ("Q_0", 10), ("I_1", 2), ("Q_1", 20))
        }
    )
    manager = FakeManager(job=FakeJob(handles=handles))
    runner = make_runner(manager)
    runner._machine.qubits["q1"] = qubit_q1

    first, other = runner.run_batch(batch)

    assert built_for == [[QUBIT_Q0, qubit_q1]]
    assert [qm.programs for qm in manager.opened] == [["batch-prog"]]
    assert manager.opened[0].closed
    np.testing.assert_allclose(first.iq(), [1 + 10j, 2 + 20j, 3 + 30j])
    np.testing.assert_allclose(other.iq(), [2 + 20j, 4 + 40j, 6 + 60j])
    assert dict(other.metadata) == {
        "x": 1,
        "shared": True,
        "job_id": "job-1",
        "batch_qubits": ["q0", "q1"],
    }


def test_shots_saved_with_save_all_reach_the_request_streams():
    shots = QuaProgramRequest(
        name="qm.qua.readout_classification",
        qubit="q0",
        build=builder,
        axes={"shot": np.arange(3.0)},
        streams=("I_g", "Q_g", "I_e", "Q_e"),
    )

    handles = StreamHandles(
        {name: FlatStructHandle(np.arange(3.0) + len(name)) for name in shots.streams}
    )
    result = make_runner(FakeManager(job=FakeJob(handles=handles))).run(shots)
    assert set(result.streams) == {"I_g", "Q_g", "I_e", "Q_e"}
    np.testing.assert_allclose(result.iq("I_g", "Q_g"), [3 + 3j, 4 + 4j, 5 + 5j])


def test_a_configured_root_class_replaces_an_unimportable_recorded_one(monkeypatch):
    loaded: list[dict[str, Any]] = []

    class FixedFrequencyQuam:
        @classmethod
        def load(cls, document: dict[str, Any]) -> str:
            loaded.append(document)
            return "machine"

    FixedFrequencyQuam.__module__ = "fake_quam_builder.qpu.fixed_frequency"
    FixedFrequencyQuam.__qualname__ = "FixedFrequencyQuam"
    module = types.ModuleType("fake_quam_builder")
    module.FixedFrequencyQuam = FixedFrequencyQuam  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, "fake_quam_builder", module)
    state = QuamState(
        document={"__class__": "quam_config.my_quam.Quam", "qubits": {"q0": {"xy": {}}}},
        source="<test>",
    )
    with pytest.raises(QuamStateError, match=r"set backend_options\.quam_root_class"):
        load_quam_machine(QMBackendOptions(), state)
    options = QMBackendOptions(quam_root_class="fake_quam_builder:FixedFrequencyQuam")
    assert load_quam_machine(options, state) == "machine"
    # QuAM sees the class it is loaded with, by its own module path, not the recorded one.
    assert loaded[0]["__class__"] == "fake_quam_builder.qpu.fixed_frequency.FixedFrequencyQuam"
    assert state.document["__class__"] == "quam_config.my_quam.Quam"


def test_the_version_names_quam_builder_when_it_is_installed(monkeypatch):
    versions = {"qm-qua": "1.6.0", "quam": "0.6.0", "quam-builder": "0.10.0"}
    monkeypatch.setattr("qdash_qm.backend.runtime._package_version", versions.__getitem__)
    described = make_runner(FakeManager()).version()
    assert described.endswith("qm-qua 1.6.0, quam 0.6.0, quam-builder 0.10.0")


def test_integer_string_keys_reach_quam_as_ints_as_its_json_loader_makes_them(monkeypatch):
    loaded: list[dict[Any, Any]] = []

    class Root:
        @classmethod
        def load(cls, document: dict[Any, Any]) -> str:
            loaded.append(document)
            return "machine"

    module = types.ModuleType("fake_quam_root_int_keys")
    module.Root = Root  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, "fake_quam_root_int_keys", module)
    port = {"upconverters": {"1": {"frequency": 6.0e9}, "2": {"frequency": 6.5e9}}}
    state = QuamState(
        document={
            "__class__": "fake_quam_root_int_keys.Root",
            "qubits": {"q0": {"xy": {}}},
            "ports": {"mw_outputs": {"con1": {"1": {"1": port}}}},
            "operations": [{"slots": {"3": "x"}}],
        },
        source="<test>",
    )
    assert load_quam_machine(QMBackendOptions(), state) == "machine"
    [document] = loaded
    assert document["ports"]["mw_outputs"]["con1"][1][1]["upconverters"] == {
        1: {"frequency": 6.0e9},
        2: {"frequency": 6.5e9},
    }
    assert document["operations"] == [{"slots": {3: "x"}}]
    # Qubit names and other keys stay strings, and the state keeps its own keys.
    assert list(document["qubits"]) == ["q0"]
    assert "1" in state.document["ports"]["mw_outputs"]["con1"]
    assert state.document["ports"]["mw_outputs"]["con1"]["1"]["1"]["upconverters"] == {
        "1": {"frequency": 6.0e9},
        "2": {"frequency": 6.5e9},
    }


def test_convert_int_keys_leaves_other_values_alone():
    assert convert_int_keys({"a": 1, "-2": [{"10": None}], 3: "x"}) == {
        "a": 1,
        -2: [{10: None}],
        3: "x",
    }
    assert convert_int_keys("1") == "1"


class InvalidConfig(PortsTaken):
    """Stands in for qm.exceptions.ConfigValidationException, a QmQuaException subclass."""


def test_an_invalid_config_fails_at_once_instead_of_waiting_for_ports():
    class BrokenConfigManager(FakeManager):
        @override
        def open_qm(self, config: Any, **kwargs: Any) -> FakeQM:
            self.kwargs.append(kwargs)
            raise InvalidConfig("element q0.xy: upconverter 1 not found")

    manager = BrokenConfigManager()
    clock = FakeClock()
    runner = QMRuntimeRunner(
        QMBackendOptions(host="qm", poll_interval_s=1.0, queue_timeout_s=600.0),
        machine=FakeMachine(),
        manager=manager,
        qua_config={"version": 1},
        open_errors=(PortsTaken,),
        fatal_open_errors=(InvalidConfig,),
        cluster_key="qm/default",
        clock=clock,
        sleep=clock.sleep,
    )
    with pytest.raises(InvalidConfig, match="upconverter 1 not found"):
        runner.run(EXPERIMENT)
    assert len(manager.kwargs) == 1
    assert clock.sleeps == []


def test_busy_ports_are_still_retried_when_config_errors_are_fatal():
    manager = FakeManager(busy_attempts=2)
    clock = FakeClock()
    runner = QMRuntimeRunner(
        QMBackendOptions(host="qm", poll_interval_s=1.0),
        machine=FakeMachine(),
        manager=manager,
        qua_config={"version": 1},
        open_errors=(PortsTaken,),
        fatal_open_errors=(InvalidConfig,),
        cluster_key="qm/default",
        clock=clock,
        sleep=clock.sleep,
    )
    runner.run(EXPERIMENT)
    assert clock.sleeps == [1.0, 1.0]


def test_config_error_types_skips_names_a_qm_qua_release_lacks():
    class QmQuaException(Exception):
        pass

    class ConfigValidationException(QmQuaException):
        pass

    class QmInvalidSchemaError(QmQuaException):
        pass

    exceptions = types.SimpleNamespace(
        QmQuaException=QmQuaException,
        ConfigValidationException=ConfigValidationException,
        QmInvalidSchemaError=QmInvalidSchemaError,
        InvalidConfigError="not a class",
    )
    assert config_error_types(exceptions) == (ConfigValidationException, QmInvalidSchemaError)
