"""Typed task parameter access: ``task.inputs``, ``RunParam`` attributes, and keyed accept."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, assert_type, cast

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    RunParam,
    RunParameterSpec,
    RunResult,
    TaskInputs,
    Unit,
    bool_param,
    float_list_param,
    float_param,
    inputs,
    int_param,
    optional_float_param,
    outputs,
    str_param,
    sweep_param,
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


class RunTask(_Task):
    shots = int_param(default=1024, unit=Unit.au, description="Shots")
    detuning_hz = float_param(default=1e6, unit=Unit.Hz, description="Detuning", name="detuning")
    simultaneous = bool_param(default=True, description="Drive and read together")
    mode = str_param(default="fast")
    span = optional_float_param(unit=Unit.GHz)
    delays = sweep_param(value_type="np.linspace", default=(0, 100, 3), unit=Unit.ns)
    steps = sweep_param(value_type="np.arange", default=(0, 10, 5), dtype=int)
    offsets = float_list_param(default=(10.0, 20.0), unit=Unit.dB)


def test_run_params_publish_the_specs_a_run_spec_dict_would() -> None:
    assert RunTask.run_spec == {
        "shots": RunParameterSpec(
            unit=Unit.au, value_type="int", default=1024, description="Shots"
        ),
        "detuning": RunParameterSpec(
            unit=Unit.Hz, value_type="float", default=1e6, description="Detuning"
        ),
        "simultaneous": RunParameterSpec(
            value_type="bool", default=True, description="Drive and read together"
        ),
        "mode": RunParameterSpec(value_type="str", default="fast"),
        "span": RunParameterSpec(unit=Unit.GHz, value_type="float", default=None),
        "delays": RunParameterSpec(unit=Unit.ns, value_type="np.linspace", default=(0, 100, 3)),
        "steps": RunParameterSpec(value_type="np.arange", default=(0, 10, 5)),
        "offsets": RunParameterSpec(unit=Unit.dB, value_type="list", default=(10.0, 20.0)),
    }
    assert list(RunTask().run_parameters) == list(RunTask.run_spec)


def test_run_params_read_as_typed_values() -> None:
    task = RunTask()

    assert_type(task.shots, int)
    assert_type(task.detuning_hz, float)
    assert_type(task.simultaneous, bool)
    assert_type(task.mode, str)
    assert_type(task.span, float | None)
    assert_type(task.delays, tuple[float, ...])
    assert_type(task.steps, tuple[int, ...])
    assert_type(task.offsets, tuple[float, ...])
    assert (task.shots, task.detuning_hz, task.simultaneous, task.mode, task.span) == (
        1024,
        1e6,
        True,
        "fast",
        None,
    )
    assert task.delays == (0.0, 50.0, 100.0)
    assert task.steps == (0, 5)
    assert task.offsets == (10.0, 20.0)


def test_run_param_on_the_class_is_the_descriptor() -> None:
    descriptor = RunTask.detuning_hz

    assert_type(descriptor, RunParam[float])
    assert isinstance(descriptor, RunParam)
    assert (descriptor.key, descriptor.attribute) == ("detuning", "detuning_hz")
    assert descriptor.spec is RunTask.run_spec["detuning"]


def test_run_params_read_run_parameters_live() -> None:
    task = RunTask({"run": {"shots": 4096, "delays": {"value": [1, 2, 3], "value_type": "list"}}})

    assert task.shots == 4096
    assert task.delays == (1.0, 2.0, 3.0)
    task.run_parameters["detuning"].value = 2e6
    task.run_parameters["span"].value = 0.4
    assert (task.detuning_hz, task.span) == (2e6, 0.4)


def test_run_params_read_the_default_a_snapshot_lacks() -> None:
    task = RunTask()
    del task.run_parameters["offsets"]
    del task.run_parameters["shots"]

    assert task.offsets == (10.0, 20.0)
    assert task.shots == 1024


def test_run_params_see_values_resolve_run_parameters_records() -> None:
    class Resolving(RunTask):
        @override
        def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
            self.run_parameters["span"].value = 0.95

    task = Resolving()
    assert task.span is None
    task.resolve_run_parameters(cast("BaseBackend", object()), "0")
    assert task.span == 0.95


def test_run_params_are_read_only() -> None:
    task = RunTask()

    with pytest.raises(AttributeError, match=r"read-only; set run_parameters\['shots'\]"):
        task.shots = 1  # ty: ignore[invalid-assignment]
    assert "shots" not in vars(task)


@pytest.mark.parametrize(
    ("key", "value", "error", "match"),
    [
        ("shots", True, ValueError, "not a bool"),
        ("shots", 2.5, ValueError, "must be an integer"),
        ("shots", float("nan"), ValueError, "must be finite"),
        ("detuning", True, ValueError, "not a bool"),
        ("detuning", float("inf"), ValueError, "must be finite"),
        ("detuning", "1e6", TypeError, "must be a number"),
        ("detuning", None, TypeError, "must be a number"),
        ("simultaneous", 1, TypeError, "must be a bool"),
        ("simultaneous", "true", TypeError, "must be a bool"),
        ("simultaneous", None, TypeError, "must be a bool"),
        ("mode", 1, TypeError, "must be a string"),
        ("span", float("nan"), ValueError, "must be finite"),
        ("offsets", [1.0, True], ValueError, "item must be a number, not a bool"),
        ("offsets", [float("inf")], ValueError, "must be finite"),
        ("offsets", "10, 20", TypeError, "must be a list of numbers"),
    ],
)
def test_run_params_reject_values_outside_their_type(
    key: str, value: object, error: type[Exception], match: str
) -> None:
    task = RunTask()
    task.run_parameters[key].value = value  # ty: ignore[invalid-assignment]
    attribute = next(
        name
        for name in ("shots", "detuning_hz", "simultaneous", "mode", "span", "offsets")
        if getattr(RunTask, name).key == key
    )

    with pytest.raises(error, match=match):
        getattr(task, attribute)


def test_run_params_read_numpy_bools_as_bools_only() -> None:
    np = pytest.importorskip("numpy")
    task = RunTask()
    task.run_parameters["simultaneous"].value = np.bool_(False)
    task.run_parameters["shots"].value = np.bool_(False)

    assert task.simultaneous is False
    with pytest.raises(ValueError, match="not a bool"):
        _ = task.shots


def test_run_params_accept_integral_floats_and_empty_or_blank_lists() -> None:
    task = RunTask()
    task.run_parameters["shots"].value = 2048.0
    task.run_parameters["offsets"].value = []

    assert task.shots == 2048
    assert task.offsets == ()
    task.run_parameters["offsets"].value = None
    assert task.offsets == ()


def test_float_list_param_may_default_to_none() -> None:
    class Blank(_Task):
        offsets = float_list_param(default=None)

    assert Blank.run_spec["offsets"].default is None
    assert Blank().offsets == ()


def test_sweep_run_params_take_another_constructor_and_check_their_points() -> None:
    task = RunTask()
    task.run_parameters["steps"].value = (0, 1, 0.5)

    with pytest.raises(ValueError, match="must be an integer"):
        _ = task.steps
    assert RunTask.run_spec["delays"].value_type == "np.linspace"

    class Arange(_Task):
        delays = sweep_param(value_type="np.arange", default=(0, 3, 1))

    assert Arange().delays == (0.0, 1.0, 2.0)


def test_sweep_param_reads_floats_unless_dtype_is_int() -> None:
    class Sweeps(_Task):
        implicit = sweep_param(value_type="np.logspace", default=(0, 2, 3))
        explicit = sweep_param(value_type="np.linspace", default=(0.0, 1.0, 3), dtype=float)
        integral = sweep_param(value_type="np.linspace", default=(0, 4, 3), dtype=int)

    task = Sweeps()

    assert_type(Sweeps.implicit, RunParam[tuple[float, ...]])
    assert_type(task.implicit, tuple[float, ...])
    assert_type(task.explicit, tuple[float, ...])
    assert_type(task.integral, tuple[int, ...])
    assert task.implicit == (1.0, 10.0, 100.0)
    assert task.explicit == (0.0, 0.5, 1.0)
    assert task.integral == (0, 2, 4)
    assert all(type(point) is int for point in task.integral)
    assert [spec.value_type for spec in Sweeps.run_spec.values()] == [
        "np.logspace",
        "np.linspace",
        "np.linspace",
    ]


def test_sweep_param_takes_only_float_or_int_points() -> None:
    # bool subclasses int, so only an identity check keeps it out.
    with pytest.raises(TypeError, match="dtype must be float or int, not <class 'bool'>"):
        sweep_param(value_type="np.arange", default=(0, 3, 1), dtype=bool)
    # Any keeps a checker from rejecting the call before the run-time check can.
    others: tuple[Any, ...] = (str, complex)
    for dtype in others:
        with pytest.raises(TypeError, match="dtype must be float or int"):
            sweep_param(value_type="np.arange", default=(0, 3, 1), dtype=dtype)


def test_sweep_param_refuses_value_types_its_dtype_cannot_read() -> None:
    with pytest.raises(
        ValueError, match=r"dtype=int takes value_type 'np\.linspace' or 'np\.arange'"
    ):
        sweep_param(value_type="np.logspace", default=(0, 2, 3), dtype=int)
    with pytest.raises(ValueError, match="not 'range'"):
        sweep_param(value_type="range", default=(0, 3, 1))  # ty: ignore[invalid-argument-type]


def test_sweep_param_requires_a_value_type() -> None:
    with pytest.raises(TypeError, match="value_type"):
        sweep_param(default=(0, 3, 1))  # ty: ignore[no-matching-overload]


def test_one_sweep_factory_replaces_the_float_and_int_ones() -> None:
    import qdash.plugin_sdk as sdk

    assert "sweep_param" in sdk.__all__
    assert not {"float_sweep_param", "int_sweep_param"} & set(dir(sdk))


def test_subclasses_inherit_extend_and_replace_run_params() -> None:
    class Child(RunTask):
        shots = int_param(default=8, description="Fewer shots")
        extra = float_param(default=0.5)

    assert list(Child.run_spec) == [*RunTask.run_spec, "extra"]
    assert Child.run_spec["shots"].default == 8
    assert RunTask.run_spec["shots"].default == 1024
    assert "extra" not in RunTask.run_spec
    assert (Child().shots, Child().detuning_hz, Child().extra) == (8, 1e6, 0.5)


def test_run_params_follow_the_method_resolution_order() -> None:
    class Root(_Task):
        shots = int_param(default=1)

    class Left(Root):
        pass

    class Right(Root):
        shots = int_param(default=2)

    class Child(Left, Right):
        pass

    assert Child.run_spec["shots"].default == 2
    assert Child().shots == 2


def test_a_replaced_run_param_drops_its_old_name() -> None:
    class Renamed(RunTask):
        detuning_hz = float_param(default=2e6, name="detuning_frequency")

    assert "detuning" not in Renamed.run_spec
    assert Renamed().detuning_hz == 2e6


def test_run_params_combine_with_a_run_spec_dict_in_declaration_order() -> None:
    class Mixed(_Task):
        first = int_param(default=1)
        run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
            "legacy": RunParameterSpec(value_type="int", default=2)
        }
        last = int_param(default=3)

    class MixedChild(Mixed):
        child = int_param(default=4)

    class OwnDict(Mixed):
        run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
            "own": RunParameterSpec(value_type="int", default=5)
        }

    assert list(Mixed.run_spec) == ["first", "legacy", "last"]
    assert list(MixedChild.run_spec) == ["legacy", "first", "last", "child"]
    # A run_spec the subclass declares replaces the inherited dict, as in plain Python;
    # the inherited RunParams stay declared because their attributes are still readable.
    assert list(OwnDict.run_spec) == ["first", "last", "own"]
    assert Mixed().run_int("legacy") == 2


def test_a_task_without_run_params_keeps_its_run_spec() -> None:
    declared = {"shots": RunParameterSpec(value_type="int", default=1)}

    class Legacy(_Task):
        run_spec: ClassVar[Mapping[str, RunParameterSpec]] = declared

    class LegacyChild(Legacy):
        pass

    assert Legacy.run_spec is declared
    assert LegacyChild.run_spec is declared


def test_run_param_names_must_be_unique() -> None:
    with pytest.raises(TypeError, match="'shots', which another RunParam attribute"):

        class Twice(_Task):
            shots = int_param(default=1)
            more_shots = int_param(default=2, name="shots")

    with pytest.raises(TypeError, match="'shots' in both run_spec and a RunParam"):

        class Both(_Task):
            run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
                "shots": RunParameterSpec(value_type="int", default=1)
            }
            shots = int_param(default=2)

    with pytest.raises(TypeError, match="in both run_spec and a RunParam"):

        class InheritedBoth(RunTask):
            run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
                "shots": RunParameterSpec(value_type="int", default=1)
            }

    with pytest.raises(TypeError, match="which another RunParam attribute"):

        class InheritedTwice(RunTask):
            shot_count = int_param(default=1, name="shots")


def test_run_params_must_not_replace_other_attributes() -> None:
    with pytest.raises(TypeError, match=r"name: run parameter 'name' replaces an attribute"):

        class Named(_Task):
            name = int_param(default=1)  # ty: ignore[invalid-assignment]

    with pytest.raises(TypeError, match=r"accept: run parameter 'accept'"):

        class Shadowing(_Task):
            accept = bool_param(default=True)  # ty: ignore[incompatible-attribute-override]

    with pytest.raises(TypeError, match=r"Plain.shots replaces run parameter 'shots'"):

        class Plain(RunTask):
            shots = 3


def test_a_run_param_is_bound_to_one_attribute() -> None:
    shared = int_param(default=1)

    # Python 3.11 wraps an error raised by __set_name__ in a RuntimeError.
    with pytest.raises((TypeError, RuntimeError)) as raised:

        class Reused(_Task):
            first = shared
            second = shared

    error = raised.value if isinstance(raised.value, TypeError) else raised.value.__cause__
    assert "reuses the descriptor of attribute 'first'" in str(error)
    with pytest.raises(ValueError, match="must not be empty"):
        int_param(default=1, name="")


def test_an_unbound_run_param_has_no_key() -> None:
    with pytest.raises(TypeError, match="assigned to a task class attribute"):
        _ = int_param(default=1).key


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
