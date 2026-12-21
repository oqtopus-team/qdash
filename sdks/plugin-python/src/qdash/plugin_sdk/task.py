"""The calibration task contract QDash executes on a backend."""

import itertools
import logging
import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, TypeVar

from qdash.plugin_sdk.backend import BaseBackend
from qdash.plugin_sdk.batch_strategy import BatchStrategy
from qdash.plugin_sdk.parameters import (
    SWEEP_VALUE_TYPES,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    RunParameterModel,
    RunParameterSpec,
    TaskDocumentation,
    TaskTypes,
    _is_bool_like,
    compatible_value_type,
)
from qdash.plugin_sdk.results import PostProcessResult, PreProcessResult, RunResult

__all__ = ["BaseTask", "batch_run_stub"]


logger = logging.getLogger(__name__)

_BatchRun = TypeVar("_BatchRun", bound=Callable[..., Any])
_BATCH_RUN_STUB_MARKER = "__qdash_batch_run_stub__"
_DEFINITION_ORDER = itertools.count(1)


def batch_run_stub(method: _BatchRun) -> _BatchRun:
    """Mark a ``batch_run`` that declares the interface but cannot run a batch.

    :meth:`BaseTask.supports_batch_run` is false for a ``batch_run`` this decorates,
    unless the task provides a :attr:`BaseTask.batch_strategy`. ``BaseTask`` already
    provides such a default, so a task that runs one qubit at a time needs neither an
    override nor this decorator. A backend's task base class that still overrides
    ``batch_run`` with its own placeholder decorates it so that subclasses keep reporting
    no batch support.
    """
    setattr(method, _BATCH_RUN_STUB_MARKER, True)
    return method


