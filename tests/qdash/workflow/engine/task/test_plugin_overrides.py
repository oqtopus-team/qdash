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
    ParameterDef,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    Unit,
    batch_run_stub,
    inputs,
)
from qdash.workflow.engine.task import plugin_overrides
from qdash.workflow.engine.task.plugin_overrides import apply_task_overrides

if TYPE_CHECKING:
    from collections.abc import Mapping

AMPLITUDE = ParameterDef(name="drive_amplitude", unit=Unit.none, description="Amplitude")


class OverriddenTask(BaseTask):
    name = "PluginOverrideTask"
    backend = "plugin_override_stub"
    task_type = "qubit"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(AMPLITUDE)
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
        "interval": RunParameterSpec(unit=Unit.ns, value_type="float", default=100.0),
    }

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult(input_parameters=self.input_parameters)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={})

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError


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
