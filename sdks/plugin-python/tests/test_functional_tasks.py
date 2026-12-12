"""Tasks built from functions behave like hand-written ``BaseTask`` subclasses."""

from __future__ import annotations

import sys
import types
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseTask,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    calibration_task,
    make_task,
)
from qdash.plugin_sdk.functional import module_task_classes

if TYPE_CHECKING:
    from collections.abc import Iterator

BACKEND = "functional_lab"
# Function-built tasks never touch the backend, so any object stands in for one.
BACKEND_HANDLE: Any = object()


@pytest.fixture(autouse=True)
def restore_registry() -> Iterator[None]:
    saved = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(saved)


@pytest.fixture
def plugin_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A loaded module that function-built tasks can belong to."""
    module = types.ModuleType("functional_lab_tasks")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def execute(task_class: type[BaseTask], qid: str = "0") -> PostProcessResult:
    """Run the phases in the executor's order and return the postprocess result."""
    task = task_class()
    task.preprocess(BACKEND_HANDLE, qid)
    run_result = task.run(BACKEND_HANDLE, qid)
    return task.postprocess(BACKEND_HANDLE, "exec-1", run_result, qid)


def output_values(result: PostProcessResult) -> dict[str, Any]:
    return {name: model.value for name, model in result.output_parameters.items()}


def test_minimal_function_becomes_a_registered_task_class() -> None:
    calls: list[tuple[object, str]] = []

    @calibration_task(name="Ping", backend=BACKEND)
    def ping(backend: object, qid: str) -> None:
        """Check that the qubit answers."""
        calls.append((backend, qid))

    assert isinstance(ping, type)
    assert issubclass(ping, BaseTask)
    assert BaseTask.registry[BACKEND]["Ping"] is ping
    assert (ping.name, ping.backend, ping.task_type) == ("Ping", BACKEND, "qubit")
    assert ping.__module__ == __name__
    assert (ping.__name__, ping.__qualname__) == ("ping", "ping")
    assert ping.__doc__ == "Check that the qubit answers."
    assert not ping.supports_batch_run()

    result = execute(ping, "3")

    assert calls == [(BACKEND_HANDLE, "3")]
    assert result.output_parameters == {}


def test_function_receives_only_the_keywords_it_declares() -> None:
    received: dict[str, Any] = {}

    @calibration_task(
        name="Sweep",
        backend=BACKEND,
        input_spec={"frequency": InputParameterSpec.default_only(default=5.0, unit=Unit.GHz)},
        run_spec={"shots": RunParameterSpec(value_type="int", default=1024)},
    )
    def sweep(
        backend: object, qid: str, *, inputs: dict[str, Any], run_params: dict[str, Any]
    ) -> None:
        received.update(inputs=inputs, run_params=run_params)

    @calibration_task(name="WithTask", backend=BACKEND)
    def with_task(backend: object, qid: str, *, task: BaseTask) -> None:
        received["task"] = task

    @calibration_task(name="Everything", backend=BACKEND)
    def everything(backend: object, qid: str, **kwargs: object) -> None:
        received["kwargs"] = sorted(kwargs)

    execute(sweep)
    instance = with_task()
    instance.run(BACKEND_HANDLE, "0")
    execute(everything)

    assert received["inputs"] == {"frequency": 5.0}
    assert received["run_params"] == {"shots": 1024}
    assert received["task"] is instance
    assert received["kwargs"] == ["inputs", "run_params", "task"]


@pytest.mark.parametrize(
    ("function", "message"),
    [
        (lambda backend, qid, shots: None, "shots"),
        (lambda backend: None, r"\(backend, qid\)"),
        (lambda backend, qid, *, unknown: None, "unknown"),
    ],
)
def test_an_unsupported_signature_fails_when_the_task_is_built(function: Any, message: str) -> None:
    with pytest.raises(TypeError, match=message):
        make_task(function, name="Broken", backend=BACKEND)

    assert "Broken" not in BaseTask.registry.get(BACKEND, {})


