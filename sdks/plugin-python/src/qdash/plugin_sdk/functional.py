"""Build calibration tasks from plain functions instead of ``BaseTask`` subclasses.

:func:`calibration_task` turns a function into a task class, and :func:`make_task` builds one
from a function at run time, for example once per protocol of a third-party calibration
library::

    @calibration_task(name="CheckLabRabi", backend="my_lab", output_spec={...})
    def check_lab_rabi(backend, qid, *, run_params):
        amplitude = backend.measure_rabi(qid, shots=run_params["shots"])
        return {"rabi_amplitude": amplitude}

Each call returns a real ``BaseTask`` subclass, registered in ``BaseTask.registry`` like a
hand-written one, so QDash runs, records, and re-executes it with no special handling.

The function runs as the task's ``run`` phase. It takes ``(backend, qid)`` positionally and
any of these keyword arguments, which it receives only when it declares them (or
``**kwargs``):

- ``inputs``: the resolved calibration inputs, ``{name: value}``;
- ``run_params``: the run parameters, ``{name: value}``, sweeps expanded by
  ``RunParameterModel.get_value``;
- ``task``: the task instance, for its parameter models and helpers.

Without a ``postprocess`` hook the function returns the task's outputs: a
``PostProcessResult``, a mapping of output name to value, or ``None`` for no outputs. A
mapping value may be an ``OutputParameterModel``, a mapping of model fields such as
``{"value": 1.2, "error": 0.1}``, or a bare value; the last two start from the declared
``output_spec`` entry. With a ``postprocess`` hook the function may return anything,
including a ``RunResult`` carrying ``r2``, and the hook, called with
``(backend, execution_id, run_result, qid)`` and the same keywords, returns the outputs.

A ``preprocess`` hook, called with ``(backend, qid)`` and the same keywords, may return a
``PreProcessResult`` or ``None``. Without one the task inherits ``base``'s preprocess, or,
for ``BaseTask``, records its inputs and run parameters as declared. Calibration inputs are
read from the database by a backend's task base class, so a task with database inputs
passes that class as ``base``.

The function's signature is checked when the task is built, so a function that requires
anything else fails at import with a ``TypeError`` instead of when the task runs.

The task class is recorded on the module it belongs to (``module``, by default the
function's), so the QDash worker registers it again in declaration order and rolls it back
when the module fails to import, even when no module attribute names it.
"""

from __future__ import annotations

import inspect
import keyword
import re
import sys
import types
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final, get_args

from qdash.plugin_sdk.parameters import (
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    RunParameterSpec,
    TaskDocumentation,
    TaskType,
)
from qdash.plugin_sdk.results import PostProcessResult, PreProcessResult, RunResult
from qdash.plugin_sdk.task import BaseTask, batch_run_stub

if TYPE_CHECKING:
    from qdash.plugin_sdk.backend import BaseBackend

__all__ = [
    "MODULE_TASKS_ATTRIBUTE",
    "calibration_task",
    "make_task",
    "module_task_classes",
]

MODULE_TASKS_ATTRIBUTE: Final = "__qdash_tasks__"
"""Module attribute holding the tasks built for the module, by ``(backend, name)``."""

TASK_KEYWORDS: Final = ("inputs", "run_params", "task")
_TASK_TYPES: Final[frozenset[str]] = frozenset(get_args(TaskType))
_NON_IDENTIFIER: Final = re.compile(r"\W")
_KEYWORD_KINDS: Final = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


class _Call:
    """A function checked once, called with the task keywords it declares."""

    def __init__(
        self, function: Callable[..., Any], role: str, positional: tuple[str, ...]
    ) -> None:
        if not callable(function):
            msg = f"{role} must be callable, got {type(function).__name__}"
            raise TypeError(msg)
        try:
            signature = inspect.signature(function)
        except (TypeError, ValueError) as exc:
            msg = f"{role} {_describe(function)} has no inspectable signature"
            raise TypeError(msg) from exc
        parameters = signature.parameters.values()
        takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
        self.keywords = tuple(
            name
            for name in TASK_KEYWORDS
            if takes_any
            or (name in signature.parameters and signature.parameters[name].kind in _KEYWORD_KINDS)
        )
        try:
            signature.bind(*positional, **dict.fromkeys(self.keywords))
        except TypeError as exc:
            msg = (
                f"{role} {_describe(function)}{signature} must take ({', '.join(positional)}) "
                f"positionally and may take only the keyword arguments {', '.join(TASK_KEYWORDS)}: "
                f"{exc}"
            )
            raise TypeError(msg) from exc
        self.function = function

    def __call__(self, task: BaseTask, *args: object) -> Any:
        values: dict[str, object] = {}
        if "inputs" in self.keywords:
            values["inputs"] = {name: p.value for name, p in task.input_parameters.items()}
        if "run_params" in self.keywords:
            values["run_params"] = {name: p.get_value() for name, p in task.run_parameters.items()}
        if "task" in self.keywords:
            values["task"] = task
        return self.function(*args, **values)


