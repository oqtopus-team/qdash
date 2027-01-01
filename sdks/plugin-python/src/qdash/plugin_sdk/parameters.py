"""Task parameter declarations and the runtime parameter models tasks fill in.

A task class declares ``input_spec``, ``run_spec`` and ``output_spec`` with the specs
here; :class:`~qdash.plugin_sdk.task.BaseTask` turns each declaration into its runtime
model when the task is created. The QDash task catalog reads the declarations
statically, so keep them literal.
"""

import math
import numbers
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from qdash.plugin_sdk.units import Unit, UnitLabel

__all__ = [
    "SWEEP_OVERRIDE_VALUE_TYPES",
    "SWEEP_VALUE_TYPES",
    "InputParameterModel",
    "InputParameterSpec",
    "OutputParameterModel",
    "OutputParameterSpec",
    "ParameterModel",
    "ParameterSpec",
    "RunParameterModel",
    "RunParameterSpec",
    "TaskDocumentation",
    "TaskType",
    "TaskTypes",
    "TaskWarning",
    "compatible_value_type",
    "is_sweep_value_type",
]

# Task type definitions
TaskType = Literal["qubit", "coupling", "global", "system", "mux"]


class TaskTypes:
    """Constants for task types."""

    QUBIT: Final[TaskType] = "qubit"
    COUPLING: Final[TaskType] = "coupling"
    GLOBAL: Final[TaskType] = "global"
    SYSTEM: Final[TaskType] = "system"
    MUX: Final[TaskType] = "mux"


SWEEP_VALUE_TYPES = frozenset({"np.linspace", "np.logspace", "np.arange", "range"})
# A run parameter declared with a sweep constructor accepts any constructor, or
# explicit values, because the experiment only consumes the generated points.
SWEEP_OVERRIDE_VALUE_TYPES = SWEEP_VALUE_TYPES | {"list"}


def is_sweep_value_type(value_type: object) -> bool:
    """Return whether ``value_type`` declares a generated range."""
    return value_type in SWEEP_VALUE_TYPES


def compatible_value_type(declared: object, requested: object) -> bool:
    """Return whether a value of ``requested`` type may set a parameter declared as ``declared``.

    A sweep parameter takes any sweep constructor or explicit ``list`` values. A
    scalar parameter never takes a sweep, and a sweep parameter never takes a
    scalar. Two scalar types are compatible: the task converts the value with the
    declared type.
    """
    if requested is None or requested == declared:
        return True
    if declared in SWEEP_VALUE_TYPES:
        return requested in SWEEP_OVERRIDE_VALUE_TYPES
    return requested not in SWEEP_OVERRIDE_VALUE_TYPES


