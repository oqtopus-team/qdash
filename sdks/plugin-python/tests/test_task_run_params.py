"""``TaskRunParams``: run parameters typed by annotations and bound with ``bind()``.

The module does not use ``from __future__ import annotations``, so most annotations are
evaluated eagerly; ``test_string_annotations_read_like_evaluated_ones`` covers the string
annotations that future import produces.
"""

import math
from typing import Any, Optional, assert_type

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskRunParams,
    Unit,
    run_param,
    sweep_param,
)


class _Task(BaseTask):
    """Implements the abstract hooks; subclasses declare run parameters."""

    backend = "task_run_params_lab"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.reject("unused")


class RunTask(_Task):
    class RunParams(TaskRunParams):
        shots: int = run_param(1024, unit=Unit.au, description="Shots")
        interval: int = run_param(153600.0, unit=Unit.ns, description="Shot interval")
        detuning: float = run_param(1e6, unit=Unit.Hz, key="detuning_hz")
        simultaneous: bool = run_param(True)
        mode: str = run_param("fast")
        span: float | None = run_param(None, unit=Unit.GHz)
        repetitions: Optional[int] = run_param(3)  # noqa: UP045 - Optional is supported too
        offsets: list[float] = run_param((10.0, 20.0), unit=Unit.dB)
        indices: list[int] | None = run_param(None)
        delays: tuple[float, ...] = sweep_param("np.linspace", (0, 100, 3), unit=Unit.ns)
        steps: tuple[int, ...] = sweep_param("range", (0, 10, 5))
        powers: tuple[float, ...] | None = sweep_param("np.logspace", None)

    run_params = RunParams.bind()


def test_fields_publish_the_specs_a_run_spec_dict_would() -> None:
    assert RunTask.run_spec == {
        "shots": RunParameterSpec(
            unit=Unit.au, value_type="int", default=1024, description="Shots"
        ),
        # The integral float default is kept as written, so the recorded default is unchanged.
        "interval": RunParameterSpec(
            unit=Unit.ns, value_type="int", default=153600.0, description="Shot interval"
        ),
        "detuning_hz": RunParameterSpec(unit=Unit.Hz, value_type="float", default=1e6),
        "simultaneous": RunParameterSpec(value_type="bool", default=True),
        "mode": RunParameterSpec(value_type="str", default="fast"),
        "span": RunParameterSpec(unit=Unit.GHz, value_type="float", default=None),
        "repetitions": RunParameterSpec(value_type="int", default=3),
        "offsets": RunParameterSpec(unit=Unit.dB, value_type="list", default=(10.0, 20.0)),
        "indices": RunParameterSpec(value_type="list", default=None),
        "delays": RunParameterSpec(unit=Unit.ns, value_type="np.linspace", default=(0, 100, 3)),
        "steps": RunParameterSpec(value_type="range", default=(0, 10, 5)),
        "powers": RunParameterSpec(value_type="np.logspace", default=None),
    }
    assert list(RunTask().run_parameters) == list(RunTask.run_spec)


def test_fields_read_as_their_annotated_types() -> None:
    params = RunTask().run_params

    assert_type(params, RunTask.RunParams)
    assert_type(params.shots, int)
    assert_type(params.detuning, float)
    assert_type(params.span, float | None)
    assert_type(params.offsets, list[float])
    assert_type(params.delays, tuple[float, ...])
    assert_type(params.steps, tuple[int, ...])
    assert (params.shots, params.interval, params.detuning, params.simultaneous) == (
        1024,
        153600,
        1e6,
        True,
    )
    assert type(params.interval) is int
    assert (params.mode, params.span, params.repetitions) == ("fast", None, 3)
    assert params.offsets == [10.0, 20.0]
    assert params.indices is None
    assert params.delays == (0.0, 50.0, 100.0)
    assert params.steps == (0, 5)
    assert params.powers is None


