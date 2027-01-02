"""Fake plugin tasks and backends shared by the V2 and V2-bridge tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchCapability,
    BatchRunner,
    BatchSpec,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    SessionModeCapability,
)
from qdash.plugin_sdk.wiring import WiringIR, wiring_rows_to_ir

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.repository.calibration_state import (
        CalibrationTarget,
        InMemoryCalibrationStateStore,
    )


FREQ = "qubit_frequency"


QID_TO_MUX = {"0": 0, "1": 0, "2": 1, "3": 1}


ROWS = [
    {"mux": 0, "read_out": "R21B-1", "ctrl": ["Q73A-1"]},
    {"mux": 1, "read_out": "R22B-1", "ctrl": ["Q74A-1"]},
]


class AmbiguousTimeout(RuntimeError):
    """The box stopped answering mid-measurement."""


@dataclass(frozen=True)
class FakeModes(SessionModeCapability):
    @property
    @override
    def default_mode(self) -> str | None:
        return "qubit"

    @override
    def task_mode(self, task_name: str) -> str | None:
        return "cr" if task_name == "CheckCR" else None


FAKE_BATCHES = BatchCapability(max_one_qubit_batch=64, max_two_qubit_batch=64)
"""What the fake backend measures in one call; it batches nothing unasked."""


class FakeBackend(BaseBackend):
    """A backend that measures up to 64 targets of a kind in one call, so a session's profile
    (or a step's ``batch``) decides how many it fuses."""

    name = "fake"
    capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), FAKE_BATCHES)

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    @override
    def connect(self) -> None:
        self.events.append(("connect",))

    @classmethod
    @override
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        return wiring_rows_to_ir(ROWS) if chip_id == "chip" else None


class AutoBatchingBackend(FakeBackend):
    """A fake backend that batches simultaneous tasks unasked, up to 64 targets, and sets
    no session mode of its own."""

    capabilities: ClassVar[tuple[Any, ...]] = (
        BatchCapability(
            max_one_qubit_batch=64,
            max_two_qubit_batch=64,
            auto_batch_modes=frozenset({"simultaneous"}),
        ),
    )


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
    """Measures any number of qubits in one simultaneous call, MUX-mates included."""

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        return BatchSpec(max_targets=64, mode="simultaneous", target_kind="one_qubit")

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


class CouplingRunner(AmplitudeRunner):
    """An amplitude runner declared for couplings only: it batches no qubits."""

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        return BatchSpec(max_targets=64, mode="simultaneous", target_kind="two_qubit")


class MisdeclaredAmplitude(CheckAmplitude):
    """A qubit task whose batch runner declares coupling targets: never fused."""

    name = "MisdeclaredAmplitude"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = CouplingRunner()


class TunedRunner(AmplitudeRunner):
    """An amplitude runner whose bounds its task's run parameters set."""

    def __init__(self, max_targets: int, disjoint_resources: bool) -> None:
        super().__init__()
        self.max_targets, self.disjoint_resources = max_targets, disjoint_resources

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        return BatchSpec(
            max_targets=self.max_targets,
            mode="simultaneous",
            target_kind="one_qubit",
            disjoint_resources=self.disjoint_resources,
        )


class TunedAmplitude(CheckAmplitude):
    """CheckAmplitude whose run parameters bound its batches: by default up to 4 qubits on
    shared resources; ``max_targets`` and ``disjoint`` (0 or 1) change that per run."""

    name = "TunedAmplitude"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "max_targets": RunParameterSpec(value_type="int", default=4),
        "disjoint": RunParameterSpec(value_type="int", default=0),
    }

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = TunedRunner(self.run_int("max_targets"), bool(self.run_int("disjoint")))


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


class RefineFreq(CheckFreq):
    """Reads the amplitude and refines the frequency, while ``MEANWHILE`` does something else
    to each of ``QUBITS``."""

    name = "RefineFreq"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        **CheckFreq.input_spec,
        "amplitude": InputParameterSpec.database_or_default(default=0.5),
    }
    QUBITS: ClassVar[set[str]] = set()
    MEANWHILE: ClassVar[Callable[[str], None]]

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        if qid in self.QUBITS:
            type(self).MEANWHILE(qid)
        return super().run(backend, qid)


def store_unreadable(
    store: InMemoryCalibrationStateStore, target: CalibrationTarget, name: str
) -> None:
    """Store a bool as ``name``, as a legacy document may hold: no write accepts one today."""
    data = store.read_parameters(target) or {}
    store.remove(target)
    store.seed(target, {**data, name: {"value": True, "unit": ""}})


class Echo(CheckFreq):
    """Reads the amplitude; its fit fails on ``FAILS``."""

    name = "Echo"
    input_spec = RefineFreq.input_spec
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"t2_echo": OutputParameterSpec()}
    FAILS: ClassVar[set[str]] = set()

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid in self.FAILS:
            return self.reject(f"no echo on {qid}")
        return self.accept(outputs={"t2_echo": 1.0})


READOUT = "readout_frequency"


class MuxScanRunner(AmplitudeRunner):
    """Measures several MUXes in one call, each on its representative."""

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        backend.events.append(("batch", "MuxScan", tuple(qids), self.participants))
        MuxScan.during(qids)
        return RunResult(raw_result=7.0)


class MuxScan(FakeTask):
    """Measures a whole MUX on its representative and finds a readout frequency for each
    qubit of it, 7.0 plus a tenth of the qubit ID; the fit fails on ``REJECTS``."""

    name = "MuxScan"
    is_mux_level = True
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {READOUT: OutputParameterSpec()}
    REJECTS: ClassVar[set[str]] = set()
    MEANWHILE: ClassVar[Callable[[], None] | None] = None
    """Called once, while the next scan measures."""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = MuxScanRunner()

    @property
    @override
    def batch_runner(self) -> BatchRunner | None:
        return self._runner

    @classmethod
    def during(cls, _qids: list[str]) -> None:
        meanwhile, MuxScan.MEANWHILE = MuxScan.MEANWHILE, None
        if meanwhile is not None:
            meanwhile()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid, self._runner.participants))
        self.during([qid])
        return RunResult(raw_result=7.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid in self.REJECTS:
            return self.reject(f"no resonance on {qid}")
        return self.accept(outputs={READOUT: round(run_result.raw_result + int(qid) / 10, 9)})


class ReadsReadout(CheckFreq):
    """Measures the frequency through the readout frequency a :class:`MuxScan` found."""

    name = "ReadsReadout"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        **CheckFreq.input_spec,
        READOUT: InputParameterSpec.database_or_default(default=6.0),
    }


CW = "qubit_frequency_cw"


class Publishing(CheckFreq):
    """One output published under two calibration parameter names, as Qubex's Chevron."""

    name = "Publishing"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(publish_targets=(FREQ, CW))
    }


REGISTRY: dict[str, type[BaseTask]] = {
    task.name: task for task in (CheckFreq, CheckAmplitude, Rejecting, Crashing, CheckCR)
}
