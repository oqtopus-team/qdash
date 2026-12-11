"""Calibration tasks of the ``minimal_lab`` backend, in both styles the plugin SDK supports.

``check_resonator`` is a function that :func:`~qdash.plugin_sdk.calibration_task` turns into
the ``CheckResonator`` task class; ``CheckRabi`` is a hand-written ``BaseTask`` subclass.
Both return their plot as a :class:`~qdash.plugin_sdk.FigureArtifact` built from Plotly JSON,
so the plugin needs no plotting library.

The QDash API cannot see a function-built task by parsing this file, so the plugin names
:data:`TASK_CATALOG` as the backend's declared ``task_catalog``. The API imports this module
only when it lists the backend's tasks.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    batch_run_stub,
    calibration_task,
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


@calibration_task(
    name="CheckResonator",
    backend="minimal_lab",
    task_type="qubit",
    documentation=TaskDocumentation(
        description="Sweeps the readout frequency and stores the reflection dip.",
        when_to_use="Run it first on a new qubit.",
    ),
    run_spec={
        "frequency_start": RunParameterSpec(unit=Unit.GHz, default=9.9, description="Sweep start"),
        "frequency_stop": RunParameterSpec(unit=Unit.GHz, default=10.3, description="Sweep stop"),
        "points": RunParameterSpec(value_type="int", default=401, description="Sweep points"),
    },
    output_spec={
        "readout_frequency": OutputParameterSpec(unit=Unit.GHz, description="Readout frequency"),
    },
)
def check_resonator(
    backend: BaseBackend, qid: str, *, run_params: Mapping[str, Any], task: BaseTask
) -> PostProcessResult:
    """Find the readout resonator by sweeping the readout frequency."""
    controller = controller_of(backend, task.name)
    frequencies = sweep(
        run_params["frequency_start"], run_params["frequency_stop"], run_params["points"]
    )
    signal = [controller.measure_reflection(qid, f) for f in frequencies]
    dip = min(range(len(signal)), key=signal.__getitem__)
    task.output_parameters["readout_frequency"].value = round(frequencies[dip], 6)
    figure = line_figure(
        frequencies, signal, f"Q{qid} resonator", "Frequency (GHz)", "Reflection (a.u.)"
    )
    return PostProcessResult(output_parameters=task.output_parameters, figures=[figure])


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
        return RunResult(raw_result={"amplitude": amplitudes, "population": population})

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

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} runs one qubit at a time")

    def run_value(self, key: str) -> Any:
        return self.run_parameters[key].get_value()


TASK_CATALOG: tuple[type[BaseTask], ...] = (check_resonator, CheckRabi)
"""The backend's declared task catalog: every task this module defines, for the QDash API."""
