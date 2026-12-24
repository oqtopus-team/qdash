"""The calibration task contract QDash executes on a backend."""

import itertools
import logging
import math
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, cast

from typing_extensions import TypeVar

from qdash.plugin_sdk._values import (
    _as_float,
    _as_int,
    _convert_unit,
    _is_scalar_bool,
    _sweep_points,
)
from qdash.plugin_sdk.backend import BaseBackend
from qdash.plugin_sdk.batch_runner import BatchRunner, _removed_hooks_error
from qdash.plugin_sdk.figures import FigureLike
from qdash.plugin_sdk.input_resolution import resolve_database_inputs
from qdash.plugin_sdk.parameter_spec import ParameterDef, ParameterRef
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
    TaskWarning,
    _coerce_declared_number,
    _is_bool_like,
    compatible_value_type,
)
from qdash.plugin_sdk.qubit import resolve_qid
from qdash.plugin_sdk.results import PostProcessResult, RunResult, _is_finite_real
from qdash.plugin_sdk.run_params import RunParam, TaskRunParams, _RunField, _RunParamsBinder
from qdash.plugin_sdk.units import Unit

__all__ = ["BaseTask", "TaskInputs"]


logger = logging.getLogger(__name__)

_DEFINITION_ORDER = itertools.count(1)
_QUBIT_ROLES = ("self", "control", "target")

OutputValue = float | int | str | tuple[float | int, float | int | None]
"""One output :meth:`BaseTask.accept` takes: a value, or a ``(value, error)`` pair."""

_V = TypeVar("_V")

