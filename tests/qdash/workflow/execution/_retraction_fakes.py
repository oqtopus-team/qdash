"""A backend with real parameter files for the retraction tests: Dask workers import it too."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import yaml
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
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
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseBackend, BaseTask, ParamsUpdater, PostProcessResult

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


class NativeBackend(FakeBackend):
    """Loads its parameter files when it connects, as a Qubex session does.

    ``meanwhile`` runs once, while an amplitude is being measured."""

    def __init__(self, params_dir: str) -> None:
        super().__init__()
        self.params_dir = params_dir
        self.native: dict[str, float] = {}
        self.delay: float | None = None
        self.meanwhile: Callable[[], None] | None = None

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (*super().get_capabilities(), YamlExport(self.params_dir))

    @override
    def connect(self) -> None:
        super().connect()
        self.native = native_amplitudes(self.params_dir)
        self.delay = native_delay(self.params_dir)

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
        backend.interject()
        return measured

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={AMPLITUDE: round(run_result.raw_result / 10, 9)})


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
        for task in (CalibratesAmplitude, TunesMux, UsesNative, UsesStoredOrNative, UsesDelay)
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