def _describe(function: object) -> str:
    return str(getattr(function, "__qualname__", None) or repr(function))


def _require_name(kind: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"Task {kind} must be a non-empty string, got {value!r}"
        raise ValueError(msg)
    return value


def _spec_mapping(
    task_name: str, attribute: str, value: Mapping[str, Any] | None, spec_type: type
) -> dict[str, Any] | None:
    """Return a private copy of a spec mapping after checking its keys and values."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        msg = f"Task {task_name!r} {attribute} must be a mapping, got {type(value).__name__}"
        raise TypeError(msg)
    for name, spec in value.items():
        if not isinstance(name, str) or not name:
            msg = f"Task {task_name!r} {attribute} key {name!r} must be a non-empty string"
            raise TypeError(msg)
        if not isinstance(spec, spec_type):
            msg = (
                f"Task {task_name!r} {attribute}[{name!r}] must be a {spec_type.__name__}, "
                f"got {type(spec).__name__}"
            )
            raise TypeError(msg)
    return dict(value)


def _class_name_for(name: str) -> str:
    """Return a valid class name derived from a task name."""
    candidate = _NON_IDENTIFIER.sub("_", name)
    if not candidate.isidentifier():
        candidate = f"Task_{candidate}"
    if keyword.iskeyword(candidate):
        candidate = f"{candidate}_"
    return candidate


def _output_model(name: str, value: object, spec: OutputParameterSpec | None) -> object:
    """Return the output model for one returned output value."""
    if isinstance(value, ParameterModel):
        return value
    declared = spec.create_model() if spec is not None else OutputParameterModel()
    fields = {**value} if isinstance(value, Mapping) else {"value": value}
    try:
        return OutputParameterModel.model_validate({**declared.model_dump(), **fields})
    except ValueError as exc:
        msg = f"Output {name!r} cannot hold {value!r}: {exc}"
        raise ValueError(msg) from exc


def _outputs_type_error(task_name: str, result: object, hook: str) -> TypeError:
    msg = (
        f"{hook} of task {task_name!r} returned {type(result).__name__}; return a "
        "PostProcessResult, a mapping of output names to values, or None"
    )
    return TypeError(msg)


def _post_process_result(task: BaseTask, result: object, hook: str) -> PostProcessResult:
    """Normalize a function's outputs into a fresh ``PostProcessResult``."""
    if result is None:
        return PostProcessResult(output_parameters={})
    if isinstance(result, PostProcessResult):
        # A MUX task postprocesses one run result once per member qubit; each gets its own
        # output models, since the executor stamps them with the member's task id.
        copies = {name: model.model_copy() for name, model in result.output_parameters.items()}
        return result.model_copy(update={"output_parameters": copies})
    if not isinstance(result, Mapping):
        raise _outputs_type_error(task.name, result, hook)
    outputs: dict[str, Any] = {}
    for name, value in result.items():
        if not isinstance(name, str):
            msg = f"{hook} of task {task.name!r} returned a non-string output name {name!r}"
            raise TypeError(msg)
        outputs[name] = _output_model(name, value, type(task).output_spec.get(name))
    return PostProcessResult(output_parameters=outputs)


def _attach_to_module(module_name: str, task_class: type[BaseTask]) -> None:
    """Record ``task_class`` on its loaded module so the worker can find it again."""
    module = sys.modules.get(module_name)
    if module is None:
        return
    tasks = vars(module).setdefault(MODULE_TASKS_ATTRIBUTE, {})
    if isinstance(tasks, dict):
        key = (task_class.backend, task_class.name)
        # Re-insert so a rebuilt task moves to the end, after the tasks built before it.
        tasks.pop(key, None)
        tasks[key] = task_class


def module_task_classes(module: types.ModuleType) -> tuple[type[BaseTask], ...]:
    """Return the tasks :func:`make_task` built for ``module``, in build order."""
    tasks = vars(module).get(MODULE_TASKS_ATTRIBUTE)
    if not isinstance(tasks, dict):
        return ()
    return tuple(
        task
        for task in tasks.values()
        if isinstance(task, type)
        and issubclass(task, BaseTask)
        and task.__module__ == module.__name__
    )


def _is_abstract(base: type[BaseTask], method: str) -> bool:
    return bool(getattr(getattr(base, method, None), "__isabstractmethod__", False))


def make_task(
    run: Callable[..., Any],
    *,
    name: str,
    backend: str,
    task_type: TaskType = "qubit",
    input_spec: Mapping[str, InputParameterSpec] | None = None,
    run_spec: Mapping[str, RunParameterSpec] | None = None,
    output_spec: Mapping[str, OutputParameterSpec] | None = None,
    documentation: TaskDocumentation | None = None,
    timeout: int | None = None,
    r2_threshold: float | None = None,
    persist_calibration_note: bool | None = None,
    preprocess: Callable[..., Any] | None = None,
    postprocess: Callable[..., Any] | None = None,
    base: type[BaseTask] = BaseTask,
    class_name: str | None = None,
    module: str | None = None,
) -> type[BaseTask]:
    """Build and register a task class that runs ``run``.

    Args:
        run: The task's run phase; see the module docstring for its signature and returns.
        name: Task name, unique within ``backend``.
        backend: Name of the backend that runs the task.
        task_type: One of ``"qubit"``, ``"coupling"``, ``"global"``, ``"system"``, ``"mux"``.
        input_spec: Calibration inputs, as ``BaseTask.input_spec``.
        run_spec: Run parameters, as ``BaseTask.run_spec``.
        output_spec: Calibration outputs, as ``BaseTask.output_spec``.
        documentation: Catalog guidance. Without it the catalog describes the task with
            ``run``'s docstring, which becomes the class docstring.
        timeout: Seconds before the task times out; ``None`` keeps ``base``'s.
        r2_threshold: Lowest accepted R²; ``None`` keeps ``base``'s.
        persist_calibration_note: Whether outputs reach the calibration note; ``None`` keeps
            ``base``'s.
        preprocess: Optional preprocess hook; see the module docstring.
        postprocess: Optional postprocess hook; see the module docstring.
        base: Task class to extend, such as a backend's task base class whose preprocess
            loads calibration inputs. Its ``batch_run`` is replaced: a function-built task
            runs one qubit at a time.
        class_name: Name of the generated class. Defaults to ``name`` made an identifier.
        module: Module the class belongs to. Defaults to ``run.__module__``; pass
            ``__name__`` when ``run`` comes from another package.

    Returns:
        The registered task class.

    Raises:
        TypeError: A function's signature or a spec has the wrong shape.
        ValueError: ``name``, ``backend``, ``task_type``, or ``class_name`` is invalid.
    """
    task_name = _require_name("name", name)
    backend_name = _require_name("backend", backend)
    if task_type not in _TASK_TYPES:
        msg = (
            f"Task {task_name!r} task_type must be one of {sorted(_TASK_TYPES)}, got {task_type!r}"
        )
        raise ValueError(msg)
    if not (isinstance(base, type) and issubclass(base, BaseTask)):
        msg = f"Task {task_name!r} base must be a BaseTask subclass, got {base!r}"
        raise TypeError(msg)
    if documentation is not None and not isinstance(documentation, TaskDocumentation):
        msg = f"Task {task_name!r} documentation must be a TaskDocumentation"
        raise TypeError(msg)
    owner = module if module is not None else getattr(run, "__module__", None)
    if not isinstance(owner, str) or not owner:
        msg = f"Task {task_name!r} cannot tell which module {run!r} belongs to; pass module="
        raise TypeError(msg)
    qualified = class_name if class_name is not None else _class_name_for(task_name)
    if not isinstance(qualified, str) or not all(
        part.isidentifier() and not keyword.iskeyword(part) for part in qualified.split(".")
    ):
        msg = f"Task {task_name!r} class_name {qualified!r} must be a Python identifier"
        raise ValueError(msg)

    run_call = _Call(run, f"Task {task_name!r} run function", ("backend", "qid"))
    pre_call = (
        None
        if preprocess is None
        else _Call(preprocess, f"Task {task_name!r} preprocess", ("backend", "qid"))
    )
    post_call = (
        None
        if postprocess is None
        else _Call(
            postprocess,
            f"Task {task_name!r} postprocess",
            ("backend", "execution_id", "run_result", "qid"),
        )
    )

    namespace: dict[str, Any] = {
        "__module__": owner,
        "__qualname__": qualified,
        "__doc__": run.__doc__,
        "name": task_name,
        "backend": backend_name,
        "task_type": task_type,
    }
    for attribute, value, spec_type in (
        ("input_spec", input_spec, InputParameterSpec),
        ("run_spec", run_spec, RunParameterSpec),
        ("output_spec", output_spec, OutputParameterSpec),
    ):
        specs = _spec_mapping(task_name, attribute, value, spec_type)
        if specs is not None:
            namespace[attribute] = specs
    if documentation is not None:
        namespace["documentation"] = documentation
    overrides = {
        "timeout": timeout,
        "r2_threshold": r2_threshold,
        "persist_calibration_note": persist_calibration_note,
    }
    namespace.update({key: value for key, value in overrides.items() if value is not None})

    def run_phase(self: BaseTask, backend: BaseBackend, qid: str) -> RunResult:
        result = run_call(self, backend, qid)
        if post_call is not None:
            return result if isinstance(result, RunResult) else RunResult(raw_result=result)
        if isinstance(result, RunResult):
            msg = (
                f"Run function of task {self.name!r} returned a RunResult; return the outputs, "
                "or pass postprocess= to process a RunResult"
            )
            raise TypeError(msg)
        if result is not None and not isinstance(result, (PostProcessResult, Mapping)):
            raise _outputs_type_error(self.name, result, "Run function")
        return RunResult(raw_result=result)

    def postprocess_phase(
        self: BaseTask, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        if post_call is None:
            return _post_process_result(self, run_result.raw_result, "Run function")
        result = post_call(self, backend, execution_id, run_result, qid)
        return _post_process_result(self, result, "Postprocess")

    methods: dict[str, types.FunctionType] = {"run": run_phase, "postprocess": postprocess_phase}

    if pre_call is not None:
        inherited = None if _is_abstract(base, "preprocess") else base.preprocess

        def preprocess_phase(self: BaseTask, backend: BaseBackend, qid: str) -> PreProcessResult:
            result = pre_call(self, backend, qid)
            if result is None:
                if inherited is not None:
                    return inherited(self, backend, qid)
                return _declared_preprocess_result(self)
            if not isinstance(result, PreProcessResult):
                msg = (
                    f"Preprocess of task {self.name!r} returned {type(result).__name__}; "
                    "return a PreProcessResult or None"
                )
                raise TypeError(msg)
            return result

        methods["preprocess"] = preprocess_phase
    for method, function in methods.items():
        function.__qualname__ = f"{qualified}.{method}"
        function.__module__ = owner
    namespace.update(methods)
    if pre_call is None and _is_abstract(base, "preprocess"):
        namespace["preprocess"] = _default_preprocess
    # Always, even over a base's working batch_run, which would bypass ``run``.
    namespace["batch_run"] = _unsupported_batch_run

    # The base is only known at run time, which static checkers cannot follow.
    build_class: Any = types.new_class
    task_class = build_class(
        qualified.rpartition(".")[2], (base,), {}, lambda ns: ns.update(namespace)
    )
    if not (isinstance(task_class, type) and issubclass(task_class, BaseTask)):
        msg = f"Task {task_name!r} could not be built as a BaseTask subclass"
        raise TypeError(msg)
    _attach_to_module(owner, task_class)
    return task_class


def calibration_task(
    *,
    name: str,
    backend: str,
    task_type: TaskType = "qubit",
    input_spec: Mapping[str, InputParameterSpec] | None = None,
    run_spec: Mapping[str, RunParameterSpec] | None = None,
    output_spec: Mapping[str, OutputParameterSpec] | None = None,
    documentation: TaskDocumentation | None = None,
    timeout: int | None = None,
    r2_threshold: float | None = None,
    persist_calibration_note: bool | None = None,
    preprocess: Callable[..., Any] | None = None,
    postprocess: Callable[..., Any] | None = None,
    base: type[BaseTask] = BaseTask,
    class_name: str | None = None,
) -> Callable[[Callable[..., Any]], type[BaseTask]]:
    """Return a decorator that turns a function into a registered task class.

    The decorated name is bound to the task class, which keeps the function's module and
    name (or ``class_name``), so the module attribute and the class agree. The arguments
    are those of :func:`make_task`.
    """

    def decorate(function: Callable[..., Any]) -> type[BaseTask]:
        function_name = getattr(function, "__name__", None)
        qualname = getattr(function, "__qualname__", None)
        chosen = class_name or function_name
        if isinstance(qualname, str) and isinstance(chosen, str) and "<locals>" not in qualname:
            prefix = qualname.rpartition(".")[0]
            chosen = f"{prefix}.{chosen}" if prefix else chosen
        return make_task(
            function,
            name=name,
            backend=backend,
            task_type=task_type,
            input_spec=input_spec,
            run_spec=run_spec,
            output_spec=output_spec,
            documentation=documentation,
            timeout=timeout,
            r2_threshold=r2_threshold,
            persist_calibration_note=persist_calibration_note,
            preprocess=preprocess,
            postprocess=postprocess,
            base=base,
            class_name=chosen,
        )

    return decorate


def _declared_preprocess_result(task: BaseTask) -> PreProcessResult:
    return PreProcessResult(
        input_parameters=task.input_parameters, run_parameters=task.run_parameters
    )


def _default_preprocess(self: BaseTask, backend: BaseBackend, qid: str) -> PreProcessResult:
    """Record the task's inputs and run parameters as declared."""
    return _declared_preprocess_result(self)


@batch_run_stub
def _unsupported_batch_run(self: BaseTask, backend: BaseBackend, qids: list[str]) -> RunResult:
    """Function-built tasks run one qubit at a time."""
    msg = f"{self.name} does not support batch execution"
    raise NotImplementedError(msg)