# Hooks removed from the task contract, each with the hook that replaces it.
_REMOVED_TASK_HOOKS = {
    "preprocess": "resolve_inputs(backend, qid) -> None",
    "batch_run": "a BatchRunner returned from the batch_runner property",
    "extract_batch_raw_data": "BatchRunner.extract_raw_data(backend, qids, run_result)",
}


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
    # A MUX-level task runs once for a MUX's representative qubit and QDash fans its
    # result out to the other members of the MUX.
    is_mux_level: ClassVar[bool] = False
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
        error = _removed_hooks_error(cls, BaseTask, _REMOVED_TASK_HOOKS, "task")
        if error is not None:
            raise error
        cls.__qdash_definition_order__ = next(_DEFINITION_ORDER)
        _merge_run_params(cls)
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
        # resolve_inputs so they replace the database or snapshot baseline.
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

    def check_fit_quality(
        self, *, r2: float, value: float, parameter_name: str, at_bound: bool = False
    ) -> str | None:
        """Return why a fit must not be stored, or ``None`` when it may.

        A fit is refused when its R² or fitted ``value`` (named ``parameter_name``) is not
        a finite number, when R² is at or below ``r2_threshold``, or when the fit ended at
        the edge of its search range (``at_bound``).
        """
        if not (_is_finite_real(r2) and _is_finite_real(value)):
            return f"the fit returned non-finite values (R²={r2}, {parameter_name}={value})"
        if self.r2_is_lower_than_threshold(r2):
            return f"R²={r2:.3f} is at or below the threshold {self.r2_threshold}"
        if at_bound:
            return f"the fitted {parameter_name} lies at the edge of the sweep's search range"
        return None

    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
        """Return ``qid``'s raw artifacts to persist before postprocessing.

        The executor calls this right after ``run()`` and saves each item as one NetCDF
        file before ``postprocess()`` runs, so the data is kept even when the fit fails or
        ``postprocess()`` raises. Return :class:`~qdash.plugin_sdk.NetCDFArtifact` objects,
        such as :class:`~qdash.plugin_sdk.PreFitRawData`, or plain numeric arrays, which
        QDash wraps in :class:`~qdash.plugin_sdk.ArrayRawData`. In a batch whose
        :attr:`batch_runner` extracts nothing (its ``extract_raw_data`` returns ``None``),
        the executor calls this once per qid with the batch ``run_result``.
        """
        return []

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Reject a re-execution snapshot whose run parameters this task cannot replay."""

    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Apply resolved and validated inputs immediately before execution."""

    def resolve_distributed_inputs(
        self, backend: BaseBackend, qid: str
    ) -> dict[str, InputParameterModel]:
        """Return one MUX member's own stored calibration inputs for its result record.

        A MUX-level task runs once for the representative qubit, and the executor
        records each other member's result without running :meth:`resolve_inputs` for it.
        The executor calls this for each such member so its record and provenance
        name the calibration values stored for that member. It must not change
        the task's own ``input_parameters``, which belong to the representative.
        Inputs that are not stored are left out. The default returns no inputs.
        """
        return {}

    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        """Resolve backend- or input-dependent run parameters before they are recorded.

        In ``TaskExecutor.execute()`` this runs after :meth:`resolve_inputs`, explicit
        input overrides, and effective-input validation, so ``input_parameters`` hold
        their final values; it runs before ``prepare_run()`` and ``run()``.
        Batch execution calls the :attr:`batch_runner`'s ``resolve_inputs`` instead,
        so inputs there come from the runner, a snapshot, or the task defaults. Keep
        explicit and snapshot run parameter values.
        """

    def _convert_value_to_type(self, value: Any, value_type: str) -> Any:
        """Convert value to the specified type.

        Args:
        ----
            value: Value to convert
            value_type: Target type

        Returns:
        -------
            Converted value

        Raises:
        ------
            ValueError: A sweep is not three values, or an ``int`` or ``float`` value is a
                bool, a non-numeric string, or (for ``int``) not integral.
            TypeError: An ``int`` or ``float`` value is neither a number nor a string.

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
            return _coerce_declared_number(value, "int")
        if value_type == "float":
            return _coerce_declared_number(value, "float")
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
        TaskExecutor applies the recorded values after :meth:`resolve_inputs`.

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

    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        """Resolve the declared calibration inputs; called before the task runs.

        The default reads each ``input_spec`` declaration from the stored calibration of the
        qid its ``qid_role`` names (see :func:`~qdash.plugin_sdk.resolve_qid`): a
        ``"coupling"`` input from ``backend.get_coupling_calibration_data``, a ``"self"``,
        ``"control"``, or ``"target"`` input from ``backend.get_qubit_calibration_data``.
        Resolved inputs replace :attr:`input_parameters`; an input that is not stored keeps
        its current model. A missing required input does not raise here: QDash applies
        input overrides afterwards, then validates the effective inputs. After a complete
        re-execution snapshot (``input_parameters_from_snapshot``) the backend is not read.

        A task overrides this to resolve inputs another way or to compute them, and
        leaves the result in :attr:`input_parameters`, which QDash records.

        Args:
        ----
            backend: Backend object for device communication
            qid: qubit id

        Raises:
        ------
            ValueError: A stored unit is unknown or does not convert to the declared unit.

        """
        if not self.input_parameters_from_snapshot:
            self.input_parameters = self._resolve_inputs_from_backend(backend, qid)

    def _resolve_inputs_from_backend(
        self, backend: BaseBackend, qid: str
    ) -> dict[str, InputParameterModel]:
        """Return :attr:`input_parameters` with every stored declared input resolved.

        See :meth:`resolve_inputs` for how ``qid_role`` picks the stored calibration. The task's
        own ``input_parameters`` are not modified.

        Raises:
        ------
            ValueError: A stored unit is unknown or does not convert to the declared unit.

        """
        resolved = dict(self.input_parameters)
        by_role: dict[str, dict[str, InputParameterSpec]] = {}
        for key, declaration in type(self).input_spec.items():
            by_role.setdefault(declaration.qid_role, {})[key] = declaration
        for role, declarations in by_role.items():
            target_qid = resolve_qid(qid, role)
            stored = (
                backend.get_coupling_calibration_data(target_qid)
                if role not in _QUBIT_ROLES
                else backend.get_qubit_calibration_data(target_qid)
            )
            resolved = resolve_database_inputs(declarations, stored, resolved).inputs
        return resolved

    @abstractmethod
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Postprocess the task. This method is called after the task is executed.

        QDash stamps the execution and task ids on every returned output, so a task
        returns its outputs without them.

        Args:
        ----
            backend: Backend object for device communication
            qid: qubit id
            run_result: RunResult object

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
    def batch_runner(self) -> BatchRunner | None:
        """The runner that measures a batch of this task's qids, or ``None``.

        A task that measures several qubits in one experiment overrides this, usually
        with ``functools.cached_property`` so one runner serves the whole batch, which
        makes :meth:`supports_batch_run` true. The default, ``None``, means the task
        runs one qid at a time and cannot run a batch.
        """
        return None

    @classmethod
    def supports_batch_run(cls) -> bool:
        """Whether this task can run a batch.

        True when the task overrides :attr:`batch_runner` with anything but ``None``.
        """
        owner = next(klass for klass in cls.__mro__ if "batch_runner" in vars(klass))
        return owner is not BaseTask and vars(owner)["batch_runner"] is not None

    @property
    def inputs(self) -> "TaskInputs":
        """Typed access to the resolved calibration inputs, keyed by parameter definition.

        ``self.inputs[params.t1]`` returns the input ``input_spec`` declares for that
        definition, read from :attr:`input_parameters` when called; see :class:`TaskInputs`.
        """
        return TaskInputs(self)

    def _run_model(self, key: str) -> RunParameterModel:
        # A re-execution replays a snapshot recorded before a run parameter was added to
        # run_spec, so a declared key missing from run_parameters reads its default.
        model = self.run_parameters.get(key)
        if model is not None:
            return model
        declaration = type(self).run_spec.get(key)
        if declaration is not None:
            return declaration.create_model()
        msg = f"{self.name or type(self).__name__} declares no run parameter {key!r}"
        raise KeyError(msg)

    def _input_model(self, key: str) -> InputParameterModel:
        try:
            return self.input_parameters[key]
        except KeyError:
            msg = f"{self.name or type(self).__name__} declares no input parameter {key!r}"
            raise KeyError(msg) from None

    def _describe(self, kind: str, key: str) -> str:
        return f"{self.name or type(self).__name__} {kind} parameter {key!r}"

    def run_int(self, key: str) -> int:
        """Return run parameter ``key`` as an integer.

        An integral float such as ``1024.0`` is accepted.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            ValueError: The value is a bool, not finite, or not integral.
            TypeError: The value is not a number.

        """
        value = self._run_model(key).value
        return _as_int(value, self._describe("run", key))

    def run_float(self, key: str) -> float:
        """Return run parameter ``key`` as a finite float.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            ValueError: The value is a bool or not finite.
            TypeError: The value is not a number.

        """
        value = self._run_model(key).value
        return _as_float(value, self._describe("run", key))

    def run_str(self, key: str) -> str:
        """Return run parameter ``key`` as a string.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            TypeError: The value is not a string.

        """
        value = self._run_model(key).value
        if not isinstance(value, str):
            raise TypeError(f"{self._describe('run', key)} must be a string: {value!r}")
        return value

    def run_bool(self, key: str) -> bool:
        """Return run parameter ``key`` as a bool.

        A Python bool or a NumPy boolean scalar is accepted; an integer such as ``0`` or
        ``1``, a string such as ``"true"``, ``None``, and a NumPy boolean array (even a 0-d
        or one-element one) are rejected.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            TypeError: The value is not a bool.

        """
        value = self._run_model(key).value
        if not _is_scalar_bool(value):
            raise TypeError(f"{self._describe('run', key)} must be a bool: {value!r}")
        return bool(value)

    def run_sweep(self, key: str) -> tuple[float, ...]:
        """Return the points of sweep run parameter ``key`` as finite floats.

        The sweep constructors are expanded without NumPy: ``np.linspace`` and
        ``np.logspace`` take ``(start, stop, num)`` and include ``stop``; ``np.arange`` and
        ``range`` take ``(start, stop, step)`` and exclude it. A ``list`` value is taken as
        explicit points. The points follow NumPy's formulas, so they match
        ``RunParameterModel.get_value()`` up to floating-point rounding.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            TypeError: The value is not a sequence, or a point or bound is not a number.
            ValueError: The ``value_type`` is not a sweep, a point or bound is a bool, not
                finite, or (for ``range``) not integral, the step is zero, or the sweep
                yields no points.

        """
        return tuple(float(point) for point in self._sweep_points(key))

    def run_int_sweep(self, key: str) -> tuple[int, ...]:
        """Return the points of sweep run parameter ``key`` as integers.

        Accepts the same sweeps as :meth:`run_sweep`; every point must be integral.

        Raises:
        ------
            KeyError: The task declares no run parameter ``key``.
            TypeError: As :meth:`run_sweep`.
            ValueError: As :meth:`run_sweep`, or a point is not integral.

        """
        description = self._describe("run", key)
        return tuple(_as_int(point, f"{description} point") for point in self._sweep_points(key))

    def _sweep_points(self, key: str) -> list[int | float]:
        model = self._run_model(key)
        return _sweep_points(model.value_type, model.value, self._describe("run", key))

    def input_int(self, key: str) -> int | None:
        """Return calibration input ``key`` as an integer, or ``None`` when it is missing.

        Raises:
        ------
            KeyError: The task declares no input parameter ``key``.
            ValueError: The value is a bool, not finite, or not integral.
            TypeError: The value is not a number.

        """
        value = self._input_model(key).value
        if value is None:
            return None
        return _as_int(value, self._describe("input", key))

    def input_float(self, key: str, *, unit: Unit | str | None = None) -> float | None:
        """Return calibration input ``key`` as a finite float, or ``None`` when it is missing.

        With ``unit``, a value stored in another frequency or time unit is converted to it.

        Raises:
        ------
            KeyError: The task declares no input parameter ``key``.
            ValueError: The value is a bool or not finite, or it cannot be converted to
                ``unit`` (no stored unit, an unknown unit, another unit family, or a result
                that overflows to infinity).
            TypeError: The value is not a number.

        """
        model = self._input_model(key)
        if model.value is None:
            return None
        description = self._describe("input", key)
        value = _as_float(model.value, description)
        if unit is None:
            return value
        return _convert_unit(value, model.unit, unit, description)

    def input_str(self, key: str) -> str | None:
        """Return calibration input ``key`` as a string, or ``None`` when it is missing.

        Raises:
        ------
            KeyError: The task declares no input parameter ``key``.
            TypeError: The value is not a string.

        """
        value: object = self._input_model(key).value
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError(f"{self._describe('input', key)} must be a string: {value!r}")
        return value

    def accept(
        self,
        *,
        outputs: Mapping[str, OutputValue]
        | Mapping[ParameterDef[Any], OutputValue]
        | Mapping[str | ParameterDef[Any], OutputValue]
        | None = None,
        figures: Sequence[FigureLike] = (),
        raw_data: Sequence[Any] = (),
        warnings: Sequence[TaskWarning] = (),
        quality_metrics: Mapping[str, float] | None = None,
    ) -> PostProcessResult:
        """Return an accepted result with ``outputs`` built from :attr:`output_spec`.

        Each output is a value or a ``(value, error)`` pair, keyed by its name or by its
        :class:`~qdash.plugin_sdk.ParameterDef` (``{params.t1: (t1, t1_error)}``). Fresh
        :class:`~qdash.plugin_sdk.OutputParameterModel` instances are built from the
        declarations, so :attr:`output_parameters` is never changed and one task instance
        can build a result per qid of a batch. Only the outputs given are returned;
        declared outputs left out are not stored.

        Raises:
        ------
            ValueError: An output is not declared in ``output_spec`` or is given twice (by
                name and by definition), a value or error is a bool or not finite, or a
                quality metric is invalid.
            TypeError: An output key is neither a name nor a ``ParameterDef``.

        """
        given = _output_values(outputs)
        declared = type(self).output_spec
        unknown = sorted(set(given) - set(declared))
        if unknown:
            raise ValueError(
                f"{self.name or type(self).__name__} does not declare output "
                f"{', '.join(repr(name) for name in unknown)}; declared: {sorted(declared)}"
            )
        built: dict[str, OutputParameterModel] = {}
        for name, item in given.items():
            if isinstance(item, tuple) and len(item) != 2:
                raise ValueError(f"Output {name!r} must be a value or a (value, error) pair")
            value, error = item if isinstance(item, tuple) else (item, None)
            baseline = declared[name].create_model().model_dump()
            built[name] = OutputParameterModel.model_validate(
                {**baseline, "value": value, "error": error}
            )
        return PostProcessResult(
            output_parameters=built,
            figures=list(figures),
            raw_data=list(raw_data),
            warnings=list(warnings),
            quality_metrics=dict(quality_metrics or {}),
        )

    def reject(
        self,
        reason: str,
        *,
        figures: Sequence[FigureLike] = (),
        raw_data: Sequence[Any] = (),
        warnings: Sequence[TaskWarning] = (),
        quality_metrics: Mapping[str, float] | None = None,
    ) -> PostProcessResult:
        """Return a rejected result: QDash saves its figures, raw data, and metrics only.

        Raises:
        ------
            ValueError: ``reason`` is empty, or a quality metric is invalid.

        """
        if not reason:
            raise ValueError("A rejected result needs a reason")
        return PostProcessResult(
            output_parameters={},
            figures=list(figures),
            raw_data=list(raw_data),
            validation_error=reason,
            warnings=list(warnings),
            quality_metrics=dict(quality_metrics or {}),
        )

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


class TaskInputs:
    """Read a task's calibration inputs by parameter definition, typed by the definition.

    ``task.inputs[params.t1]`` finds the ``input_spec`` entry that reads ``params.t1``: the
    one whose parameter name (``parameter_name``, else its key) is the definition's name and
    whose ``qid_role`` matches. A bare ``ParameterDef`` matches ``qid_role="self"``; a
    ``ParameterRef`` such as ``params.t1.role("control")`` matches its role. The value is
    read from the task's ``input_parameters`` on every access, never cached, so a batch
    that swaps ``input_parameters`` per qid reads each qid's own values. An input that
    ``input_spec`` declares is missing when its value is ``None`` or ``input_parameters`` has
    no entry for it, as after a re-execution snapshot recorded before it was declared. A value
    is decoded with the input's ``value_type``: ``"int"`` reads as ``int``, any other as a
    finite ``float``.
    """

    __slots__ = ("_task",)

    def __init__(self, task: BaseTask) -> None:
        """Bind the view to ``task``; use :attr:`BaseTask.inputs` instead."""
        self._task = task

    def __getitem__(self, key: ParameterDef[_V] | ParameterRef[_V]) -> _V:
        """Return the input ``key`` names; it must be resolved.

        Raises:
            KeyError: ``input_spec`` declares no input for ``key``.
            ValueError: Several inputs match ``key``, the input is missing, or it is a bool,
                not finite, or (for an ``"int"`` input) not integral.
            TypeError: ``key`` is not a definition, or the value is not a number.
        """
        name = self._resolve(key)
        model = self._task.input_parameters.get(name)
        description = self._task._describe("input", name)
        if model is None or model.value is None:
            raise ValueError(f"{description} is missing")
        return cast("_V", _decode_input(model.value, model.value_type, description))

    def get(
        self, key: ParameterDef[_V] | ParameterRef[_V], *, unit: Unit | str | None = None
    ) -> _V | None:
        """Return the input ``key`` names, or ``None`` when it is missing.

        With ``unit``, a float input stored in another frequency or time unit is converted
        to it, as :meth:`BaseTask.input_float` does. An ``"int"`` input is never converted.

        Raises:
            KeyError: ``input_spec`` declares no input for ``key``.
            ValueError: Several inputs match ``key``; the value is a bool, not finite, or
                (for an ``"int"`` input) not integral; or it cannot be converted to ``unit``
                (no stored unit, an unknown unit, another unit family, an ``"int"`` input, or
                a result that overflows to infinity).
            TypeError: ``key`` is not a definition, or the value is not a number.
        """
        name = self._resolve(key)
        model = self._task.input_parameters.get(name)
        if model is None or model.value is None:
            return None
        description = self._task._describe("input", name)
        value = _decode_input(model.value, model.value_type, description)
        if unit is None:
            return cast("_V", value)
        if model.value_type == "int":
            raise ValueError(f"{description} is an integer and is not converted to a unit")
        return cast("_V", _convert_unit(float(value), model.unit, unit, description))

    def _resolve(self, key: ParameterDef[Any] | ParameterRef[Any]) -> str:
        """Return the ``input_spec`` key that reads ``key``."""
        if isinstance(key, ParameterDef):
            definition, role = key, "self"
        elif isinstance(key, ParameterRef):
            definition, role = key.parameter, key.qid_role or "self"
        else:
            raise TypeError(f"Inputs are read by ParameterDef or ParameterRef, not {key!r}")
        task = self._task
        matches = [
            spec_key
            for spec_key, spec in task.input_spec.items()
            if (spec.parameter_name or spec_key) == definition.name
            and (spec.qid_role or "self") == role
        ]
        owner = task.name or type(task).__name__
        if not matches:
            raise KeyError(
                f"{owner} declares no input for parameter {definition.name!r} "
                f"with qid_role {role!r}"
            )
        if len(matches) > 1:
            raise ValueError(
                f"{owner} declares parameter {definition.name!r} with qid_role {role!r} as "
                f"several inputs ({', '.join(repr(match) for match in matches)}); read one "
                "by its key with input_float or input_int"
            )
        return matches[0]


def _decode_input(value: object, value_type: str, description: str) -> int | float:
    if value_type == "int":
        return _as_int(value, description)
    return _as_float(value, description)


def _output_values(
    outputs: Mapping[str, OutputValue]
    | Mapping[ParameterDef[Any], OutputValue]
    | Mapping[str | ParameterDef[Any], OutputValue]
    | None,
) -> dict[str, OutputValue]:
    """Return ``outputs`` keyed by name, a ``ParameterDef`` key replaced by its name."""
    given: dict[str, OutputValue] = {}
    for key, item in (outputs or {}).items():
        if isinstance(key, ParameterDef):
            name = key.name
        elif isinstance(key, str):
            name = key
        else:
            raise TypeError(f"An output is keyed by its name or ParameterDef, not {key!r}")
        if name in given:
            raise ValueError(f"Output {name!r} is given more than once")
        given[name] = item
    return given


_RunDeclaration = RunParam[Any] | _RunParamsBinder[Any]


def _declared_run_specs(value: object) -> dict[str, RunParameterSpec] | None:
    """Return the run parameters a class attribute declares, or ``None`` for another kind."""
    if isinstance(value, RunParam):
        return {value.key: value.spec}
    if isinstance(value, _RunParamsBinder):
        return value.specs()
    return None


def _describe_declaration(value: _RunDeclaration) -> str:
    if isinstance(value, RunParam):
        return f"run parameter {value.key!r}"
    return f"run parameters of {value.params.__qualname__}"


def _merge_run_params(cls: type[BaseTask]) -> None:
    """Merge the run parameters ``cls`` and its bases declare as attributes into ``run_spec``.

    The attributes are ``RunParam`` descriptors and ``TaskRunParams.bind()`` binders; a
    binder declares every field of its ``TaskRunParams`` class, in field order. A class
    without any keeps its ``run_spec`` untouched. Otherwise ``cls.run_spec`` becomes a new
    dict and no base class's dict is changed. When the class declares ``run_spec`` itself,
    the dict holds the inherited declarations, then the class's own declarations and
    ``run_spec`` entries in the order the class body writes them. Otherwise it holds the
    inherited ``run_spec`` without the entries an inherited declaration contributed,
    followed by the specs of every declaration in effect, base classes first. A subclass
    replaces an inherited declaration by assigning another to the same attribute.

    Raises:
        TypeError: A declaration replaces another kind of attribute of a base class, or
            another kind of attribute replaces an inherited declaration, two run
            parameters (of declarations, or of a declaration and an entry of the
            ``run_spec`` the class itself declares) use the same name, a ``run_param`` or
            positional ``sweep_param`` call is a task attribute instead of a
            ``TaskRunParams`` field, or a ``TaskRunParams`` class of the task is not bound.
    """
    for attribute, value in vars(cls).items():
        if isinstance(value, _RunField):
            raise TypeError(
                f"{cls.__name__}.{attribute}: {value!r} declares a field of a TaskRunParams "
                "class; declare it there and bind the class with run_params = RunParams.bind()"
            )
    effective: dict[str, tuple[_RunDeclaration, dict[str, RunParameterSpec]]] = {}
    contributed: set[str] = set()
    plain: set[str] = set()
    for klass in reversed(cls.__mro__):
        for attribute, value in vars(klass).items():
            specs = _declared_run_specs(value)
            if specs is not None:
                declaration = cast("_RunDeclaration", value)
                if attribute in plain:
                    rename = "pass name=" if isinstance(value, RunParam) else "pass key="
                    raise TypeError(
                        f"{cls.__name__}.{attribute}: {_describe_declaration(declaration)} "
                        f"replaces an attribute of a base class; rename the attribute and "
                        f"{rename} to keep the run parameter name"
                    )
                effective[attribute] = (declaration, specs)
                contributed.update(specs)
            elif attribute in effective:
                inherited, _ = effective[attribute]
                kind = "a RunParam" if isinstance(inherited, RunParam) else "a TaskRunParams binder"
                raise TypeError(
                    f"{klass.__name__}.{attribute} replaces "
                    f"{_describe_declaration(inherited)} inherited as {kind}"
                )
            else:
                plain.add(attribute)
    _check_bound_run_params(cls, effective)
    if not effective:
        return
    declared_specs: dict[str, RunParameterSpec] = {}
    for attribute, (_, specs) in effective.items():
        for key, spec in specs.items():
            if key in declared_specs:
                raise TypeError(
                    f"{cls.__name__}.{attribute} declares run parameter {key!r}, "
                    "which another RunParam attribute already declares"
                )
            declared_specs[key] = spec
    own = vars(cls)
    declared = own.get("run_spec")
    if declared is None:
        base = {key: spec for key, spec in cls.run_spec.items() if key not in contributed}
        cls.run_spec = {**base, **declared_specs}
        return
    duplicated = sorted(set(declared) & set(declared_specs))
    if duplicated:
        raise TypeError(
            f"{cls.__name__} declares run parameter "
            f"{', '.join(repr(key) for key in duplicated)} in both run_spec and a RunParam"
        )
    # Inherited declarations first, then the class's own declarations in the order written.
    merged = {
        key: spec
        for attribute, (declaration, specs) in effective.items()
        if own.get(attribute) is not declaration
        for key, spec in specs.items()
    }
    for attribute, value in own.items():
        if attribute == "run_spec":
            merged.update(declared)
        elif attribute in effective and effective[attribute][0] is value:
            merged.update(effective[attribute][1])
    cls.run_spec = merged


def _check_bound_run_params(
    cls: type[BaseTask],
    effective: Mapping[str, tuple[_RunDeclaration, dict[str, RunParameterSpec]]],
) -> None:
    """Refuse a ``TaskRunParams`` class in ``cls``'s body that no binder in effect binds.

    Raises:
        TypeError: The class declares one, but no binder binds it or a subclass of it.
    """
    bound = [
        declaration.params
        for declaration, _ in effective.values()
        if isinstance(declaration, _RunParamsBinder)
    ]
    for attribute, value in vars(cls).items():
        if (
            isinstance(value, type)
            and issubclass(value, TaskRunParams)
            and not any(issubclass(params, value) for params in bound)
        ):
            raise TypeError(
                f"{cls.__name__}.{attribute} is not bound; add "
                f"run_params = {attribute}.bind() to the task"
            )