def test_fields_read_run_parameters_live() -> None:
    task = RunTask(
        {
            "run": {
                "shots": 4096,
                "delays": {"value": [1, 2, 3], "value_type": "list"},
                "powers": (0, 2, 3),
                "indices": [1, 2.0],
            }
        }
    )

    assert task.run_params.shots == 4096
    assert task.run_params.delays == (1.0, 2.0, 3.0)
    assert task.run_params.powers == pytest.approx((1.0, 10.0, 100.0))
    assert task.run_params.indices == [1, 2]
    task.run_parameters["detuning_hz"].value = 2e6
    task.run_parameters["span"].value = 0.4
    assert (task.run_params.detuning, task.run_params.span) == (2e6, 0.4)


def test_a_field_a_snapshot_lacks_reads_its_default() -> None:
    task = RunTask()
    del task.run_parameters["offsets"]
    del task.run_parameters["delays"]

    assert task.run_params.offsets == [10.0, 20.0]
    assert task.run_params.delays == (0.0, 50.0, 100.0)


def test_only_the_field_read_is_validated() -> None:
    task = RunTask()
    task.run_parameters["delays"].value = (0, 1, math.nan)
    task.run_parameters["shots"].value = "many"

    assert task.run_params.steps == (0, 5)
    with pytest.raises(ValueError, match="must be finite"):
        _ = task.run_params.delays
    with pytest.raises(TypeError, match="'shots' must be a number"):
        _ = task.run_params.shots


@pytest.mark.parametrize(
    ("attribute", "key", "value", "error", "match"),
    [
        ("shots", "shots", True, ValueError, "not a bool"),
        ("shots", "shots", 1.5, ValueError, "must be an integer"),
        ("shots", "shots", math.inf, ValueError, "must be finite"),
        ("shots", "shots", None, TypeError, "must not be None"),
        ("detuning", "detuning_hz", math.nan, ValueError, "must be finite"),
        ("detuning", "detuning_hz", False, ValueError, "not a bool"),
        ("simultaneous", "simultaneous", 1, TypeError, "must be a bool"),
        ("simultaneous", "simultaneous", "true", TypeError, "must be a bool"),
        ("mode", "mode", 3, TypeError, "must be a string"),
        ("offsets", "offsets", None, TypeError, "must not be None"),
        ("offsets", "offsets", 1.0, TypeError, "list of numbers"),
        ("offsets", "offsets", [1.0, math.nan], ValueError, "item must be finite"),
        ("indices", "indices", [1.5], ValueError, "item must be an integer"),
        ("steps", "steps", (0, 1, 0.5), ValueError, "must be an integer"),
        ("delays", "delays", None, TypeError, "must not be None"),
        ("delays", "delays", "0:1:3", TypeError, "must be a sweep"),
    ],
)
def test_fields_reject_values_outside_their_type(
    attribute: str, key: str, value: Any, error: type[Exception], match: str
) -> None:
    task = RunTask()
    task.run_parameters[key].value = value

    with pytest.raises(error, match=match):
        getattr(task.run_params, attribute)


def test_fields_and_the_binder_are_read_only() -> None:
    task = RunTask()

    with pytest.raises(AttributeError, match=r"read-only; set run_parameters\['shots'\]"):
        task.run_params.shots = 1
    with pytest.raises(AttributeError, match="run_params is read-only"):
        task.run_params = RunTask.RunParams(task)  # ty: ignore[invalid-assignment]


def test_the_binder_on_the_class_names_its_params_class() -> None:
    binder = RunTask.run_params

    assert binder.params is RunTask.RunParams
    assert binder.specs() == RunTask.run_spec
    assert repr(binder) == "RunTask.RunParams.bind()"


def test_string_annotations_read_like_evaluated_ones() -> None:
    class Quoted(_Task):
        class RunParams(TaskRunParams):
            shots: "int" = run_param(8)
            span: "float | None" = run_param(None)
            sweep: "tuple[int, ...]" = sweep_param("np.arange", (0, 4, 2))

        run_params = RunParams.bind()

    assert [spec.value_type for spec in Quoted.run_spec.values()] == ["int", "float", "np.arange"]
    params = Quoted().run_params
    assert (params.shots, params.span, params.sweep) == (8, None, (0, 2))


