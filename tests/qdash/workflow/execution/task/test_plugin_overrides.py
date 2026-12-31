"""Before-hook overrides reach a ``BaseTask`` only as finite values it can take."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    InterceptDecision,
    ParameterDef,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    Unit,
    inputs,
)
from qdash.workflow.execution.task.inputs import plugin_overrides
from qdash.workflow.execution.task.inputs.plugin_overrides import apply_task_overrides

if TYPE_CHECKING:
    from collections.abc import Mapping

AMPLITUDE = ParameterDef(name="drive_amplitude", unit=Unit.none, description="Amplitude")


class OverriddenTask(BaseTask):
    name = "PluginOverrideTask"
    backend = "plugin_override_stub"
    task_type = "qubit"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        AMPLITUDE,
        detuning=InputParameterSpec.database_or_default(
            default=1.0, greater_than=0, parameter_name="detuning"
        ),
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
        "interval": RunParameterSpec(unit=Unit.ns, value_type="float", default=100.0),
        "window": RunParameterSpec(unit=Unit.ns, value_type="np.linspace", default=(0, 100, 51)),
    }

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={})

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


def test_finite_overrides_are_converted_by_the_task() -> None:
    task = OverriddenTask()

    apply_task_overrides(
        task, {"run": {"shots": "256", "interval": 50}, "input": {"drive_amplitude": "0.5"}}
    )

    assert task.run_parameters["shots"].value == 256
    assert task.run_parameters["interval"].value == 50.0
    assert task.run_overrides == {"shots": 256, "interval": 50.0}
    assert task.input_overrides == {"drive_amplitude": 0.5}


@pytest.mark.parametrize(
    ("key", "name", "value"),
    [
        ("run", "shots", float("inf")),
        ("run", "shots", float("nan")),
        ("run", "interval", float("-inf")),
        ("run", "interval", float("nan")),
        ("run", "interval", "1e400"),
        ("run", "shots", {"value": float("inf")}),
        ("input", "drive_amplitude", float("inf")),
        ("input", "drive_amplitude", float("nan")),
        ("input", "drive_amplitude", "1e400"),
    ],
)
def test_non_finite_overrides_are_skipped_and_keep_the_previous_value(
    caplog: pytest.LogCaptureFixture, key: str, name: str, value: object
) -> None:
    task = OverriddenTask()
    task.run_overrides["interval"] = 100.0

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        apply_task_overrides(task, {key: {name: value}})

    assert task.run_parameters["shots"].value == 1024
    assert task.run_parameters["interval"].value == 100.0
    assert task.run_overrides == {"interval": 100.0}
    assert task.input_overrides == {}
    assert f"override {name!r}" in caplog.text


def test_an_integer_too_large_for_the_parameter_is_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    task = OverriddenTask()

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        apply_task_overrides(task, {"run": {"interval": 10**400}})

    assert task.run_parameters["interval"].value == 100.0
    assert task.run_overrides == {}
    assert "'interval'" in caplog.text


@pytest.mark.parametrize(
    "value",
    [
        [0, "bad", 51],
        [0, True, 51],
        [0, float("nan"), 51],
        [0, 10**400, 51],
        {"value": [0, 100, 50.5], "value_type": "np.linspace"},
        {"value": [0, 10, 0.5], "value_type": "range"},
        {"value": [1.0, "x"], "value_type": "list"},
        {"value": [0, None, 2], "value_type": "np.arange"},
    ],
)
def test_malformed_sweep_overrides_are_skipped_and_keep_the_previous_value(
    caplog: pytest.LogCaptureFixture, value: object
) -> None:
    task = OverriddenTask()
    task.run_overrides["window"] = (0, 50, 26)
    task.run_parameters["window"].value = (0, 50, 26)

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        apply_task_overrides(task, {"run": {"window": value}})

    assert task.run_parameters["window"].value == (0, 50, 26)
    assert task.run_parameters["window"].value_type == "np.linspace"
    assert task.run_overrides == {"window": (0, 50, 26)}
    assert "override 'window'" in caplog.text


def test_well_formed_sweep_overrides_are_applied() -> None:
    task = OverriddenTask()

    apply_task_overrides(
        task, {"run": {"window": {"value": [0.0, 200, 101.0], "value_type": "np.linspace"}}}
    )

    assert task.run_parameters["window"].value == (0.0, 200, 101.0)
    assert task.run_overrides == {"window": (0.0, 200, 101.0)}


def test_read_only_decision_overrides_apply_like_plain_ones() -> None:
    plain, frozen = OverriddenTask(), OverriddenTask()
    overrides = {
        "run": {"shots": "256", "window": {"value": [0, 200, 101], "value_type": "np.linspace"}},
        "input": {"drive_amplitude": {"value": "0.5"}},
    }

    apply_task_overrides(plain, overrides)
    apply_task_overrides(frozen, InterceptDecision(overrides=overrides).overrides)

    assert frozen.run_overrides == plain.run_overrides
    assert frozen.input_overrides == plain.input_overrides == {"drive_amplitude": 0.5}


@pytest.mark.parametrize("value", [-1, 0, "-0.5"])
def test_input_overrides_outside_the_declared_bounds_are_skipped(
    caplog: pytest.LogCaptureFixture, value: object
) -> None:
    task = OverriddenTask()

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        apply_task_overrides(task, {"input": {"detuning": value, "drive_amplitude": 0.25}})

    assert task.input_overrides == {"drive_amplitude": 0.25}
    assert "override 'detuning'" in caplog.text
    assert "greater than 0" in caplog.text


def test_input_overrides_inside_the_declared_bounds_are_applied() -> None:
    task = OverriddenTask()

    apply_task_overrides(task, {"input": {"detuning": "0.5"}})

    assert task.input_overrides == {"detuning": 0.5}


def test_run_overrides_go_through_the_public_task_method() -> None:
    calls: list[Mapping[str, object]] = []

    class RecordingTask(OverriddenTask):
        @override
        def set_run_overrides(self, overrides: Mapping[str, object]) -> None:
            calls.append(dict(overrides))
            super().set_run_overrides(overrides)

    task = RecordingTask()

    apply_task_overrides(task, {"run": {"shots": "256"}})

    assert calls == [{"shots": "256"}]
    assert task.run_overrides == {"shots": 256}
