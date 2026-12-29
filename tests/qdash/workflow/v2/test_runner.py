"""Plugin ``BaseTask`` / ``BatchRunner`` / ``BaseBackend`` / ``TaskCall`` through the V2
engine, with in-memory fakes and no Prefect or database."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.calibration import TaskCall as SdkTaskCall
from qdash.datamodel.task_call import TaskCall as WorkerTaskCall
from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchRunner,
    BeforeTaskRunHook,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    SessionModeCapability,
)
from qdash.plugin_sdk.wiring import WiringIR, wiring_rows_to_ir
from qdash.workflow.v2 import (
    BatchPolicy,
    HardwareProfile,
    ParamStore,
    Runner,
    RunObserver,
    SerialPolicy,
    TaskCall,
    TaskRun,
    WavefrontPolicy,
    device_from_backend,
    plan_from_calls,
    task_spec_from_base_task,
)
from qdash.workflow.v2.model import CHIP_SCOPE, Batch, Claim, ParamKey

if TYPE_CHECKING:
    from collections.abc import Mapping

FREQ = "qubit_frequency"
QID_TO_MUX = {"0": 0, "1": 0, "2": 1, "3": 1}
ROWS = [
    {"mux": 0, "read_out": "R21B-1", "ctrl": ["Q73A-1"]},
    {"mux": 1, "read_out": "R22B-1", "ctrl": ["Q74A-1"]},
]


class AmbiguousTimeout(RuntimeError):
    """The box stopped answering mid-measurement."""


class RefusedBeforeMeasuring(RuntimeError):
    """The backend refused a run without touching the device."""


@dataclass(frozen=True)
class FakeModes(SessionModeCapability):
    @property
    @override
    def default_mode(self) -> str | None:
        return "qubit"

    @override
    def task_mode(self, task_name: str) -> str | None:
        return "cr" if task_name == "CheckCR" else None


@dataclass(frozen=True)
class RefuseQubit3(BeforeTaskRunHook):
    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        if qid == "3":
            raise RefusedBeforeMeasuring(f"{task_name} may not run on {qid}")


class FakeBackend(BaseBackend):
    name = "fake"
    capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(),)

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    @override
    def connect(self) -> None:
        self.events.append(("connect",))

    @classmethod
    @override
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        return wiring_rows_to_ir(ROWS) if chip_id == "chip" else None


class HookedBackend(FakeBackend):
    capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), RefuseQubit3())


class FakeTask(BaseTask):
    backend = "fake"
    task_type = "qubit"


class CheckFreq(FakeTask):
    """Measures the frequency shifted by ``detuning``: one qubit per call."""

    name = "CheckFreq"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0)
    }
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "detuning": RunParameterSpec(value_type="float", default=0.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {FREQ: OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        frequency = self.input_float(FREQ)
        assert frequency is not None
        return RunResult(raw_result=round(frequency + self.run_float("detuning"), 9))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={FREQ: run_result.raw_result})


class AmplitudeRunner(BatchRunner):
    def __init__(self) -> None:
        self.frequency: dict[str, float] = {}
        self.participants: dict[str, list[str]] | None = None

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        backend.events.append(("resolve", qid))
        stored = backend.get_qubit_calibration_data(qid)
        self.frequency[qid] = stored[FREQ]["value"] if FREQ in stored else 5.0

    @override
    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        self.participants = dict(participants_by_rep)

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        assert self.participants == {}, "prepare_mux_participants must run first"
        backend.events.append(("batch", "CheckAmplitude", tuple(qids)))
        return RunResult(raw_result={q: round(self.frequency[q] / 10, 9) for q in qids})


class CheckAmplitude(FakeTask):
    """Reads the frequency, writes an amplitude; measures many qubits in one call."""

    name = "CheckAmplitude"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"amplitude": OutputParameterSpec()}

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = AmplitudeRunner()

    @property
    @override
    def batch_runner(self) -> BatchRunner | None:
        return self._runner

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        frequency = self.input_float(FREQ)
        assert frequency is not None
        return RunResult(raw_result={qid: round(frequency / 10, 9)})

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"amplitude": run_result.raw_result[qid]})


class Rejecting(CheckFreq):
    name = "Rejecting"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.reject("fit failed")


class Crashing(CheckFreq):
    name = "Crashing"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        raise AmbiguousTimeout("box timed out mid-sequence")


class CheckCR(FakeTask):
    name = "CheckCR"
    task_type = "coupling"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "control_frequency": InputParameterSpec.database_or_default(
            default=5.0, qid_role="control", parameter_name=FREQ
        ),
        "target_frequency": InputParameterSpec.database_or_default(
            default=5.0, qid_role="target", parameter_name=FREQ
        ),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "cr_amplitude": OutputParameterSpec(),
        "control_shift": OutputParameterSpec(qid_role="control"),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        control, target = (
            self.input_float("control_frequency"),
            self.input_float("target_frequency"),
        )
        assert control is not None and target is not None
        return RunResult(raw_result=round(control - target, 9))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"cr_amplitude": run_result.raw_result, "control_shift": 0.5})


REGISTRY: dict[str, type[BaseTask]] = {
    task.name: task for task in (CheckFreq, CheckAmplitude, Rejecting, Crashing, CheckCR)
}


def seeded_store(**frequencies: float) -> ParamStore:
    store = ParamStore()
    for qid, value in frequencies.items():
        store.commit((qid.lstrip("q"), FREQ), value, at=-1.0, source_op_id="seed")
    return store


def make_runner(backend: FakeBackend, **kwargs: Any) -> Runner:
    device = device_from_backend(backend, QID_TO_MUX, chip_id="chip")
    profile = HardwareProfile("fake", max_batch_size=8)
    return Runner(device, backend, REGISTRY, profile=profile, **kwargs)


def test_task_spec_reflects_plugin_declarations():
    single = task_spec_from_base_task(CheckFreq)
    assert single.reads == (FREQ,)
    assert single.writes == (FREQ,)
    assert single.roles == ("drive", "readout")
    assert not single.fusable
    assert single.outputs_optional
    fused = task_spec_from_base_task(CheckAmplitude)
    assert fused.fusable
    assert fused.writes == ("amplitude",)
    coupling = task_spec_from_base_task(CheckCR, mode="cr")
    assert coupling.reads == (f"control.{FREQ}", f"target.{FREQ}")
    assert coupling.writes == ("cr_amplitude", "control.control_shift")
    assert coupling.mode == "cr"

    class MuxLevel(CheckFreq):
        name = "MuxLevel"
        is_mux_level = True

    with pytest.raises(ValueError, match="MUX-level"):
        task_spec_from_base_task(MuxLevel)


def test_device_from_backend_uses_wiring_or_stays_unmapped():
    backend = FakeBackend()
    device = device_from_backend(backend, QID_TO_MUX, couplings=[("0", "2")], chip_id="chip")
    assert device.claims_for("0", "readout") == frozenset({Claim("module:read_out:R21B")})
    assert device.distance("0", "2") == 1.0
    unmapped = device_from_backend(backend, QID_TO_MUX)
    claims = unmapped.op_claims(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY).ops[0])
    assert Claim(CHIP_SCOPE, mode="exclusive:step:CheckFreq@0") in claims


def test_plan_from_qdash_task_calls_keeps_ids_params_and_directed_pairs():
    calls = [
        WorkerTaskCall(name="CheckFreq", call_id="coarse", run={"detuning": 0.5}),
        SdkTaskCall(name="CheckFreq", call_id="fine", run={"detuning": 0.01}),
    ]
    plan = plan_from_calls(["0", "1"], calls, REGISTRY, step_id="ramsey", backend=FakeBackend())
    coarse, fine = plan.ops[0], plan.ops[1]
    assert (coarse.call_id, fine.call_id) == ("coarse", "fine")
    assert coarse.run_params["detuning"]["value"] == 0.5
    assert fine.run_params == {"detuning": 0.01}
    assert fine.after == {coarse.op_id}
    assert coarse.mode == "qubit"
    assert not coarse.fusable
    pairs = plan_from_calls(
        ["0-1", "3-2"], [TaskCall("CheckCR")], REGISTRY, backend=FakeBackend(), is_two_qubit=True
    )
    assert [op.sites for op in pairs.ops] == [("0-1",), ("3-2",)]
    assert pairs.ops[1].qubits == ("3", "2")
    assert pairs.ops[0].mode == "cr"
    with pytest.raises(ValueError, match="not a coupling"):
        plan_from_calls(["0"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)
    with pytest.raises(ValueError, match="qubit task, targets are couplings"):
        plan_from_calls(["0-1"], [TaskCall("CheckFreq")], REGISTRY, is_two_qubit=True)
    with pytest.raises(ValueError, match="repeat"):
        plan_from_calls(["0-1", "0-1"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)


def test_single_op_runs_and_commits_to_the_store():
    backend = FakeBackend()
    runner = make_runner(backend, store=seeded_store(q0=5.0))
    plan = plan_from_calls(["0"], [TaskCall("CheckFreq", run={"detuning": 0.25})], REGISTRY)
    summary = runner.run(plan)
    assert summary.status_counts == {"committed": 1}
    assert summary.final_values[("0", FREQ)] == 5.25
    assert summary.batches_executed == 1
    assert backend.events == [("run", "CheckFreq", "0")]
    assert summary.failed_ops == ()


def test_fusable_task_runs_once_for_many_qubits_and_single_task_does_not():
    backend = FakeBackend()
    runner = make_runner(backend, store=seeded_store(q0=5.0, q1=6.0, q2=7.0, q3=8.0))
    qubits = ["0", "1", "2", "3"]
    summary = runner.run(plan_from_calls(qubits, [TaskCall("CheckAmplitude")], REGISTRY))
    assert summary.status_counts == {"committed": 4}
    batches = [e for e in backend.events if e[0] == "batch"]
    assert batches == [("batch", "CheckAmplitude", ("0", "1", "2", "3"))]
    assert summary.final_values[("3", "amplitude")] == 0.8
    backend.events.clear()
    runner.run(plan_from_calls(qubits, [TaskCall("CheckFreq")], REGISTRY))
    singles = [e for e in backend.events if e[0] == "run"]
    assert sorted(e[2] for e in singles) == qubits
    assert all(e[0] != "batch" for e in backend.events)


def test_coarse_then_fine_calls_run_in_order_with_their_own_parameters():
    backend = FakeBackend()
    runner = make_runner(backend, store=seeded_store(q0=5.0))
    calls = [
        WorkerTaskCall(name="CheckFreq", call_id="coarse", run={"detuning": 0.5}),
        WorkerTaskCall(name="CheckFreq", call_id="fine", run={"detuning": 0.01}),
    ]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    assert summary.measured == {
        "step:coarse@0": {FREQ: 5.5},
        "step:fine@0": {FREQ: 5.51},
    }
    assert summary.final_values[("0", FREQ)] == 5.51


def test_coupling_tasks_read_control_and_target_and_write_by_role():
    backend = FakeBackend()
    runner = make_runner(backend, store=seeded_store(q0=5.0, q1=4.5, q2=6.0, q3=5.0))
    plan = plan_from_calls(["0-1", "3-2"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)
    summary = runner.run(plan)
    assert summary.final_values[("0-1", "cr_amplitude")] == 0.5
    assert summary.final_values[("3-2", "cr_amplitude")] == -1.0
    assert summary.final_values[("0", "control_shift")] == 0.5
    assert summary.final_values[("3", "control_shift")] == 0.5
    assert ("1", "control_shift") not in summary.final_values


def test_update_false_measures_without_storing():
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0))
    call = WorkerTaskCall(
        name="CheckFreq", run={"detuning": 1.0}, update_calibration_parameters=False
    )
    summary = runner.run(plan_from_calls(["0"], [call], REGISTRY))
    assert summary.status_counts == {"committed": 1}
    assert summary.measured["step:CheckFreq@0"] == {FREQ: 6.0}
    assert summary.final_values[("0", FREQ)] == 5.0


@pytest.mark.parametrize(
    ("on_failure", "next_status"), [("stop", "blocked"), ("continue", "committed")]
)
def test_rejected_result_stores_nothing_and_obeys_on_failure(on_failure, next_status):
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0))
    calls = [
        TaskCall("Rejecting", run={"detuning": 3.0}, on_failure=on_failure),
        TaskCall("CheckFreq", run={"detuning": 0.1}),
    ]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    engine = runner.engine
    assert engine is not None
    assert engine.status("step:Rejecting@0") == "failed"
    assert "fit failed" in summary.errors["step:Rejecting@0"]
    assert engine.status("step:CheckFreq@0") == next_status
    expected = 5.1 if next_status == "committed" else 5.0
    assert summary.final_values[("0", FREQ)] == expected
    assert summary.quarantined_resources == ()


def test_measurement_exception_quarantines_unless_declared_clean():
    calls = [TaskCall("Crashing")]
    ambiguous = make_runner(FakeBackend(), store=seeded_store(q0=5.0))
    summary = ambiguous.run(plan_from_calls(["0", "2"], calls, REGISTRY))
    assert summary.status_counts == {"ambiguous": 2}
    assert "module:read_out:R21B" in summary.quarantined_resources
    assert summary.final_values == {("0", FREQ): 5.0}
    clean = make_runner(FakeBackend(), clean_errors=(AmbiguousTimeout,))
    summary = clean.run(plan_from_calls(["0"], calls, REGISTRY))
    assert summary.status_counts == {"failed": 1}
    assert summary.quarantined_resources == ()


def test_backend_refusal_before_measuring_is_a_clean_failure():
    backend = HookedBackend()
    runner = make_runner(backend, store=seeded_store(q2=5.0, q3=5.0))
    summary = runner.run(plan_from_calls(["2", "3"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.failed_ops == ("step:CheckFreq@3",)
    assert summary.quarantined_resources == ()
    assert "not started" in summary.errors["step:CheckFreq@3"]
    assert summary.final_values[("2", FREQ)] == 5.0


def test_policies_reach_the_same_store():
    qubits = ["0", "1", "2", "3"]
    calls = [
        TaskCall("CheckFreq", call_id="coarse", run={"detuning": 0.5}),
        TaskCall("CheckAmplitude"),
        TaskCall("CheckFreq", call_id="fine", run={"detuning": 0.01}),
    ]
    finals = []
    for policy in (SerialPolicy(), WavefrontPolicy(), BatchPolicy()):
        backend = FakeBackend()
        runner = make_runner(
            backend, store=seeded_store(q0=5.0, q1=6.0, q2=7.0, q3=8.0), policy=policy
        )
        summary = runner.run(plan_from_calls(qubits, calls, REGISTRY))
        assert summary.status_counts == {"committed": 12}
        finals.append(summary.final_values)
    assert finals[0] == finals[1] == finals[2]
    assert finals[0][("2", "amplitude")] == 0.75


class Recorder(RunObserver):
    """Records every callback it receives."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    @override
    def on_batch_start(self, batch: Batch, now: float) -> None:
        self.calls.append(("batch", batch.op_ids))

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.calls.append(("result", op.op_id, target, dict(committed), type(result).__name__))

    @override
    def on_task_error(
        self, op: TaskRun, target: str, error: str, *, ambiguous: bool, now: float
    ) -> None:
        self.calls.append(("error", op.op_id, ambiguous))

    @override
    def on_quarantine(self, resources: tuple[str, ...], reason: str, now: float) -> None:
        self.calls.append(("quarantine", resources))


