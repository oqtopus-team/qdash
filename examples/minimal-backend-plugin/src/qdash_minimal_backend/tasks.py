"""Calibration tasks of the ``minimal_lab`` backend, written as ``BaseTask`` subclasses.

``CheckResonator`` needs no stored input; ``CheckRabi`` reads the stored readout frequency in
its ``preprocess``. Both return their plot as a :class:`~qdash.plugin_sdk.FigureArtifact` built
from Plotly JSON, so the plugin needs no plotting library. Both also return their sweep as
:class:`~qdash.plugin_sdk.PreFitRawData` from ``extract_raw_data``, which QDash saves as a NetCDF
file before ``postprocess`` runs, so the sweep is kept even when the fit is rejected.

The plugin names :data:`TASK_CATALOG` as the backend's declared ``task_catalog``, so the QDash
API lists the live task classes instead of parsing this file. The API imports this module only
when it lists the backend's tasks.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
)
from qdash_minimal_backend.backend import MinimalLabBackend, MockController


def controller_of(backend: BaseBackend, task_name: str) -> MockController:
    """Return the mock controller of a ``minimal_lab`` backend."""
    if not isinstance(backend, MinimalLabBackend):
        msg = f"{task_name} runs on the minimal_lab backend, not {backend.name!r}"
        raise TypeError(msg)
    return backend.get_instance()


def sweep(start: float, stop: float, points: int) -> list[float]:
    """Return ``points`` evenly spaced values from ``start`` to ``stop``, both included."""
    return [start + (stop - start) * i / (points - 1) for i in range(points)]


def sweep_raw_data(
    qid: str, source: str, axis: str, x: list[float], y: list[float]
) -> PreFitRawData:
    """Return one measured sweep as raw data QDash saves before postprocessing."""
    return PreFitRawData(
        target=f"Q{qid}",
        data=np.asarray(y, dtype=float),
        axes={axis: np.asarray(x, dtype=float)},
        source_type=f"minimal_lab.{source}",
    )


def line_figure(
    x: list[float], y: list[float], title: str, x_title: str, y_title: str
) -> FigureArtifact:
    """Return a line plot as a figure QDash saves without Plotly installed."""
    return FigureArtifact(
        plotly_json={
            "data": [{"type": "scatter", "mode": "lines", "x": x, "y": y}],
            "layout": {
                "title": {"text": title},
                "xaxis": {"title": {"text": x_title}},
                "yaxis": {"title": {"text": y_title}},
            },
        }
    )


class CheckResonator(BaseTask):
    """Find the readout resonator by sweeping the readout frequency."""

    name: str = "CheckResonator"
    backend: str = "minimal_lab"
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
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Record the run parameters; this task reads no stored input."""
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        controller = controller_of(backend, self.name)
        frequencies = sweep(
            self.run_parameters["frequency_start"].get_value(),
            self.run_parameters["frequency_stop"].get_value(),
            self.run_parameters["points"].get_value(),
        )
        signal = [controller.measure_reflection(qid, f) for f in frequencies]
        return RunResult(raw_result={"qid": qid, "frequency": frequencies, "signal": signal})

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        raw = run_result.raw_result
        return [
            sweep_raw_data(raw["qid"], self.name, "frequency_ghz", raw["frequency"], raw["signal"])
        ]

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        frequencies = run_result.raw_result["frequency"]
        signal = run_result.raw_result["signal"]
        dip = min(range(len(signal)), key=signal.__getitem__)
        self.output_parameters["readout_frequency"].value = round(frequencies[dip], 6)
        figure = line_figure(
            frequencies, signal, f"Q{qid} resonator", "Frequency (GHz)", "Reflection (a.u.)"
        )
        return PostProcessResult(output_parameters=self.output_parameters, figures=[figure])


class CheckRabi(BaseTask):
    """Find the pi-pulse amplitude by sweeping the drive amplitude."""

    name: str = "CheckRabi"
    backend: str = "minimal_lab"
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
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        controller = controller_of(backend, self.name)
        readout = self.input_parameters["readout_frequency"].value or 0.0
        amplitudes = sweep(
            self.run_value("amplitude_start"),
            self.run_value("amplitude_stop"),
            self.run_value("points"),
        )
        population = [controller.measure_excited_population(qid, a, readout) for a in amplitudes]
        return RunResult(raw_result={"qid": qid, "amplitude": amplitudes, "population": population})

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        raw = run_result.raw_result
        return [
            sweep_raw_data(
                raw["qid"], self.name, "amplitude_au", raw["amplitude"], raw["population"]
            )
        ]

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        amplitudes = run_result.raw_result["amplitude"]
        population = run_result.raw_result["population"]
        peak = max(range(len(population)), key=population.__getitem__)
        self.output_parameters["pi_amplitude"].value = round(amplitudes[peak], 6)
        figure = line_figure(
            amplitudes, population, f"Q{qid} Rabi", "Amplitude (a.u.)", "Excited population"
        )
        # Reject a flat response but keep the outputs, so the run can still be inspected.
        error = None if population[peak] >= 0.5 else "No Rabi oscillation; check readout_frequency"
        return PostProcessResult(
            output_parameters=self.output_parameters, figures=[figure], validation_error=error
        )

    def run_value(self, key: str) -> Any:
        return self.run_parameters[key].get_value()


TASK_CATALOG: tuple[type[BaseTask], ...] = (CheckResonator, CheckRabi)
"""The backend's declared task catalog: every task this module defines, for the QDash API."""
