"""Calibration tasks of the ``frozen_lab`` backend, in both styles SDK 1.0.0 offers.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
``CheckFrozenT1`` is a ``BaseTask`` subclass declared from shared ``ParameterDef`` values;
``check_frozen_resonator`` is a function :func:`calibration_task` turns into a task class.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    PNG_SIGNATURE,
    BaseBackend,
    BaseTask,
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskWarning,
    Unit,
    batch_run_stub,
    calibration_task,
    convert_unit,
    inputs,
    outputs,
    set_figure_role,
)
from tests.compatibility.plugins.sdk_v1_0.minimal_backend.backend import (
    FrozenController,
    FrozenLabBackend,
)

BACKEND = "frozen_lab"

qubit_frequency = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="Qubit freq")
readout_frequency = ParameterDef(
    name="readout_frequency", unit=Unit.GHz, description="Readout frequency"
)
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
t1_ns = ParameterDef(name="t1_ns", unit=Unit.ns, description="T1 time in nanoseconds")


def controller_of(backend: BaseBackend) -> FrozenController:
    """The in-memory controller of a ``frozen_lab`` backend."""
    if not isinstance(backend, FrozenLabBackend):
        msg = f"frozen_lab tasks run on the frozen_lab backend, not {backend.name!r}"
        raise TypeError(msg)
    return backend.get_instance()


def plotly_line(x: list[float], y: list[float], title: str) -> dict[str, Any]:
    """A Plotly figure as JSON, so the plugin needs no plotting library."""
    return {
        "data": [{"type": "scatter", "mode": "lines", "x": x, "y": y}],
        "layout": {"title": {"text": title}},
    }


class CheckFrozenT1(BaseTask):
    """Measure T1 from the stored qubit frequency, as an SDK 1.0.0 class task."""

    name: str = "CheckFrozenT1"
    backend: str = BACKEND
    task_type: str = "qubit"
    timeout: int = 600
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="Measures T1 at the stored qubit frequency.",
        when_to_use="After the qubit frequency is known.",
    )
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        qubit_frequency.required(parameter_aliases=("legacy_qubit_frequency",)),
        readout_frequency.or_default(7.0),
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "delays": RunParameterSpec(value_type="range", default=(0, 100, 20), unit=Unit.us),
        "shots": RunParameterSpec(value_type="int", default=128, description="Shots"),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(t1, t1_ns)

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        stored = backend.get_qubit_calibration_data(qid)
        for key, model in self.input_parameters.items():
            spec = type(self).input_spec[key]
            for name in (key, *spec.parameter_aliases):
                record = stored.get(name)
                if isinstance(record, Mapping) and record.get("value") is not None:
                    model.value = record["value"]
                    break
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        controller = controller_of(backend)
        delays = list(self.run_parameters["delays"].get_value())
        return RunResult(raw_result={"delays": delays, "t1_us": controller.t1_us(qid)})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        value = run_result.raw_result["t1_us"]
        self.output_parameters["t1"].value = value
        self.output_parameters["t1_ns"].value = convert_unit(value, Unit.us, Unit.ns)
        delays = [float(delay) for delay in run_result.raw_result["delays"]]
        figure = set_figure_role(
            FigureArtifact(
                png_bytes=PNG_SIGNATURE + b"frozen-t1",
                plotly_json=plotly_line(delays, [1.0 for _ in delays], f"Q{qid} T1"),
            ),
            "raw",
        )
        warnings = []
        if value < 45.0:
            warnings.append(TaskWarning(code="short_t1", message=f"T1 {value} us is short"))
        return PostProcessResult(
            output_parameters=self.output_parameters, figures=[figure], warnings=warnings
        )

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} runs one qubit at a time")


@calibration_task(
    name="CheckFrozenResonator",
    backend=BACKEND,
    task_type="qubit",
    documentation=TaskDocumentation(description="Finds the frozen readout resonator."),
    run_spec={"points": RunParameterSpec(value_type="int", default=11, description="Points")},
    output_spec={
        "readout_frequency": OutputParameterSpec(unit=Unit.GHz, description="Readout frequency")
    },
)
def check_frozen_resonator(
    backend: BaseBackend, qid: str, *, run_params: Mapping[str, Any], task: BaseTask
) -> PostProcessResult:
    """Read the resonator frequency off the controller, with a Plotly-only figure."""
    frequency = controller_of(backend).resonator_ghz(qid)
    task.output_parameters["readout_frequency"].value = frequency
    points = [frequency + 0.001 * i for i in range(run_params["points"])]
    figure = FigureArtifact(plotly_json=plotly_line(points, points, f"Q{qid} resonator"))
    return PostProcessResult(output_parameters=task.output_parameters, figures=[figure])


TASK_CATALOG: tuple[type[BaseTask], ...] = (CheckFrozenT1, check_frozen_resonator)
"""The declared task catalog the API lists without parsing this module."""