def test_returned_mappings_fill_the_declared_outputs() -> None:
    @calibration_task(
        name="Fit",
        backend=BACKEND,
        output_spec={
            "qubit_frequency": OutputParameterSpec(unit=Unit.GHz, description="Fitted"),
            "fit_quality": OutputParameterSpec(value_type="int"),
        },
    )
    def fit(backend: object, qid: str) -> dict[str, object]:
        return {
            "qubit_frequency": {"value": 7.1, "error": 0.02},
            "fit_quality": 3,
            "extra": OutputParameterModel(value=1.5, unit="MHz"),
            "undeclared": 9,
        }

    result = execute(fit)

    frequency = result.output_parameters["qubit_frequency"]
    assert (frequency.value, frequency.error, frequency.unit, frequency.description) == (
        7.1,
        0.02,
        "GHz",
        "Fitted",
    )
    assert result.output_parameters["fit_quality"].value_type == "int"
    assert result.output_parameters["extra"].unit == "MHz"
    assert output_values(result) == {
        "qubit_frequency": 7.1,
        "fit_quality": 3,
        "extra": 1.5,
        "undeclared": 9,
    }


def test_a_postprocess_result_is_returned_with_fresh_output_models() -> None:
    shared = OutputParameterModel(value=2.0)

    @calibration_task(name="Direct", backend=BACKEND)
    def direct(backend: object, qid: str) -> PostProcessResult:
        return PostProcessResult(
            output_parameters={"t1": shared}, figures=["figure"], validation_error="bad fit"
        )

    task = direct()
    run_result = task.run(BACKEND_HANDLE, "0")
    first = task.postprocess(BACKEND_HANDLE, "e", run_result, "0")
    second = task.postprocess(BACKEND_HANDLE, "e", run_result, "1")

    assert (first.figures, first.validation_error) == (["figure"], "bad fit")
    assert output_values(first) == {"t1": 2.0}
    first.output_parameters["t1"].task_id = "task-0"
    assert second.output_parameters["t1"].task_id == ""


@pytest.mark.parametrize("returned", [42, RunResult(raw_result=None)])
def test_a_run_function_without_postprocess_must_return_outputs(returned: object) -> None:
    task_class = make_task(lambda backend, qid: returned, name="Odd", backend=BACKEND)

    with pytest.raises(TypeError, match="Odd"):
        task_class().run(BACKEND_HANDLE, "0")


def test_postprocess_hook_receives_the_run_result() -> None:
    def postprocess(
        backend: object, execution_id: str, run_result: RunResult, qid: str, *, task: BaseTask
    ) -> dict[str, float]:
        assert isinstance(task, BaseTask)
        assert run_result.r2 == {qid: 0.99}
        return {"amplitude": run_result.raw_result * 2, "seen": float(execution_id == "exec-1")}

    @calibration_task(name="TwoPhase", backend=BACKEND, postprocess=postprocess)
    def two_phase(backend: object, qid: str) -> RunResult:
        return RunResult(raw_result=0.25, r2={qid: 0.99})

    assert output_values(execute(two_phase)) == {"amplitude": 0.5, "seen": 1.0}


def test_postprocess_hook_wraps_a_plain_run_return() -> None:
    task_class = make_task(
        lambda backend, qid: 3,
        name="Wrapped",
        backend=BACKEND,
        postprocess=lambda backend, execution_id, run_result, qid: {"n": run_result.raw_result},
    )

    assert output_values(execute(task_class)) == {"n": 3}


def test_preprocess_hook_result_or_declared_parameters() -> None:
    explicit = PreProcessResult()
    hooked = make_task(
        lambda backend, qid: None,
        name="Hooked",
        backend=BACKEND,
        preprocess=lambda backend, qid: explicit,
    )
    defaulted = make_task(
        lambda backend, qid: None,
        name="Defaulted",
        backend=BACKEND,
        run_spec={"shots": RunParameterSpec(value_type="int", default=8)},
        preprocess=lambda backend, qid: None,
    )

    assert hooked().preprocess(BACKEND_HANDLE, "0") is explicit
    result = defaulted().preprocess(BACKEND_HANDLE, "0")
    assert result.run_parameters["shots"].value == 8


def test_a_base_class_supplies_preprocess_and_defaults() -> None:
    class LabTask(BaseTask):
        backend = BACKEND
        timeout = 30
        r2_threshold = 0.9

        @override
        def preprocess(self, backend: object, qid: str) -> PreProcessResult:
            self.input_parameters["frequency"].value = 6.5
            return PreProcessResult(input_parameters=self.input_parameters)

    seen: dict[str, Any] = {}

    @calibration_task(
        name="OnLab",
        backend=BACKEND,
        base=LabTask,
        input_spec={"frequency": InputParameterSpec.required_database()},
        r2_threshold=0.8,
    )
    def on_lab(backend: object, qid: str, *, inputs: dict[str, Any]) -> None:
        seen.update(inputs)

    execute(on_lab)

    assert issubclass(on_lab, LabTask)
    assert seen == {"frequency": 6.5}
    assert (on_lab.timeout, on_lab.r2_threshold) == (30, 0.8)


