"""A backend with real parameter files for the retraction tests: Dask workers import it too."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import uuid4

import yaml
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    DeferredCalibrationNoteCapability,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterExportCapability,
    RunResult,
)
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.plugin_services import ensure_server_services
from qdash.workflow.execution.dask_executor import WorkerResources
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

from ..core.fakes import REGISTRY, AmplitudeRunner, CheckAmplitude, CheckFreq, FakeBackend
from ._dask_fakes import SharedCalibrationStateStore, WorkerHistory

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash.plugin_sdk import (
        BaseBackend,
        BaseTask,
        ParamsUpdater,
        PostProcessResult,
        TaskDescriptorProtocol,
    )

AMPLITUDE = "control_amplitude"
"""Mapped to ``control_amplitude.yaml`` by the repository's own ``workflow.yaml``."""
DELAY = "capture_delay_ns"
"""Mapped to ``capture_delay.yaml``, which holds one value for the four qubits of a MUX."""


def label(qid: str) -> str:
    return f"Q{int(qid):02d}"


def native_amplitudes(params_dir: str | Path) -> dict[str, float]:
    """The amplitudes in the parameter file, by qubit label."""
    path = Path(params_dir) / f"{AMPLITUDE}.yaml"
    data = yaml.safe_load(path.read_text())["data"] if path.exists() else {}
    return {str(name): float(value) for name, value in data.items()}


def native_delay(params_dir: str | Path) -> float | None:
    """The capture delay of MUX 0 in the parameter file."""
    path = Path(params_dir) / "capture_delay.yaml"
    value = yaml.safe_load(path.read_text())["data"].get(0) if path.exists() else None
    return None if value is None else float(value)


@dataclass(frozen=True)
class YamlExport(ParameterExportCapability):
    """Exports to the files of ``params_dir`` through Qubex's own ``YamlParamsUpdater``."""

    params_dir: str

    @override
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        from qdash_qubex.config.params_updater import YamlParamsUpdater

        class PerQubit(YamlParamsUpdater):
            @override
            def _resolve_qubit_label(self, qid: str) -> str | None:
                return label(qid)

        ensure_server_services()
        return PerQubit(Path(self.params_dir))


PI, ECHO = "pi_params", "echo_params"
"""Categories of the calibration note."""


def master_note(params_dir: str | Path) -> dict[str, Any]:
    """The published ``note``, and the processes (``publishers``) that wrote to it."""
    path = Path(params_dir) / "master_note.json"
    return json.loads(path.read_text()) if path.exists() else {"note": {}, "publishers": []}


@dataclass(frozen=True)
class MasterNote(DeferredCalibrationNoteCapability):
    """Takes the entries of a qubit that changed in the backend's own note, as Qubex does, and
    keeps the published note in a file all processes share."""

    backend: NativeBackend

    @override
    def extract_note(
        self,
        *,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> Mapping[str, Any] | None:
        assert qid is not None
        known = self.backend.known_note
        changed = {
            category: {label(qid): deepcopy(entries[label(qid)])}
            for category, entries in self.backend.note.items()
            if entries.get(label(qid)) != known.get(category, {}).get(label(qid))
        }
        for category, entries in changed.items():
            known.setdefault(category, {}).update(entries)
        return changed

    @override
    def publish_note(
        self,
        *,
        note: Mapping[str, Any],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
    ) -> None:
        master = master_note(self.backend.params_dir)
        for category, entries in note.items():
            master["note"].setdefault(category, {}).update(entries)
        master["publishers"].append(os.getpid())
        (Path(self.backend.params_dir) / "master_note.json").write_text(json.dumps(master))

    @override
    def clear_note(
        self,
        *,
        parameter_names: Sequence[str],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str,
    ) -> None:
        master = master_note(self.backend.params_dir)
        if AMPLITUDE in parameter_names:
            master["note"].get(PI, {}).pop(label(qid), None)
        (Path(self.backend.params_dir) / "master_note.json").write_text(json.dumps(master))


class NativeBackend(FakeBackend):
    """Loads its parameter files and the published note when it connects, as a Qubex session
    does. What it notes afterwards stays its own until it is published.

    ``meanwhile`` runs once, while an amplitude is being measured."""

    def __init__(self, params_dir: str) -> None:
        super().__init__()
        self.params_dir = params_dir
        self.native: dict[str, float] = {}
        self.delay: float | None = None
        self.meanwhile: Callable[[], None] | None = None
        self.note: dict[str, dict[str, Any]] = {}
        self.known_note: dict[str, dict[str, Any]] = {}

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (*super().get_capabilities(), YamlExport(self.params_dir), MasterNote(self))

    @override
    def connect(self) -> None:
        super().connect()
        self.native = native_amplitudes(self.params_dir)
        self.delay = native_delay(self.params_dir)
        self.note = master_note(self.params_dir)["note"]
        self.known_note = deepcopy(self.note)

    def note_down(self, category: str, qid: str, value: float | None) -> None:
        """Note a measurement, and which pi pulses were published when it was made."""
        published = master_note(self.params_dir)["note"].get(PI, {})
        self.note.setdefault(category, {})[label(qid)] = {
            "value": value,
            "measured": uuid4().hex,
            "published": {name: entry["measured"] for name, entry in published.items()},
        }

    @override
    def disconnect(self) -> None:
        self.native, self.delay = {}, None

    def interject(self) -> None:
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            meanwhile()

    def used(self) -> list[float | None]:
        """Every amplitude a task measured with."""
        return [event[1] for event in self.events if event[0] == "used"]


class CalibratesAmplitude(CheckFreq):
    """Publishes a tenth of the frequency it reads as the amplitude."""

    name = "CalibratesAmplitude"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {AMPLITUDE: OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        measured = super().run(backend, qid)
        assert isinstance(backend, NativeBackend)
        backend.note_down(PI, qid, round(measured.raw_result / 10, 9))
        backend.interject()
        return measured

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={AMPLITUDE: round(run_result.raw_result / 10, 9)})


class RejectsAmplitude(CalibratesAmplitude):
    name = "RejectsAmplitude"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.reject("fit failed")


class InterjectingRunner(AmplitudeRunner):
    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        measured = super().run(backend, qids)
        backend.interject()
        return measured


class TunesMux(CheckAmplitude):
    """Publishes, for each qubit of one call, an amplitude of its own and the delay of its MUX."""

    name = "TunesMux"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        AMPLITUDE: OutputParameterSpec(),
        DELAY: OutputParameterSpec(unit="ns"),
    }

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = InterjectingRunner()

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        amplitude = run_result.raw_result[qid]
        return self.accept(outputs={AMPLITUDE: amplitude, DELAY: round(amplitude * 10) + 3})