class Broken(RunObserver):
    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        raise RuntimeError("database down")

    @override
    def on_quarantine(self, resources: tuple[str, ...], reason: str, now: float) -> None:
        raise RuntimeError("ui down")


def test_observers_see_batches_results_and_unstored_measurements():
    recorder = Recorder()
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0), observers=[recorder])
    calls = [
        TaskCall("CheckFreq", call_id="stored", run={"detuning": 0.5}),
        TaskCall("CheckFreq", call_id="probe", run={"detuning": 1.0}, update_params=False),
    ]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    assert recorder.calls == [
        ("batch", ("step:stored@0",)),
        ("result", "step:stored@0", "0", {("0", FREQ): 5.5}, "PostProcessResult"),
        ("batch", ("step:probe@0",)),
        ("result", "step:probe@0", "0", {}, "PostProcessResult"),
    ]
    assert summary.final_values[("0", FREQ)] == 5.5
    assert summary.measured["step:probe@0"] == {FREQ: 6.5}


def test_observers_see_failures_blocks_and_quarantine():
    recorder = Recorder()
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0, q2=5.0), observers=[recorder])
    runner.run(plan_from_calls(["0"], [TaskCall("Rejecting"), TaskCall("CheckFreq")], REGISTRY))
    runner.run(plan_from_calls(["2"], [TaskCall("Crashing")], REGISTRY))
    errors = [c for c in recorder.calls if c[0] in ("error", "quarantine")]
    assert errors[0] == ("error", "step:Rejecting@0", False)
    assert errors[1] == ("error", "step:CheckFreq@0", False)
    assert errors[2] == ("error", "step:Crashing@2", True)
    assert errors[3][0] == "quarantine"
    assert "module:read_out:R22B" in errors[3][1]
    assert not any(c[0] == "result" for c in recorder.calls)


def test_a_broken_observer_never_changes_the_run():
    backend = FakeBackend()
    previous = object()
    backend._calibration_data_provider = previous  # ty: ignore[invalid-assignment]
    recorder = Recorder()
    runner = make_runner(backend, store=seeded_store(q0=5.0), observers=[Broken(), recorder])
    stored = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    crashed = runner.run(plan_from_calls(["2"], [TaskCall("Crashing")], REGISTRY))
    assert stored.status_counts == {"committed": 1}
    assert stored.observer_errors == ("Broken: RuntimeError('database down')",)
    assert crashed.observer_errors == ("Broken: RuntimeError('ui down')",)
    assert ("result", "step:CheckFreq@0", "0", {("0", FREQ): 5.0}, "PostProcessResult") in (
        recorder.calls
    )
    assert "module:read_out:R22B" in runner.quarantined
    assert backend._calibration_data_provider is previous