class TaskDocumentation(BaseModel):
    """Human-readable guidance a task class declares about itself.

    A task class sets ``documentation: ClassVar[TaskDocumentation]`` to a literal
    ``TaskDocumentation(...)`` call. The task catalog reads that call statically,
    so every field must be a string literal, or a list or tuple of string
    literals for ``prerequisites``.

    ``prerequisites`` explains to readers what the task expects; it is not
    enforced. The task's ``input_spec`` remains the only declaration that decides
    which calibration values must exist before the task runs.

    ``evaluation_guidance`` tells an AI triage or diagnosis how to judge the
    task's results and figures; the triage opening lists it for each flagged
    task that declares one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str = Field(
        min_length=1,
        description="What the task measures or produces, in one or two sentences.",
    )
    when_to_use: str = Field(
        default="",
        description="The situation in which an operator or agent should run the task.",
    )
    prerequisites: tuple[str, ...] = Field(
        default=(),
        description=(
            "Calibration state the task expects, explained for readers. Not enforced; "
            "input parameter metadata carries the enforced requirements."
        ),
    )
    evaluation_guidance: str = Field(
        default="",
        description=(
            "How an AI triage or diagnosis should evaluate the task's results and figures, "
            "for example which figure indices to pass to qcal_evaluate and in which order."
        ),
    )


class ParameterSpec(BaseModel):
    """Common metadata declared for a task parameter.

    ``unit`` is a :class:`~qdash.plugin_sdk.units.Unit` or a custom unit label such as
    ``"mV"``; see :func:`~qdash.plugin_sdk.units.normalize_unit_label`.
    """

    unit: UnitLabel = Unit.none
    value_type: str = "float"
    description: str = ""
    ui_group: str = ""
    ui_group_collapsed: bool = False


class RunParameterModel(BaseModel):
    """Run parameter class for experiment configuration (e.g., shots, ranges).

    This was previously named InputParameterModel. It handles experiment settings
    that are passed to measurement functions, NOT calibration parameters.
    """

    unit: str = ""
    value_type: str = "float"
    value: tuple[int | float, ...] | list[int | float] | bool | int | float | str | None = None
    description: str = ""

    def get_value(self) -> Any:
        """Get the actual value based on value_type.

        Returns
        -------
            The converted value based on value_type

        """
        if self.value_type == "np.linspace":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 3:
                raise ValueError(
                    f"np.linspace requires a tuple/list of (start, stop, num), got {self.value!r}"
                )
            # numpy is imported only for sweeps so the SDK imports without it.
            import numpy as np

            start, stop, num = self.value
            return np.linspace(float(start), float(stop), int(num))
        if self.value_type == "np.logspace":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 3:
                raise ValueError(
                    f"np.logspace requires a tuple/list of (start, stop, num), got {self.value!r}"
                )
            import numpy as np

            start, stop, num = self.value
            return np.logspace(float(start), float(stop), int(num))
        if self.value_type == "np.arange":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 3:
                raise ValueError(
                    f"np.arange requires a tuple/list of (start, stop, step), got {self.value!r}"
                )
            import numpy as np

            start, stop, step = self.value
            return np.arange(float(start), float(stop), float(step))
        if self.value_type == "range":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 3:
                raise ValueError(
                    f"range requires a tuple/list of (start, stop, step), got {self.value!r}"
                )
            start, stop, step = self.value
            return range(int(start), int(stop), int(step))
        if self.value_type == "int":
            if isinstance(self.value, str) and "*" in self.value:
                # Handle expressions like "150 * 1024"
                parts = [int(p.strip()) for p in self.value.split("*")]
                result = 1
                for p in parts:
                    result *= p
                return result
            if self.value is None:
                raise ValueError("Cannot convert None to int")
            if isinstance(self.value, (tuple, list)):
                raise ValueError("Cannot convert tuple/list to int")
            return int(self.value)
        if self.value_type == "float":
            if self.value is None:
                raise ValueError("Cannot convert None to float")
            if isinstance(self.value, (tuple, list)):
                raise ValueError("Cannot convert tuple/list to float")
            return float(self.value)
        if self.value_type == "str":
            return str(self.value)
        if self.value_type == "list":
            if not isinstance(self.value, (list, tuple)):
                raise ValueError("Cannot convert non-iterable to list")
            return list(self.value)
        return self.value


class RunParameterSpec(ParameterSpec):
    """Class-level declaration for experiment run configuration."""

    default: tuple[int | float, ...] | list[int | float] | bool | int | float | str | None = None

    def create_model(self) -> RunParameterModel:
        """Create an independent runtime model from this declaration."""
        return RunParameterModel(
            unit=self.unit,
            value_type=self.value_type,
            value=deepcopy(self.default),
            description=self.description,
        )


class InputParameterSpec(ParameterSpec):
    """Declaration describing how a task calibration input is resolved.

    ``invalidates_outputs`` is whether the task's stored outputs become invalid once this
    input is calibrated to another value. Set it to ``False`` only for an input the outputs
    remain usable without measuring again, such as the amplitude of a probe drive: the input
    is then recorded as provenance alone. It must be valid all the same when the task runs.
    """

    resolution: Literal[
        "database_required",
        "database_optional",
        "database_or_default",
        "default_only",
    ]
    user_override: Literal["allowed", "forbidden"]
    default: float | int | None
    parameter_name: str = ""
    parameter_aliases: tuple[str, ...] = ()
    fallback_parameter_names: tuple[str, ...] = ()
    qid_role: Literal["self", "control", "target", "coupling"] = "self"
    greater_than: float | None = None
    less_than: float | None = None
    greater_than_or_equal: float | None = None
    less_than_or_equal: float | None = None
    invalidates_outputs: bool = True

    @classmethod
    def required_database(
        cls,
        *,
        user_override: Literal["allowed", "forbidden"] = "allowed",
        **metadata: Any,
    ) -> Self:
        """Declare a calibration input that must exist in the database."""
        return cls(
            resolution="database_required",
            user_override=user_override,
            default=None,
            **metadata,
        )

    @classmethod
    def database_or_default(
        cls,
        *,
        default: float | int,
        user_override: Literal["allowed", "forbidden"] = "allowed",
        **metadata: Any,
    ) -> Self:
        """Declare a database input with an explicit missing-value fallback."""
        return cls(
            resolution="database_or_default",
            user_override=user_override,
            default=default,
            **metadata,
        )

    @classmethod
    def database_optional(
        cls,
        *,
        user_override: Literal["allowed", "forbidden"] = "allowed",
        **metadata: Any,
    ) -> Self:
        """Declare a calibration input that remains ``None`` when absent from the database."""
        return cls(
            resolution="database_optional",
            user_override=user_override,
            default=None,
            **metadata,
        )

    @classmethod
    def default_only(
        cls,
        *,
        default: float | int,
        user_override: Literal["allowed", "forbidden"] = "allowed",
        **metadata: Any,
    ) -> Self:
        """Declare an input that never reads calibration state."""
        return cls(
            resolution="default_only",
            user_override=user_override,
            default=default,
            **metadata,
        )

    @model_validator(mode="after")
    def validate_resolution_default(self) -> "InputParameterSpec":
        """Reject contradictory resolution and default declarations."""
        if self.resolution in {"database_required", "database_optional"}:
            if self.default is not None:
                raise ValueError(f"{self.resolution} must not declare a default")
        elif self.default is None:
            raise ValueError(f"{self.resolution} requires a default")
        lower_bounds = [(self.greater_than, False), (self.greater_than_or_equal, True)]
        upper_bounds = [(self.less_than, False), (self.less_than_or_equal, True)]
        for lower, lower_inclusive in lower_bounds:
            for upper, upper_inclusive in upper_bounds:
                if lower is None or upper is None:
                    continue
                if lower > upper or (lower == upper and not (lower_inclusive and upper_inclusive)):
                    raise ValueError("Numeric bounds must define a non-empty interval")
        return self

    def coerce_override(self, name: str, value: Any) -> Any:
        """Return a user override converted to ``value_type`` after the policy check."""
        if self.user_override == "forbidden":
            raise ValueError(f"Input parameter '{name}' does not allow user overrides")
        try:
            if self.value_type in ("float", "int"):
                return _coerce_declared_number(value, self.value_type)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"Input parameter {name!r} must be a valid {self.value_type}, got {value!r}"
            ) from exc
        return value

    def validate_effective_value(self, name: str, value: Any) -> None:
        """Validate a resolved value without changing it or applying a fallback.

        Every value must satisfy the ``ParameterModel`` invariants, bounds or not: a bool,
        a NaN or infinite number, or a string that parses to one is refused, so a value
        changed after its model was validated cannot reach the run.
        """
        if value is None:
            if self.resolution == "database_optional":
                return
            raise ValueError(f"Input parameter '{name}' was not resolved")
        problem = _measurement_problem(value)
        if problem is not None:
            raise ValueError(f"Input parameter '{name}' is invalid ({problem}), got {value!r}")
        if all(
            bound is None
            for bound in (
                self.greater_than,
                self.less_than,
                self.greater_than_or_equal,
                self.less_than_or_equal,
            )
        ):
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Input parameter '{name}' must be numeric, got {value!r}")  # noqa: TRY004 - invalid input value; callers expect ValueError
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError(f"Input parameter '{name}' must be finite, got {value!r}")
        if self.greater_than is not None and numeric <= self.greater_than:
            raise ValueError(
                f"Input parameter '{name}' must be greater than {self.greater_than}, got {value!r}"
            )
        if self.less_than is not None and numeric >= self.less_than:
            raise ValueError(
                f"Input parameter '{name}' must be less than {self.less_than}, got {value!r}"
            )

        if self.greater_than_or_equal is not None and numeric < self.greater_than_or_equal:
            raise ValueError(
                f"Input parameter '{name}' must be greater than or equal to "
                f"{self.greater_than_or_equal}, got {value!r}"
            )
        if self.less_than_or_equal is not None and numeric > self.less_than_or_equal:
            raise ValueError(
                f"Input parameter '{name}' must be less than or equal to "
                f"{self.less_than_or_equal}, got {value!r}"
            )

    def create_model(self) -> "InputParameterModel":
        """Create an independent runtime model from this declaration."""
        return InputParameterModel(
            parameter_name=self.parameter_name,
            qid_role=self.qid_role,
            value=self.default,
            value_type=self.value_type,
            unit=self.unit,
            description=self.description,
            ui_group=self.ui_group,
            ui_group_collapsed=self.ui_group_collapsed,
        )


def _is_bool_like(value: object) -> bool:
    """Whether ``value`` is a Python bool or a NumPy boolean scalar or array.

    A NumPy bool is not a ``bool`` subclass, so its boolean dtype identifies it; NumPy is never
    imported for the check.
    """
    if isinstance(value, bool):
        return True
    kind: object = getattr(getattr(value, "dtype", None), "kind", None)
    return kind == "b"


# Most decimal digits an integer string may have; the same default limit CPython puts on
# int() string conversion, so a value such as "1e1000000" cannot exhaust memory.
_MAX_INTEGER_DIGITS: Final = 4300


def _parse_integer_text(text: str) -> int:
    """Return the integer a decimal string names exactly, such as ``"153600.0"``.

    The string is read as a ``Decimal``, not a float, so ``"9007199254740993.0"`` stays
    exact and ``"2.0000000000000001"`` is refused rather than rounded to ``2``.

    Raises:
        ValueError: ``text`` is not a number, is not finite, is not integral, or has more
            than ``_MAX_INTEGER_DIGITS`` digits.
    """
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{text!r} is not a number") from exc
    if not number.is_finite():
        raise ValueError(f"{text!r} is not a finite number")
    if number.adjusted() >= _MAX_INTEGER_DIGITS:
        raise ValueError(f"{text!r} has more than {_MAX_INTEGER_DIGITS} digits")
    if number != number.to_integral_value():
        raise ValueError(f"{text!r} is not an integer")
    return int(number)


def _coerce_declared_number(value: object, value_type: str) -> int | float:
    """Return ``value`` as the ``int`` or ``float`` a declaration's ``value_type`` names.

    Unlike ``int()`` and ``float()``, a bool (Python or NumPy) is refused rather than read as
    ``1`` or ``0``, and an ``int`` target refuses a non-integral number (``10.7``,
    ``"2.9"``) rather than truncating it. An integral float or numeric string, such as
    ``153600.0`` or ``"153600.0"``, is still accepted for an ``int`` target.

    Raises:
        ValueError: ``value`` is a bool, a non-numeric string, or not integral for ``int``.
        TypeError: ``value`` is neither a number nor a string.
    """
    if _is_bool_like(value):
        raise ValueError(f"a bool is not a {value_type}: {value!r}")
    if isinstance(value, str):
        text = value.strip()
        if value_type == "float":
            return float(text)
        return _parse_integer_text(text)
    if value_type == "float":
        return float(cast("Any", value))
    if isinstance(value, numbers.Integral):
        return int(value)
    number = float(cast("Any", value))
    if not number.is_integer():
        raise ValueError(f"{value!r} is not an integer")
    return int(number)


_NON_FINITE_MEASUREMENT = "Parameter measurement must be finite; use None for a missing measurement"


def _measurement_problem(value: object) -> str | None:
    """Why ``value`` cannot be a measured ``value`` or ``error``, or ``None`` when it can.

    ``None`` (missing), finite numbers, and strings that are not numbers at all pass; Pydantic
    rejects a non-numeric string on its own. A bool, a NaN or infinite number (including a
    ``Decimal``), and a string that parses to one, such as ``"NaN"``, ``"-Infinity"``, or
    ``"1e9999"``, do not.
    """
    if _is_bool_like(value):
        return "Parameter measurement must be a number, not a bool"
    if isinstance(value, numbers.Integral):
        # Every integer is finite, even one too large to convert to a float.
        return None
    if isinstance(value, Decimal):
        # Decimal is not a numbers.Real; float() would turn Decimal("1e9999") into inf.
        return (
            None if value.is_finite() and math.isfinite(float(value)) else _NON_FINITE_MEASUREMENT
        )
    number: float | None = None
    if isinstance(value, numbers.Real | str):
        try:
            number = float(value)
        except OverflowError:
            number = math.inf
        except ValueError:
            number = None
    if number is not None and not math.isfinite(number):
        return _NON_FINITE_MEASUREMENT
    return None


class ParameterModel(BaseModel):
    """Common persisted metadata for resolved calibration parameters.

    Attributes
    ----------
        parameter_name: The actual DB parameter name. If empty, the dict key is used.
        source: Explicit source for dependency resolution. ``"database"`` declares
            that the value must be loaded from calibration state.
        required: Whether resolution must fail when the declared source has no value.
        qid_role: The qid role for 2-qubit tasks. One of:
            - "" or "self": Use task's qid as-is (default, for 1-qubit tasks)
            - "control": Use control qubit's qid (for 2-qubit tasks)
            - "target": Use target qubit's qid (for 2-qubit tasks)
            - "coupling": Use coupling qid as-is (for 2-qubit tasks)
        value: The parameter value.
        value_type: The type of the value (default: "float").
        error: The error/uncertainty of the value; None when not reported, distinct from
            a measured zero.
        unit: The unit of measurement.
        description: Description of the parameter.
        calibrated_at: When the calibration was performed.
        execution_id: The execution that produced this value.
        task_id: The task that produced this value.

    """

    parameter_name: str = ""
    qid_role: str = ""
    source: Literal["database"] | None = None
    required: bool = False
    value: float | int | None = 0
    value_type: str = "float"
    error: float | None = None
    unit: str = ""
    description: str = ""
    calibrated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="The time when the calibration was performed",
    )
    execution_id: str = ""
    task_id: str = ""

    # Rejects NaN and infinities, including strings such as "inf" or "1e9999" that parse to
    # them, after coercion as well as before.
    model_config = ConfigDict(allow_inf_nan=False)

    @field_validator("value", "error", mode="before")
    @classmethod
    def reject_non_finite_measurement(cls, v: object) -> object:
        """Reject bools, NaN, and infinities, so an invalid result is never a measurement.

        ``0`` and ``0.0`` are valid measurements and ``None`` means missing; NaN used to be
        coerced to ``0``, which made a failed fit look like a measured zero, and ``True``
        would become ``1``. A finite numeric string such as ``"5.25"`` is still converted.

        Raises:
            ValueError: ``v`` is a bool, a non-finite real number, or a string that parses
                to one.
        """
        problem = _measurement_problem(v)
        if problem is not None:
            raise ValueError(problem)
        return v

    @field_validator("value", "error", mode="after")
    @classmethod
    def require_finite_measurement(cls, v: float | None) -> float | None:
        """Re-check the converted value, so no input path stores a non-finite number.

        Raises:
            ValueError: The converted value is not finite.
        """
        if isinstance(v, float) and not math.isfinite(v):
            msg = "Parameter measurement must be finite; use None for a missing measurement"
            raise ValueError(msg)
        return v


class InputParameterModel(ParameterModel):
    """Resolved input parameter used by one task instance."""

    ui_group: str = ""
    ui_group_collapsed: bool = False


class OutputParameterModel(ParameterModel):
    """Output parameter produced by one task instance."""


class OutputParameterSpec(ParameterSpec):
    """Class-level declaration for a calibration output."""

    default: float | int | None = 0
    qid_role: str = ""
    publish_targets: tuple[str, ...] = ()

    def create_model(self) -> OutputParameterModel:
        """Create an independent runtime model from this declaration."""
        return OutputParameterModel(
            qid_role=self.qid_role,
            value=self.default,
            value_type=self.value_type,
            unit=self.unit,
            description=self.description,
        )


class TaskWarning(BaseModel):
    """A borderline quality signal a task reports on a result it still accepts.

    A task rejects a result with a validation error, which fails it. A warning leaves the
    task completed and records why its result deserves a closer look, for example a weak
    peak or a fit pinned at the edge of its search range.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(
        min_length=1,
        description="Short snake_case identifier the task owns, e.g. low_quality_level",
    )
    message: str = Field(min_length=1, description="Concise human-readable explanation")
