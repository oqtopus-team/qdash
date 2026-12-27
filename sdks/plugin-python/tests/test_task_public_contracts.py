"""``get_progress_plan`` and ``set_run_overrides`` are public ``BaseTask`` methods."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    PostProcessResult,
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    Unit,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


class _Task(BaseTask):
    # An empty name keeps the class out of the task registry.
    task_type = "qubit"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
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


class _PlannedTask(_Task):
    @override
    def get_progress_plan(self) -> ProgressPlan | None:
        return ProgressPlan(2, 5)


def test_progress_plan_defaults_to_none() -> None:
    assert _Task().get_progress_plan() is None


def test_progress_plan_can_be_overridden() -> None:
    assert _PlannedTask().get_progress_plan() == ProgressPlan(2, 5)


def test_set_run_overrides_converts_and_records_the_value() -> None:
    task = _Task()

    task.set_run_overrides({"shots": "256"})

    assert task.run_parameters["shots"].value == 256
    assert task.run_overrides == {"shots": 256}


def test_set_run_overrides_accepts_a_value_mapping() -> None:
    task = _Task()

    task.set_run_overrides({"shots": {"value": 512}})

    assert task.run_parameters["shots"].value == 512
    assert task.run_overrides == {"shots": 512}


def test_set_run_overrides_rejects_an_undeclared_name() -> None:
    with pytest.raises(ValueError, match="does not declare run parameter 'other'"):
        _Task().set_run_overrides({"other": 1})


def test_constructor_run_params_go_through_set_run_overrides() -> None:
    assert _Task({"run": {"shots": 128}}).run_overrides == {"shots": 128}


def test_private_alias_still_sets_run_overrides() -> None:
    task = _Task()

    task._set_run_overrides({"shots": 64})

    assert task.run_parameters["shots"].value == 64
    assert task.run_overrides == {"shots": 64}


def test_private_alias_delegates_to_an_overridden_public_method() -> None:
    calls: list[Mapping[str, object]] = []

    class _Recording(_Task):
        @override
        def set_run_overrides(self, overrides: Mapping[str, object]) -> None:
            calls.append(overrides)

    _Recording()._set_run_overrides({"shots": 1})

    assert calls == [{"shots": 1}]