class BaseTask(ABC):
    """Base class for the task.

    Attributes
    ----------
    input_spec : Mapping[str, InputParameterSpec]
        Class-level declarations for calibration dependencies and resolution policy.
    run_spec : Mapping[str, RunParameterSpec]
        Class-level declarations for experiment configuration.
    output_spec : Mapping[str, OutputParameterSpec]
        Class-level declarations for calibration values produced by the task.
    documentation : TaskDocumentation | None
        Human-readable guidance published in the task catalog. When unset, the
        catalog falls back to the class docstring for the task description.
    """

    name: str = ""
    task_type: str
    # Human-readable guidance; the task catalog parses this declaration statically.
    documentation: ClassVar[TaskDocumentation | None] = None
    # Class-level parameter declarations
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = dict[str, InputParameterSpec]()
    # Experiment run configuration declarations
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = dict[str, RunParameterSpec]()
    # Calibration output declarations
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = dict[str, OutputParameterSpec]()
    r2_threshold: float = 0.7
    # Tasks that only restore temporary pulse inputs set this to False so their
    # values are not published to the calibration note.
    persist_calibration_note: ClassVar[bool] = True
    timeout = 60 * 120  # Default timeout of 2 hours
    # Name of the backend that executes this task. Concrete tasks must set it,
    # usually by inheriting from their backend's task base class.
    backend: str = ""
    registry: ClassVar[dict[str, dict[str, type["BaseTask"]]]] = {}
    # Increases with each subclass created, so a loader that registers a module's tasks
    # again follows creation order even when a later class rebinds an earlier name.
    __qdash_definition_order__: ClassVar[int] = 0

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__qdash_definition_order__ = next(_DEFINITION_ORDER)
        task_name = cls.name
        # Intermediate base classes (empty name) are neither validated nor registered.
        if not task_name:
            return
        backend = cls.backend
        if not isinstance(backend, str) or not backend:
            raise ValueError(f"{cls.__name__} must define a non-empty 'backend' class attribute")
        BaseTask.registry.setdefault(backend, {})[task_name] = cls

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        """Initialize task with parameters.

        Args:
        ----
            params: Optional dictionary containing task parameters

        """
        # Calibration input parameters (for provenance)
        self.input_parameters: dict[str, InputParameterModel] = {
            name: declaration.create_model()
            for name, declaration in self.__class__.input_spec.items()
        }
        # Calibration output parameters
        self.output_parameters: dict[str, OutputParameterModel] = {
            name: declaration.create_model()
            for name, declaration in self.__class__.output_spec.items()
        }
        # Experiment run configuration
        self.run_parameters: dict[str, RunParameterModel] = {
            name: declaration.create_model()
            for name, declaration in self.__class__.run_spec.items()
        }
        # Set by TaskExecutor after a complete re-execution snapshot is applied.
        self.input_parameters_from_snapshot = False
        # Explicit calibration input overrides; TaskExecutor applies them after
        # preprocess so they replace the database or snapshot baseline.
        self.input_overrides: dict[str, Any] = {}
        # Explicit run parameter values; TaskExecutor applies them on top of a
        # re-execution snapshot, which otherwise replaces every run parameter.
        self.run_overrides: dict[str, Any] = {}

        if params is not None:
            self._convert_and_set_parameters(params)

    def r2_is_lower_than_threshold(self, r2: float) -> bool:
        """Whether ``r2`` fails the threshold: at or below it, or not a finite number."""
        if _is_bool_like(r2) or not math.isfinite(r2):
            return True
        return r2 <= self.r2_threshold

    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return raw artifacts to persist before postprocessing.

        The executor calls this right after ``run()`` and saves each item as one NetCDF
        file before ``postprocess()`` runs, so the data is kept even when the fit fails or
        ``postprocess()`` raises. Return :class:`~qdash.plugin_sdk.NetCDFArtifact` objects,
        such as :class:`~qdash.plugin_sdk.PreFitRawData`, or plain numeric arrays, which
        QDash wraps in :class:`~qdash.plugin_sdk.ArrayRawData`.
        """
        return []

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Reject a re-execution snapshot whose run parameters this task cannot replay."""

    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Apply resolved and validated inputs immediately before execution."""

    def prepare_batch_inputs(self, backend: BaseBackend, qid: str) -> None:
        """Resolve one qid's own calibration inputs at the start of a batch.

        Batch execution has no preprocess. The executor calls this for each qid,
        after any snapshot is applied and before ``resolve_run_parameters``, so a
        task whose ``batch_run`` reads each qid's stored inputs can resolve them
        here and record run parameters that depend on them. A task with a
        :attr:`batch_strategy` resolves them in ``BatchStrategy.prepare_inputs``
        instead, and the executor does not call this. The default does nothing.
        """

    def resolve_distributed_inputs(
        self, backend: BaseBackend, qid: str
    ) -> dict[str, InputParameterModel]:
        """Return one MUX member's own stored calibration inputs for its result record.

        A MUX-level task runs once for the representative qubit, and the executor
        records each other member's result without running preprocess for it.
        The executor calls this for each such member so its record and provenance
        name the calibration values stored for that member. It must not change
        the task's own ``input_parameters``, which belong to the representative.
        Inputs that are not stored are left out. The default returns no inputs.
        """
        return {}

    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        """Resolve backend- or input-dependent run parameters before they are recorded.

        In ``TaskExecutor.execute()`` this runs after preprocess, explicit input
        overrides, and effective-input validation, so ``input_parameters`` hold
        their final values; it runs before ``prepare_run()`` and ``run()``.
        Batch execution has no preprocess, so inputs there come from a snapshot
        or the task defaults. Keep explicit and snapshot run parameter values.
        """

    def extract_batch_raw_data(
        self, backend: BaseBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        """Return raw artifacts grouped by qid for a batch result.

        Each list follows the rules of :meth:`extract_raw_data`; a qid left out saves
        nothing. A :attr:`batch_strategy` whose ``extract_raw_data`` returns ``None``
        leaves extraction to this method.
        """
        return {qid: [] for qid in qids}

    def _convert_value_to_type(self, value: Any, value_type: str) -> Any:
        """Convert value to the specified type.

        Args:
        ----
            value: Value to convert
            value_type: Target type

        Returns:
        -------
            Converted value

        """
        if value_type in ["np.linspace", "np.logspace", "np.arange", "range"]:
            if isinstance(value, (list, tuple)) and len(value) == 3:
                return tuple(value)  # Convert to tuple for storage
            raise ValueError(f"{value_type} requires a tuple/list of 3 values")
        if value_type == "int":
            if isinstance(value, str) and "*" in value:
                # Handle expressions like "150 * 1024"
                parts = [int(p.strip()) for p in value.split("*")]
                result = 1
                for p in parts:
                    result *= p
                return result
            return int(value)
        if value_type == "float":
            return float(value)
        if value_type == "list":
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"list requires a JSON array, got {value!r}")
            return list(value)
        return value

    def _convert_and_set_parameters(self, params: dict[str, Any]) -> None:
        """Convert and set parameters from dictionary.

        Args:
        ----
            params: Dictionary containing task parameters

        """
        # Handle run_parameters (shared experiment configuration fallbacks)
        if "run_parameters" in params:
            self._set_run_parameters(params["run_parameters"])
        # Backward compatibility: old input_parameters -> run_parameters
        elif "input_parameters" in params:
            self._set_run_parameters(params["input_parameters"])
        # Explicit run parameter values set for this task
        if "run" in params:
            self._set_run_overrides(params["run"])

        # Calibration input overrides. ``calibration_inputs`` is the legacy key.
        if "calibration_inputs" in params:
            self._set_input_overrides(params["calibration_inputs"])
        if "input" in params:
            self._set_input_overrides(params["input"])

    def _set_run_parameters(self, run_params: dict[str, Any]) -> None:
        """Set run parameters (experiment configuration).

        Only parameters the task declares in ``run_spec`` are set. A task reads
        its run parameters by name, so a value under any other name (a flow's
        shared default meant for another task, a stale template entry) would
        never be used, and recording it would misstate the task's settings.

        Args:
        ----
            run_params: Dictionary of run parameters

        """
        for name, param_data in run_params.items():
            if name not in self.run_parameters:
                logger.debug(
                    "%s ignores run parameter %r: not declared in run_spec",
                    self.__class__.__name__,
                    name,
                )
                continue
            value = param_data.get("value")
            if value is not None:
                value_type = self._resolve_run_value_type(name, param_data.get("value_type"))
                converted_value = self._convert_value_to_type(value, value_type)
                self.run_parameters[name].value = converted_value
                self.run_parameters[name].value_type = value_type

    def _set_run_overrides(self, overrides: Mapping[str, Any]) -> None:
        """Set and record explicit run parameter values.

        Unlike ``_set_run_parameters``, an undeclared name fails because the value
        was set for this task specifically.

        Args:
        ----
            overrides: Run parameter names mapped to a value or ``{"value": ...}``

        """
        for name, data in overrides.items():
            if name not in self.run_parameters:
                raise ValueError(f"{self.name} does not declare run parameter {name!r}")
            param_data = data if isinstance(data, Mapping) else {"value": data}
            value = param_data.get("value")
            if value is None:
                raise ValueError(f"Run parameter {name!r} for {self.name} needs a value")
            value_type = self._resolve_run_value_type(name, param_data.get("value_type"))
            converted_value = self._convert_value_to_type(value, value_type)
            self.run_parameters[name].value = converted_value
            self.run_parameters[name].value_type = value_type
            self.run_overrides[name] = converted_value

    def _resolve_run_value_type(self, name: str, requested: Any) -> str:
        """Return the ``value_type`` a run value sets on the parameter ``name``.

        A parameter declared with a sweep constructor takes any sweep constructor or
        explicit ``list`` values, and the parameter then records the type it ran
        with. A scalar parameter keeps its declared type: a scalar type hint is
        informational, and a sweep for a scalar (or a scalar for a sweep) fails.
        """
        declared = self.run_parameters[name].value_type
        if not compatible_value_type(declared, requested):
            raise ValueError(
                f"{self.name}.{name} declares {declared!r} and cannot take a {requested!r} value"
            )
        if declared in SWEEP_VALUE_TYPES and requested is not None:
            return str(requested)
        return declared

    def _set_input_overrides(self, overrides: Mapping[str, Any]) -> None:
        """Record explicit calibration input overrides.

        Values are validated against ``input_spec`` here, so an undeclared name or a
        forbidden override fails when the task is created rather than being dropped.
        TaskExecutor applies the recorded values after preprocess.

        Args:
        ----
            overrides: Input names mapped to a value or ``{"value": ...}``

        """
        for name, data in overrides.items():
            declaration = self.__class__.input_spec.get(name)
            if declaration is None:
                raise ValueError(f"{self.name} does not declare calibration input {name!r}")
            value = data.get("value") if isinstance(data, Mapping) else data
            if value is None:
                raise ValueError(f"Input override {name!r} for {self.name} needs a value")
            self.input_overrides[name] = declaration.coerce_override(name, value)

    @abstractmethod
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Preprocess the task. This method is called before the task is executed.

        Args:
        ----
            backend: Backend object for device communication
            qid: qubit id

        """

    @abstractmethod
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Postprocess the task. This method is called after the task is executed.

        Args:
        ----
            backend: Backend object for device communication
            execution_id: execution id
            run_result: RunResult object
            qid: qubit id

        """

    @abstractmethod
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        """Run the task.

        Args:
        ----
            backend: Backend object for device communication
            qid: qubit id

        """

    @property
    def batch_strategy(self) -> BatchStrategy | None:
        """The strategy that runs this task over a batch of qids, or ``None``.

        A task that measures several qubits in one experiment overrides this, usually
        with ``functools.cached_property`` so one strategy serves the whole batch, which
        makes :meth:`supports_batch_run` true. QDash then runs batches through the
        strategy instead of ``batch_run``. The default, ``None``, leaves batch execution
        to ``batch_run``.
        """
        return None

    @classmethod
    def supports_batch_run(cls) -> bool:
        """Whether this task can run a batch.

        True when the task overrides :attr:`batch_strategy` (with anything but ``None``)
        or overrides ``batch_run`` with a working implementation.
        """
        owner = next(klass for klass in cls.__mro__ if "batch_strategy" in vars(klass))
        if owner is not BaseTask and vars(owner)["batch_strategy"] is not None:
            return True
        return not getattr(cls.batch_run, _BATCH_RUN_STUB_MARKER, False)

    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits.

        Optional and superseded by :attr:`batch_strategy`, which QDash uses instead when
        a task provides one. A task without a strategy that measures several qubits in
        one experiment may still override this, which makes :meth:`supports_batch_run`
        true. The default runs nothing.

        Args:
        ----
            backend: Backend object for device communication
            qids: list of qubit ids

        Raises:
        ------
            NotImplementedError: The task does not override ``batch_run``.

        """
        raise NotImplementedError(f"{type(self).__name__} does not implement batch_run")

    def is_valid(self, r2: float) -> None:
        """Diagnose the task. This method is called to check the task status."""
        if self.r2_is_lower_than_threshold(r2):
            raise ValueError(f"R^2 value of {self.name} is too low: {r2}")

    def get_output_parameters(self) -> list[str]:
        """Return the output parameter names of the task."""
        return list(self.output_parameters.keys())

    def get_input_parameters(self) -> list[str]:
        """Return the input parameter names (calibration dependencies) of the task."""
        return list(self.input_parameters.keys())

    def get_run_parameters(self) -> list[str]:
        """Return the run parameter names (experiment configuration) of the task."""
        return list(self.run_parameters.keys())

    def get_name(self) -> str:
        """Return the name of the task."""
        return self.name

    def get_task_type(self) -> str:
        """Return the type of the task."""
        return self.task_type

    def is_global_task(self) -> bool:
        """Return True if the task is a global task."""
        return bool(self.task_type == TaskTypes.GLOBAL)

    def is_qubit_task(self) -> bool:
        """Return True if the task is a qubit task."""
        return bool(self.task_type == TaskTypes.QUBIT)

    def is_coupling_task(self) -> bool:
        """Return True if the task is a coupling task."""
        return bool(self.task_type == TaskTypes.COUPLING)

    def is_system_task(self) -> bool:
        """Return True if the task is a system task."""
        return bool(self.task_type == TaskTypes.SYSTEM)

    def is_mux_task(self) -> bool:
        """Return True if the task is a MUX task."""
        return bool(self.task_type == TaskTypes.MUX)

    def attach_execution_id(self, execution_id: str) -> dict[str, OutputParameterModel]:
        """Attach the execution id to the output parameters."""
        for value in self.output_parameters.values():
            value.execution_id = execution_id
        return self.output_parameters

    def attach_task_id(self, task_id: str) -> dict[str, OutputParameterModel]:
        """Attach the task id to the output parameters."""
        for value in self.output_parameters.values():
            value.task_id = task_id
        return self.output_parameters