def test_documentation_or_docstring_describes_the_task() -> None:
    documentation = TaskDocumentation(description="Measures T1.", when_to_use="Daily.")

    @calibration_task(name="Documented", backend=BACKEND, documentation=documentation)
    def documented(backend: object, qid: str) -> None:
        """Function docstring."""

    assert documented.documentation is documentation
    assert documented.__doc__ == "Function docstring."


def test_make_task_builds_tasks_in_a_loop(plugin_module: types.ModuleType) -> None:
    def runner(value: float) -> Any:
        return lambda backend, qid: {"value": value}

    for index, protocol in enumerate(("rabi", "ramsey", "t1-echo")):
        make_task(
            runner(float(index)),
            name=f"Lab_{protocol}",
            backend=BACKEND,
            output_spec={"value": OutputParameterSpec()},
            module=plugin_module.__name__,
        )

    tasks = BaseTask.registry[BACKEND]
    assert [tasks[f"Lab_{p}"].__name__ for p in ("rabi", "ramsey", "t1-echo")] == [
        "Lab_rabi",
        "Lab_ramsey",
        "Lab_t1_echo",
    ]
    assert output_values(execute(tasks["Lab_ramsey"])) == {"value": 1.0}
    assert [task.name for task in module_task_classes(plugin_module)] == [
        "Lab_rabi",
        "Lab_ramsey",
        "Lab_t1-echo",
    ]
    assert all(task.__module__ == plugin_module.__name__ for task in tasks.values())


def test_a_rebuilt_task_replaces_the_earlier_one(plugin_module: types.ModuleType) -> None:
    first = make_task(
        lambda b, q: None, name="Again", backend=BACKEND, module=plugin_module.__name__
    )
    second = make_task(
        lambda b, q: None, name="Again", backend=BACKEND, module=plugin_module.__name__
    )

    assert BaseTask.registry[BACKEND]["Again"] is second
    assert module_task_classes(plugin_module) == (second,)
    assert first is not second


def test_a_task_for_an_unloaded_module_is_registered_but_not_recorded() -> None:
    task_class = make_task(lambda b, q: None, name="Detached", backend=BACKEND, module="not_loaded")

    assert BaseTask.registry[BACKEND]["Detached"] is task_class
    assert task_class.__module__ == "not_loaded"
    assert "not_loaded" not in sys.modules


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"name": ""}, ValueError),
        ({"backend": " "}, ValueError),
        ({"task_type": "pair"}, ValueError),
        ({"class_name": "not valid"}, ValueError),
        ({"input_spec": {"x": OutputParameterSpec()}}, TypeError),
        ({"output_spec": [("x", OutputParameterSpec())]}, TypeError),
        ({"base": object}, TypeError),
        ({"documentation": "text"}, TypeError),
    ],
)
def test_invalid_arguments_are_rejected(kwargs: dict[str, Any], error: type[Exception]) -> None:
    arguments: dict[str, Any] = {"name": "Invalid", "backend": BACKEND, **kwargs}

    with pytest.raises(error):
        make_task(lambda backend, qid: None, **arguments)


def test_a_batch_capable_base_does_not_give_function_tasks_batch_execution() -> None:
    class BatchLabTask(BaseTask):
        backend = BACKEND

        @override
        def batch_run(self, backend: object, qids: list[str]) -> RunResult:
            return RunResult(raw_result=qids)

    assert BatchLabTask.supports_batch_run()
    ran: list[str] = []
    task_class = make_task(
        lambda backend, qid: ran.append(qid), name="NoBatch", backend=BACKEND, base=BatchLabTask
    )

    assert not task_class.supports_batch_run()
    with pytest.raises(NotImplementedError, match="NoBatch"):
        task_class().batch_run(BACKEND_HANDLE, ["0", "1"])
    assert ran == []


def test_subclasses_record_their_definition_order() -> None:
    first = make_task(lambda b, q: None, name="OrderA", backend=BACKEND)

    class Second(BaseTask):
        name = "OrderB"
        backend = BACKEND

    third = make_task(lambda b, q: None, name="OrderC", backend=BACKEND)

    orders = [task.__qdash_definition_order__ for task in (first, Second, third)]
    assert orders == sorted(orders)
    assert len(set(orders)) == 3