@pytest.mark.parametrize(
    ("annotation", "factory", "match"),
    [
        (dict[str, int], run_param(1), "run_param supports"),
        (int | str, run_param(1), "run_param supports"),
        (list[str], run_param(()), "run_param supports"),
        (tuple[float, ...], run_param((0, 1, 2)), "run_param supports"),
        (float, sweep_param("np.linspace", (0, 1, 2)), "sweep_param needs"),
        (tuple[str, ...], sweep_param("np.linspace", (0, 1, 2)), "sweep_param needs"),
        (list[float], sweep_param("np.linspace", (0, 1, 2)), "sweep_param needs"),
    ],
)
def test_an_unsupported_annotation_fails_the_class_definition(
    annotation: object, factory: Any, match: str
) -> None:
    with pytest.raises(TypeError, match=match):
        type("Bad", (TaskRunParams,), {"__annotations__": {"value": annotation}, "value": factory})


@pytest.mark.parametrize(
    ("annotation", "default", "error", "match"),
    [
        (int, 1.5, ValueError, "must be an integer"),
        (int, True, ValueError, "not a bool"),
        (int, None, TypeError, "must not be None"),
        (float, math.nan, ValueError, "must be finite"),
        (float, math.inf, ValueError, "must be finite"),
        (float, "1.0", TypeError, "must be a number"),
        (bool, 1, TypeError, "must be a bool"),
        (str, 1, TypeError, "must be a string"),
        (list[int], (1, 2.5), ValueError, "must be an integer"),
        (list[float], None, TypeError, "must not be None"),
    ],
)
def test_a_default_outside_the_annotation_fails_the_class_definition(
    annotation: object, default: object, error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        type(
            "Bad",
            (TaskRunParams,),
            {"__annotations__": {"value": annotation}, "value": run_param(default)},
        )


@pytest.mark.parametrize(
    ("annotation", "value_type", "default", "error", "match"),
    [
        (tuple[float, ...], "range", (0, 3, 1), ValueError, "not 'range'"),
        (tuple[int, ...], "np.logspace", (0, 3, 4), ValueError, "not 'np.logspace'"),
        (tuple[int, ...], "np.linspace", (0, 1, 3), ValueError, "must be an integer"),
        (tuple[float, ...], "np.linspace", None, TypeError, "must not be None"),
        (tuple[float, ...], "np.linspace", (0, 1), ValueError, "needs three values"),
        (tuple[float, ...], "np.arange", (0, 1, 0), ValueError, "step must not be zero"),
        (tuple[float, ...], "np.linspace", (0, math.nan, 3), ValueError, "must be finite"),
    ],
)
def test_a_sweep_that_does_not_fit_fails_the_class_definition(
    annotation: object, value_type: Any, default: Any, error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        type(
            "Bad",
            (TaskRunParams,),
            {"__annotations__": {"value": annotation}, "value": sweep_param(value_type, default)},
        )


def test_sweep_param_refuses_an_unknown_constructor_and_an_empty_key() -> None:
    with pytest.raises(ValueError, match="must name a sweep constructor"):
        sweep_param("np.geomspace", (1, 2, 3))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="must not be empty"):
        run_param(1, key="")


def test_a_list_sweep_default_is_stored_as_a_tuple() -> None:
    bounds: Any = [0, 1, 3]

    class Listed(TaskRunParams):
        delays: tuple[float, ...] = sweep_param("np.linspace", bounds)
        offsets: list[float] = run_param([1.0])

    specs = Listed.bind().specs()
    assert (specs["delays"].default, specs["offsets"].default) == ((0, 1, 3), (1.0,))


def test_a_field_needs_an_annotation_and_a_public_name() -> None:
    with pytest.raises(TypeError, match="needs a type annotation"):

        class Unannotated(TaskRunParams):
            shots = run_param(1)

    with pytest.raises(TypeError, match="annotated but not declared"):

        class Plain(TaskRunParams):
            shots: int = 1

    with pytest.raises(TypeError, match="must be public"):

        class Private(TaskRunParams):
            _shots: int = run_param(1)

    with pytest.raises(TypeError, match="must be public"):

        class Reserved(TaskRunParams):
            bind: int = run_param(1)  # ty: ignore[incompatible-attribute-override]


def test_a_field_outside_task_run_params_is_refused() -> None:
    with pytest.raises(TypeError, match="declares a field of a TaskRunParams class"):

        class Loose(_Task):
            shots: int = run_param(1)


def test_an_unbound_task_run_params_class_is_refused() -> None:
    with pytest.raises(TypeError, match=r"Unbound.RunParams is not bound"):

        class Unbound(_Task):
            class RunParams(TaskRunParams):
                shots: int = run_param(1)


def test_a_binder_is_bound_once() -> None:
    binder = RunTask.RunParams.bind()

    # Python 3.11 wraps an error raised by __set_name__ in a RuntimeError.
    with pytest.raises((TypeError, RuntimeError)) as raised:

        class Twice(_Task):
            run_params = binder
            other_params = binder

    error = raised.value if isinstance(raised.value, TypeError) else raised.value.__cause__
    assert "reuses the binder of attribute 'run_params'" in str(error)


class SharedParams(TaskRunParams):
    shots: int = run_param(1024)
    readout_duration: float | None = run_param(512.0, unit=Unit.ns)


class LeftParams(SharedParams):
    shots: int = run_param(2048)
    left: int = run_param(1)


class RightParams(SharedParams):
    readout_duration: float | None = run_param(None, unit=Unit.ns)
    right: int = run_param(2)


class DiamondParams(LeftParams, RightParams):
    own: str = run_param("x")


def test_fields_follow_the_method_resolution_order() -> None:
    specs = DiamondParams.bind().specs()

    # MRO: Diamond, Left, Right, Shared: a field keeps the position its first declaration
    # gives it and takes the value of the most specific one.
    assert list(specs) == ["shots", "readout_duration", "right", "left", "own"]
    assert specs["shots"].default == 2048
    assert specs["readout_duration"].default is None


def test_a_subclass_cannot_replace_a_field_with_a_plain_attribute() -> None:
    with pytest.raises(TypeError, match="replaces run parameter 'shots'"):

        class Shadowing(SharedParams):
            shots = 3


def test_two_fields_cannot_share_a_key() -> None:
    with pytest.raises(TypeError, match="'shots', which attribute 'shots' already declares"):

        class Clashing(SharedParams):
            count: int = run_param(1, key="shots")


def test_a_subclass_task_binds_a_subclass_of_the_inherited_params() -> None:
    class Parent(_Task):
        class RunParams(SharedParams):
            pass

        run_params = RunParams.bind()

    class Child(Parent):
        class RunParams(Parent.RunParams):
            extra: bool = run_param(False)

        run_params = RunParams.bind()

    assert list(Parent.run_spec) == ["shots", "readout_duration"]
    assert list(Child.run_spec) == ["shots", "readout_duration", "extra"]
    assert Child().run_params.extra is False


def test_params_combine_with_other_binders_and_a_run_spec_dict() -> None:
    class Mixed(_Task):
        class HeadParams(TaskRunParams):
            first: int = run_param(1)

        head_params = HeadParams.bind()
        run_spec = {"legacy": RunParameterSpec(value_type="int", default=2)}  # noqa: RUF012

        class RunParams(TaskRunParams):
            shots: int = run_param(3)

        run_params = RunParams.bind()

    class Inherits(Mixed):
        pass

    assert list(Mixed.run_spec) == ["first", "legacy", "shots"]
    assert list(Inherits.run_spec) == ["legacy", "first", "shots"]
    assert Mixed().head_params.first == 1
    assert Mixed().run_params.shots == 3


def test_a_subclass_run_spec_dict_keeps_the_inherited_binder() -> None:
    class Bound(_Task):
        class RunParams(TaskRunParams):
            shots: int = run_param(3)

        run_params = RunParams.bind()

    class OwnDict(Bound):
        run_spec = {"own": RunParameterSpec(value_type="int", default=5)}  # noqa: RUF012

    # A run_spec the subclass declares replaces the inherited dict, as in plain Python; the
    # inherited binder stays declared because its fields are still readable.
    assert list(OwnDict.run_spec) == ["shots", "own"]
    assert OwnDict().run_params.shots == 3

    with pytest.raises(TypeError, match="in both run_spec and a TaskRunParams binder"):

        class InheritedBoth(Bound):
            run_spec = {"shots": RunParameterSpec(value_type="int", default=1)}  # noqa: RUF012


def test_a_rebound_subclass_drops_the_keys_it_no_longer_declares() -> None:
    class Parent(_Task):
        class RunParams(TaskRunParams):
            detuning: float = run_param(1e6, key="detuning_hz")

        run_params = RunParams.bind()

    class Renamed(Parent):
        class RunParams(Parent.RunParams):
            detuning: float = run_param(2e6, key="detuning_frequency")

        run_params = RunParams.bind()

    assert list(Renamed.run_spec) == ["detuning_frequency"]
    assert Renamed().run_params.detuning == 2e6
    assert list(Parent.run_spec) == ["detuning_hz"]


def test_params_and_run_spec_cannot_declare_the_same_name() -> None:
    with pytest.raises(TypeError, match="'shots' in both run_spec and a TaskRunParams binder"):

        class Both(_Task):
            run_spec = {"shots": RunParameterSpec(value_type="int", default=1)}  # noqa: RUF012

            class RunParams(TaskRunParams):
                shots: int = run_param(3)

            run_params = RunParams.bind()

    with pytest.raises(TypeError, match="which another TaskRunParams binder already declares"):

        class Twice(_Task):
            class HeadParams(TaskRunParams):
                shots: int = run_param(1)

            head_params = HeadParams.bind()

            class RunParams(TaskRunParams):
                shots: int = run_param(3)

            run_params = RunParams.bind()


def test_a_binder_cannot_replace_or_be_replaced_by_a_plain_attribute() -> None:
    class Bound(_Task):
        class RunParams(TaskRunParams):
            shots: int = run_param(3)

        run_params = RunParams.bind()

    with pytest.raises(
        TypeError, match=r"replaces run parameters of .*inherited as a TaskRunParams"
    ):

        class Plain(Bound):
            run_params = None

    with pytest.raises(TypeError, match="replaces an attribute of a base class"):

        class Rebound(_Task):
            name = SharedParams.bind()  # ty: ignore[invalid-assignment]


def test_numpy_values_are_read_strictly() -> None:
    np = pytest.importorskip("numpy")
    task = RunTask()
    task.run_parameters["simultaneous"].value = np.bool_(False)
    task.run_parameters["detuning_hz"].value = np.float64(2.5)
    task.run_parameters["offsets"].value = [np.float64(1.0), np.int64(2)]

    assert task.run_params.simultaneous is False
    assert task.run_params.detuning == 2.5
    assert task.run_params.offsets == [1.0, 2.0]
    task.run_parameters["shots"].value = np.bool_(True)
    with pytest.raises(ValueError, match="not a bool"):
        _ = task.run_params.shots
    task.run_parameters["simultaneous"].value = np.array([True])
    with pytest.raises(TypeError, match="must be a bool"):
        _ = task.run_params.simultaneous
    task.run_parameters["detuning_hz"].value = np.float64("nan")
    with pytest.raises(ValueError, match="must be finite"):
        _ = task.run_params.detuning
