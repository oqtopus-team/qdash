"""Typed task parameter access: ``task.inputs``, ``ParameterDef`` keys, and keyed accept."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, assert_type

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskInputs,
    Unit,
    inputs,
    outputs,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

t1 = ParameterDef(name="t1", unit=Unit.us, description="T1")
qubit_frequency = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="f01")
count: ParameterDef[int] = ParameterDef(
    name="count", unit=Unit.none, description="Count", value_type="int"
)
undeclared = ParameterDef(name="undeclared", unit=Unit.none, description="Not an input")


class _Task(BaseTask):
    """Implements the abstract hooks; subclasses declare parameters."""

    backend = "typed_access_lab"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.reject("unused")


class InputsTask(_Task):
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        t1,
        count.optional(),
        qubit_frequency.optional(),
        control_qubit_frequency=qubit_frequency.role("control").optional(),
        seed_t1=t1.role("target").optional(),
    )
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(t1, qubit_frequency)


def _inputs_task(**values: Any) -> InputsTask:
    task = InputsTask()
    for key, value in values.items():
        task.input_parameters[key].value = value
    return task


def test_inputs_reads_the_declared_input_of_each_definition_and_role() -> None:
    task = _inputs_task(
        t1=25.0, count=7, qubit_frequency=5.1, control_qubit_frequency=4.9, seed_t1=31
    )

    assert isinstance(task.inputs, TaskInputs)
    assert task.inputs[t1] == 25.0
    assert task.inputs[qubit_frequency] == 5.1
    assert task.inputs[qubit_frequency.role("control")] == 4.9
    # A keyword input reads the parameter it names, decoded with its value type.
    seed = task.inputs[t1.role("target")]
    assert (seed, type(seed)) == (31.0, float)
    value = task.inputs[count]
    assert (value, type(value)) == (7, int)


def test_inputs_types_follow_the_definition() -> None:
    task = _inputs_task(t1=25.0, count=7)

    assert_type(task.inputs[t1], float)
    assert_type(task.inputs[count], int)
    assert_type(task.inputs.get(count), int | None)
    assert_type(task.inputs.get(qubit_frequency.role("control")), float | None)


def test_inputs_reads_input_parameters_live() -> None:
    task = _inputs_task(t1=25.0)
    view = task.inputs

    task.input_parameters["t1"].value = 40.0
    assert view[t1] == 40.0
    shared = task.input_parameters
    task.input_parameters = {**shared, "t1": shared["t1"].model_copy(update={"value": 12.0})}
    assert view[t1] == 12.0


def test_inputs_rejects_an_undeclared_definition_or_role() -> None:
    task = _inputs_task(t1=25.0)

    with pytest.raises(KeyError, match="'undeclared' with qid_role 'self'"):
        task.inputs[undeclared]
    with pytest.raises(KeyError, match="'t1' with qid_role 'control'"):
        task.inputs.get(t1.role("control"))
    with pytest.raises(TypeError, match="ParameterDef or ParameterRef"):
        task.inputs["t1"]  # ty: ignore[invalid-argument-type]


def test_inputs_rejects_a_definition_declared_under_several_keys() -> None:
    class Ambiguous(_Task):
        input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(t1, seed_t1=t1)

    task = Ambiguous()
    task.input_parameters["t1"].value = 1.0

    with pytest.raises(ValueError, match=r"several inputs \('t1', 'seed_t1'\)"):
        task.inputs[t1]
    with pytest.raises(ValueError, match="several inputs"):
        task.inputs.get(t1)


def test_inputs_item_requires_a_value_and_get_returns_none() -> None:
    task = _inputs_task()

    with pytest.raises(ValueError, match="'qubit_frequency' is missing"):
        task.inputs[qubit_frequency]
    assert task.inputs.get(qubit_frequency) is None
    assert task.inputs.get(qubit_frequency, unit=Unit.MHz) is None


@pytest.mark.parametrize(
    ("value", "error", "match"),
    [
        (True, ValueError, "not a bool"),
        (float("nan"), ValueError, "must be finite"),
        (float("inf"), ValueError, "must be finite"),
        ("25.0", TypeError, "must be a number"),
    ],
)
def test_inputs_rejects_values_that_are_not_finite_numbers(
    value: object, error: type[Exception], match: str
) -> None:
    task = _inputs_task()
    # Assignment skips ParameterModel validation, like a value changed after resolution.
    task.input_parameters["t1"].value = value  # ty: ignore[invalid-assignment]

    with pytest.raises(error, match=match):
        task.inputs[t1]
    with pytest.raises(error, match=match):
        task.inputs.get(t1)


def test_inputs_rejects_a_numpy_bool() -> None:
    np = pytest.importorskip("numpy")
    task = _inputs_task()
    task.input_parameters["t1"].value = np.bool_(True)

    with pytest.raises(ValueError, match="not a bool"):
        task.inputs[t1]


def test_inputs_rejects_a_non_integral_int_input() -> None:
    task = _inputs_task(count=2.5)

    with pytest.raises(ValueError, match="must be an integer"):
        task.inputs[count]


def test_inputs_get_converts_float_units_only() -> None:
    task = _inputs_task(t1=25.0, count=3, qubit_frequency=5.0)
    task.input_parameters["qubit_frequency"].unit = "GHz"
    task.input_parameters["t1"].unit = ""

    assert task.inputs.get(qubit_frequency, unit=Unit.MHz) == pytest.approx(5000.0)
    assert task.inputs.get(qubit_frequency, unit="GHz") == 5.0
    with pytest.raises(ValueError, match="no unit to convert"):
        task.inputs.get(t1, unit=Unit.ns)
    with pytest.raises(ValueError, match="does not convert"):
        task.inputs.get(qubit_frequency, unit=Unit.ns)
    with pytest.raises(ValueError, match="integer and is not converted"):
        task.inputs.get(count, unit=Unit.none)


def test_inputs_get_refuses_a_conversion_that_overflows() -> None:
    task = _inputs_task(qubit_frequency=1e308)
    task.input_parameters["qubit_frequency"].unit = "GHz"

    with pytest.raises(ValueError, match="is not finite in 'Hz'"):
        task.inputs.get(qubit_frequency, unit=Unit.Hz)
    with pytest.raises(ValueError, match="is not finite in 'Hz'"):
        task.input_float("qubit_frequency", unit=Unit.Hz)


def test_inputs_treat_a_declared_input_absent_from_input_parameters_as_missing() -> None:
    task = _inputs_task(t1=25.0)
    del task.input_parameters["t1"]

    with pytest.raises(ValueError, match="'t1' is missing"):
        task.inputs[t1]
    assert task.inputs.get(t1) is None
    assert task.inputs.get(t1, unit=Unit.ns) is None
    with pytest.raises(KeyError, match="'undeclared'"):
        task.inputs.get(undeclared)


def test_a_task_without_run_params_keeps_its_run_spec() -> None:
    declared = {"shots": RunParameterSpec(value_type="int", default=1)}

    class Legacy(_Task):
        run_spec: ClassVar[Mapping[str, RunParameterSpec]] = declared

    class LegacyChild(Legacy):
        pass

    assert Legacy.run_spec is declared
    assert LegacyChild.run_spec is declared


class OutputTask(_Task):
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(
        t1, qubit_frequency.publish("control_frequency")
    )


def test_accept_takes_outputs_keyed_by_definition() -> None:
    result = OutputTask().accept(outputs={t1: (25.0, 0.5), qubit_frequency: 5.1})

    assert list(result.output_parameters) == ["t1", "qubit_frequency"]
    assert (result.output_parameters["t1"].value, result.output_parameters["t1"].error) == (
        25.0,
        0.5,
    )
    assert result.output_parameters["t1"].unit == "μs"
    assert result.output_parameters["qubit_frequency"].value == 5.1


def test_accept_takes_names_and_definitions_together() -> None:
    mixed: dict[str | ParameterDef[Any], float] = {"t1": 25.0, qubit_frequency: 5.1}
    result = OutputTask().accept(outputs=mixed)

    assert set(result.output_parameters) == {"t1", "qubit_frequency"}
    assert OutputTask().accept(outputs={"t1": 1.0}).output_parameters["t1"].value == 1.0


def test_accept_rejects_an_output_given_twice_or_an_unknown_key() -> None:
    task = OutputTask()
    twice: dict[str | ParameterDef[Any], float] = {"t1": 25.0, t1: 26.0}

    with pytest.raises(ValueError, match="'t1' is given more than once"):
        task.accept(outputs=twice)
    with pytest.raises(ValueError, match="does not declare output 'undeclared'"):
        task.accept(outputs={undeclared: 1.0})
    with pytest.raises(TypeError, match="keyed by its name or ParameterDef"):
        task.accept(outputs={1: 1.0})  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="bool"):
        task.accept(outputs={t1: True})
