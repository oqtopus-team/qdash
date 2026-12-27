"""Run and input overrides keep their numeric type without bool or truncating coercion."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseTask,
    InputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    Unit,
    task_catalog_entry_from_task,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.plugin_sdk import BaseBackend


@pytest.fixture
def restore_registry() -> Iterator[None]:
    saved = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(saved)


class _CoercionTask(BaseTask):
    """An empty name keeps it out of the registry."""

    name = ""
    task_type = "qubit"
    input_spec: ClassVar = {
        "amplitude": InputParameterSpec.database_or_default(default=0.1, unit=Unit.au),
        "repetitions": InputParameterSpec.database_or_default(
            default=4, value_type="int", unit=Unit.none
        ),
    }
    run_spec: ClassVar = {
        "shots": RunParameterSpec(value_type="int", default=1024),
        "detuning": RunParameterSpec(default=0.0, unit=Unit.MHz),
        "delays": RunParameterSpec(value_type="range", default=(0, 100, 10), unit=Unit.ns),
    }

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


@pytest.mark.parametrize("key", ["run", "run_parameters"])
@pytest.mark.parametrize(
    ("name", "value"),
    [("shots", True), ("shots", False), ("shots", 10.7), ("shots", "2.9"), ("detuning", True)],
)
def test_a_bool_or_non_integral_run_value_is_refused(key: str, name: str, value: Any) -> None:
    with pytest.raises(ValueError, match=r"bool|integer|number|digits"):
        _CoercionTask({key: {name: {"value": value}}})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (153600.0, 153600),
        ("153600.0", 153600),
        (" 2048 ", 2048),
        (512, 512),
        ("150 * 1024", 153600),
    ],
)
def test_an_integral_run_value_is_accepted_as_an_int(value: Any, expected: int) -> None:
    task = _CoercionTask({"run": {"shots": value}})

    converted = task.run_parameters["shots"].value
    assert converted == expected
    assert type(converted) is int
    assert task.run_overrides["shots"] == expected


@pytest.mark.parametrize(("value", "expected"), [(2, 2.0), ("1.25", 1.25), (0.5, 0.5)])
def test_a_float_run_value_is_converted(value: Any, expected: float) -> None:
    task = _CoercionTask({"run": {"detuning": value}})

    assert task.run_parameters["detuning"].value == expected
    assert type(task.run_parameters["detuning"].value) is float


def test_a_numpy_bool_run_value_is_refused() -> None:
    np = pytest.importorskip("numpy")

    with pytest.raises(ValueError, match="bool"):
        _CoercionTask({"run": {"shots": np.bool_(True)}})


@pytest.mark.parametrize(
    ("name", "value"),
    [("amplitude", True), ("repetitions", True), ("repetitions", 10.7), ("repetitions", "2.9")],
)
def test_a_bool_or_non_integral_input_override_is_refused(name: str, value: Any) -> None:
    with pytest.raises(ValueError, match=f"{name!r} must be a valid"):
        _CoercionTask({"input": {name: value}})


@pytest.mark.parametrize(("value", "expected"), [(8.0, 8), ("8", 8), ("8.0", 8)])
def test_an_integral_input_override_is_accepted_as_an_int(value: Any, expected: int) -> None:
    declaration = _CoercionTask.input_spec["repetitions"]

    coerced = declaration.coerce_override("repetitions", value)

    assert coerced == expected
    assert type(coerced) is int


@pytest.mark.usefixtures("restore_registry")
def test_the_catalog_publishes_a_default_float_value_type() -> None:
    probe = type("Probe", (_CoercionTask,), {"name": "Probe", "backend": "coercion_lab"})
    entry = task_catalog_entry_from_task(probe)

    run_parameters = entry.to_catalog_dict()["run_parameters"]
    assert run_parameters["detuning"]["value_type"] == "float"
    assert run_parameters["shots"]["value_type"] == "int"
    assert run_parameters["delays"]["value_type"] == "range"


@pytest.mark.parametrize(
    "value", ["2.0000000000000001", "NaN", "inf", "-Infinity", "sNaN", "1e1000000", "five"]
)
def test_an_integer_string_that_is_not_exactly_a_finite_integer_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match=r"bool|integer|number|digits"):
        _CoercionTask({"run": {"shots": value}})
    with pytest.raises(ValueError, match="must be a valid int"):
        _CoercionTask.input_spec["repetitions"].coerce_override("repetitions", value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("9007199254740993.0", 9007199254740993), ("9007199254740993", 9007199254740993)],
)
def test_a_large_integer_string_is_converted_exactly(value: str, expected: int) -> None:
    task = _CoercionTask({"run": {"shots": value}})

    assert task.run_parameters["shots"].value == expected
    assert _CoercionTask.input_spec["repetitions"].coerce_override("repetitions", value) == expected
