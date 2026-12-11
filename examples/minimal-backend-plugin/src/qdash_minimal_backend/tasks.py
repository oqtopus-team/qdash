"""Calibration tasks of the ``minimal_lab`` backend.

The QDash API lists these tasks by parsing this file without importing it, so ``name``,
``task_type``, ``documentation``, and the parameter declarations stay literal.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    batch_run_stub,
)
from qdash_minimal_backend.backend import MinimalLabBackend, MockController


class MinimalLabTask(BaseTask):
    """Steps every ``minimal_lab`` task shares; it has no ``name``, so it is not registered."""

    backend: str = "minimal_lab"

    def controller(self, backend: BaseBackend) -> MockController:
        if not isinstance(backend, MinimalLabBackend):
            msg = f"{self.name} runs on the minimal_lab backend, not {backend.name!r}"
            raise TypeError(msg)
        return backend.get_instance()

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Replace each input's default with the value QDash stored for the qubit."""
        stored = backend.get_qubit_calibration_data(qid)
        for key, model in self.input_parameters.items():
            record = stored.get(key)
            if isinstance(record, Mapping) and record.get("value") is not None:
                model.value = record["value"]
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} runs one qubit at a time")

    def sweep(self, start: str, stop: str, points: str) -> list[float]:
        """Return evenly spaced points between two run parameters, both included."""
        low, high = self.run_value(start), self.run_value(stop)
        count = int(self.run_value(points))
        return [low + (high - low) * i / (count - 1) for i in range(count)]

    def run_value(self, key: str) -> Any:
        return self.run_parameters[key].get_value()


class CheckResonator(MinimalLabTask):
    """Find the readout resonator by sweeping the readout frequency."""

    name: str = "CheckResonator"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="Sweeps the readout frequency and stores the reflection dip.",
        when_to_use="Run it first on a new qubit.",
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "frequency_start": RunParameterSpec(unit=Unit.GHz, default=9.9, description="Sweep start"),
        "frequency_stop": RunParameterSpec(unit=Unit.GHz, default=10.3, description="Sweep stop"),
        "points": RunParameterSpec(value_type="int", default=401, description="Sweep points"),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "readout_frequency": OutputParameterSpec(unit=Unit.GHz, description="Readout frequency"),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        controller = self.controller(backend)
        frequencies = self.sweep("frequency_start", "frequency_stop", "points")
        signal = [controller.measure_reflection(qid, f) for f in frequencies]
        return RunResult(raw_result={"frequency": frequencies, "signal": signal})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        frequencies, signal = run_result.raw_result["frequency"], run_result.raw_result["signal"]
        dip = min(range(len(signal)), key=signal.__getitem__)
        self.output_parameters["readout_frequency"].value = round(frequencies[dip], 6)
        return PostProcessResult(output_parameters=self.output_parameters)


class CheckRabi(MinimalLabTask):
    """Find the pi-pulse amplitude by sweeping the drive amplitude."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="Sweeps the drive amplitude and stores the amplitude of the first maximum.",
        when_to_use="Run it after CheckResonator.",
        prerequisites=("readout_frequency stored by CheckResonator.",),
    )
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "readout_frequency": InputParameterSpec.database_or_default(
            default=10.0, unit=Unit.GHz, description="Readout frequency"
        ),
    }
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "amplitude_start": RunParameterSpec(unit=Unit.au, default=0.0, description="Sweep start"),
        "amplitude_stop": RunParameterSpec(unit=Unit.au, default=0.4, description="Sweep stop"),
        "points": RunParameterSpec(value_type="int", default=81, description="Sweep points"),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "pi_amplitude": OutputParameterSpec(unit=Unit.au, description="Pi pulse amplitude"),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        controller = self.controller(backend)
        readout = self.input_parameters["readout_frequency"].value or 0.0
        amplitudes = self.sweep("amplitude_start", "amplitude_stop", "points")
        population = [controller.measure_excited_population(qid, a, readout) for a in amplitudes]
        return RunResult(raw_result={"amplitude": amplitudes, "population": population})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        amplitudes = run_result.raw_result["amplitude"]
        population = run_result.raw_result["population"]
        peak = max(range(len(population)), key=population.__getitem__)
        self.output_parameters["pi_amplitude"].value = round(amplitudes[peak], 6)
        # Reject a flat response but keep the outputs, so the run can still be inspected.
        error = None if population[peak] >= 0.5 else "No Rabi oscillation; check readout_frequency"
        return PostProcessResult(output_parameters=self.output_parameters, validation_error=error)