class TunesAmplitudes(TunesMux):
    """Publishes only the amplitudes, which no two qubits share."""

    name = "TunesAmplitudes"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {AMPLITUDE: OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={AMPLITUDE: run_result.raw_result[qid]})


class DeviceLostError(RuntimeError):
    """The state of the device is unknown: the batch ends, ambiguous."""

    abort_batch_retry = True


class LosesTheDevice(TunesAmplitudes):
    """Notes what it measured of each qubit, and loses the device before it accepts qubit 1."""

    name = "LosesTheDevice"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        assert isinstance(backend, NativeBackend)
        if qid == "1":
            raise DeviceLostError("the controller stopped answering")
        backend.note_down(PI, qid, run_result.raw_result[qid])
        return super().postprocess(backend, qid, run_result)


class UsesNative(CheckFreq):
    """Measures with the amplitude its backend session loaded from the parameter files."""

    name = "UsesNative"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = dict[str, InputParameterSpec]()
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"echo": OutputParameterSpec()}

    def amplitude(self, backend: NativeBackend, qid: str) -> float | None:
        return backend.native.get(label(qid))

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, NativeBackend)
        backend.events.append(("used", self.amplitude(backend, qid)))
        backend.note_down(ECHO, qid, 1.0)
        return RunResult(raw_result=1.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"echo": run_result.raw_result})


class UsesStoredOrNative(UsesNative):
    """Measures with the stored amplitude, else with the one of the parameter files."""

    name = "UsesStoredOrNative"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        AMPLITUDE: InputParameterSpec.database_or_default(default=0.0)
    }

    @override
    def amplitude(self, backend: NativeBackend, qid: str) -> float | None:
        return self.input_float(AMPLITUDE) or super().amplitude(backend, qid)


class UsesDelay(UsesNative):
    """Measures with the capture delay its backend session loaded from the parameter files."""

    name = "UsesDelay"

    @override
    def amplitude(self, backend: NativeBackend, qid: str) -> float | None:
        return backend.delay


TASKS: dict[str, type[BaseTask]] = {
    **REGISTRY,
    **{
        task.name: task
        for task in (
            CalibratesAmplitude,
            RejectsAmplitude,
            TunesMux,
            TunesAmplitudes,
            LosesTheDevice,
            UsesNative,
            UsesStoredOrNative,
            UsesDelay,
        )
    },
}


@dataclass(frozen=True)
class NativeWorkerFactory:
    """A worker process on the shared store and the shared parameter files."""

    store_path: str
    params_dir: str

    def __call__(self) -> WorkerResources:
        return WorkerResources(
            backend=NativeBackend(self.params_dir),
            state_store=SharedCalibrationStateStore(self.store_path),
            history=TaskHistoryRecorder(WorkerHistory(), InMemoryChipHistoryRepository(), None),
            task_registry=TASKS,
        )
