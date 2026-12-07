"""Constants, identifiers, units, errors and parameters of the ``qdash_metrics`` SDK."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast

import pint

from qdash.common.units import pint_unit_name

if TYPE_CHECKING:
    from qdash.api.metric_runtime import types as rt

units: Any = pint.UnitRegistry()
"""Shared pint unit registry; use ``units.us`` or ``Quantity(value, unit)``."""
units.define("arbitrary_unit = [arbitrary] = au")
Quantity = units.Quantity
"""Quantity class bound to :data:`units`."""

BrokerFunction = Callable[[str, dict[str, str]], Any]
"""``broker(op, args)`` returns the answer data or raises :class:`BrokerError`."""

MetricTarget = Literal["qubit", "pair"]
MetricResultKind = Literal["scalar", "series"]
ALLOWED_HOPS = frozenset({1, 2})

MAX_SERIES_TARGETS = 16
"""Most qubits or directed pairs one series evaluation may select."""
MAX_SERIES_POINTS = 1024
"""Most points one series may hold; 400 daily bins fit with room to spare."""
MAX_TOTAL_SERIES_POINTS = 8192
"""Most points of all selected targets together: 16 targets of 400 daily bins fit, and the
largest response stays about half of the worker's 8 MiB output bound."""
MAX_SERIES_RESULT_BYTES = 6 * 1024 * 1024
"""Most bytes the cells of one series evaluation may take as protocol JSON, every field
included (points, labels, assessment, references, messages). The worker escapes non-ASCII
text, so a character costs 6 bytes (``\\uXXXX``) or 12 (an emoji's surrogate pair); the
remaining 2 MiB of the 8 MiB output bound is left for the log, metadata and data requests."""
MAX_SERIES_PERIOD_DAYS = 400
"""Longest period a series metric is evaluated over; the data broker's history span cap.
A longer period is refused before the metric runs instead of charting the clamped-away bins
as gaps."""
SERIES_STATUSES = ("ok", "no_data", "insufficient")
"""``ok`` carries a value; ``no_data`` and ``insufficient`` are gaps."""
TIME_BIN_UNITS = ("day", "week")

SCRIPT_FILENAME = "script:metric_script.py"
"""Filename given to compiled scripts; diagnostics look for frames with this prefix."""

ParameterValue = float | int | str | bool
"""A validated :class:`Parameter` value."""


class MissingData(ValueError):
    """A measured value required by a metric is not available in the period.

    Raising it marks the cell as missing. Return ``None`` instead to leave a target
    deliberately unevaluated.
    """


class BrokerError(RuntimeError):
    """The data broker refused or failed a request (for example a cap was exceeded)."""


def timestamp(value: str | datetime) -> datetime:
    """Parse an ISO 8601 string or datetime with a timezone and return it in UTC.

    Raises:
        ValueError: If the value has no timezone or cannot be parsed.
    """
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime):
        raise ValueError(f"Invalid timestamp: {value!r}")  # noqa: TRY004 - documented SDK contract raises ValueError
    if parsed.tzinfo is None:
        raise ValueError("Timestamps must include a timezone")
    return parsed.astimezone(UTC)


def qid(value: str | int) -> str:
    """Normalize a qubit ID such as ``"Q05"``, ``"05"`` or ``5`` to ``"5"``.

    Raises:
        ValueError: If the value is not a qubit ID.
    """
    if isinstance(value, bool):
        raise ValueError(f"Invalid qubit ID: {value}")  # noqa: TRY004 - documented SDK contract raises ValueError
    text = str(value).strip().removeprefix("Q")
    if not text.isdecimal():
        raise ValueError(f"Invalid qubit ID: {value}")
    return str(int(text))


unit_name = pint_unit_name
"""Normalize QDash unit labels to pint names (``%`` → ``percent``, ``μs`` → ``us``)."""


@dataclass(frozen=True)
class QubitPair:
    """A directed qubit pair passed to pair metrics.

    Attributes:
        source: Normalized ID of the first (control) qubit.
        target: Normalized ID of the second (target) qubit.
        hops: Coupling-graph distance, 1 or 2.

    The reverse direction is a separate pair and a separate evaluation.
    """

    source: str
    target: str
    hops: int


def coupling_id(value: str | QubitPair) -> str:
    """Normalize a directed coupling ID (``"Q00-Q01"`` → ``"0-1"``)."""
    if isinstance(value, QubitPair):
        return f"{qid(value.source)}-{qid(value.target)}"
    if not isinstance(value, str):
        raise ValueError(f"Invalid coupling ID: {value!r}")  # noqa: TRY004 - documented SDK contract raises ValueError
    ends = value.split("-")
    if len(ends) != 2:
        raise ValueError(f"Invalid coupling ID: {value!r}; use 'source-target'")
    return f"{qid(ends[0])}-{qid(ends[1])}"


def color(value: str) -> str:
    """Validate a ``#RGB`` or ``#RRGGBB`` color and return it as ``#RRGGBB``."""
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?", value):
        raise ValueError("Colors must be #RGB or #RRGGBB")
    return "#" + "".join(c * 2 for c in value[1:]) if len(value) == 4 else value


@dataclass(frozen=True)
class Parameter:
    """An input of a metric that each dashboard panel can adjust.

    Attributes:
        default: Required default: an int, float, bool, or a string from ``choices``.
        label: Input label.
        min: Inclusive numeric lower bound, or ``None``.
        max: Inclusive numeric upper bound, or ``None``.
        step: Positive input step; values are not rounded to it.
        unit: Unit label shown next to the input; values are not converted.
        choices: Allowed strings; requires a default from the list.

    Raises:
        ValueError: If the default, bounds, step or choices are invalid.
    """

    default: ParameterValue
    label: str = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    choices: tuple[str, ...] | list[str] | None = None

    def __post_init__(self) -> None:
        if self.choices is not None:
            object.__setattr__(self, "choices", values := tuple(self.choices))
            if not values or any(not isinstance(v, str) for v in cast("Iterable[object]", values)):
                raise ValueError("Choices must contain strings")
        for bound in (self.min, self.max, self.step):
            if bound is not None and (
                isinstance(bound, bool)
                or not isinstance(bound, (int, float))
                or not math.isfinite(bound)
            ):
                raise ValueError("Parameter bounds must be finite numbers")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("Parameter minimum exceeds maximum")
        if self.step is not None and self.step <= 0:
            raise ValueError("Parameter step must be positive")
        if not isinstance(self.label, str) or not isinstance(self.unit, str):
            raise ValueError("Parameter label and unit must be strings")  # noqa: TRY004 - documented SDK contract raises ValueError
        self.validate(self.default)

    @property
    def kind(self) -> str:
        """Input kind: ``integer``, ``number``, ``boolean`` or ``choice``."""
        if self.choices is not None:
            return "choice"
        return {bool: "boolean", int: "integer", float: "number"}.get(type(self.default), "invalid")

    def validate(self, value: Any) -> Any:
        """Check type, finiteness, range and choices; return integers as ``int``.

        Raises:
            ValueError: If the value does not match the declaration.
        """
        if self.kind == "choice":
            valid = isinstance(value, str) and value in (self.choices or ())
        elif self.kind == "boolean":
            valid = type(value) is bool
        else:
            valid = type(value) in (int, float) and math.isfinite(value)
            if self.kind == "integer":
                valid = valid and float(value).is_integer()
            if self.kind == "invalid":
                valid = False
            if valid:
                valid = (self.min is None or value >= self.min) and (
                    self.max is None or value <= self.max
                )
        if not valid:
            raise ValueError(f"Invalid {self.kind} parameter value: {value!r}")
        return int(value) if self.kind == "integer" else value

    def metadata(self) -> rt.ParameterMetadataDict:
        """Default, kind and constraints for building an input form."""
        return {
            "default": self.default,
            "label": self.label,
            "kind": self.kind,
            "min": self.min,
            "max": self.max,
            "step": self.step,
            "unit": self.unit,
            "choices": list(self.choices) if self.choices is not None else None,
        }

    @classmethod
    def from_metadata(cls, data: Mapping[str, Any]) -> Parameter:
        """Rebuild a parameter from :meth:`metadata` output (used by the API process)."""
        default: Any = data.get("default")
        if data.get("kind") == "number" and type(default) is int:
            # JSON round trips may turn 3.0 into 3; keep the declared kind.
            default = float(default)
        return cls(
            default=default,
            label=str(data.get("label") or ""),
            min=data.get("min"),
            max=data.get("max"),
            step=data.get("step"),
            unit=str(data.get("unit") or ""),
            choices=data.get("choices"),
        )


def resolve_parameters(
    parameters: Mapping[str, Parameter], overrides: Mapping[str, Any] | None
) -> dict[str, ParameterValue]:
    """Merge overrides with defaults and validate every value.

    Raises:
        ValueError: If an override names an unknown parameter or has an invalid value.
    """
    supplied = dict(overrides or {})
    unknown = sorted(supplied.keys() - parameters.keys())
    if unknown:
        known = ", ".join(parameters) or "none"
        raise ValueError(f"Unknown parameters: {', '.join(unknown)}; expected one of: {known}")
    effective: dict[str, ParameterValue] = {}
    for key, parameter in parameters.items():
        value = supplied.get(key, parameter.default)
        if parameter.kind == "number" and type(value) is int:
            value = float(value)
        try:
            effective[key] = parameter.validate(value)
        except ValueError as exc:
            raise ValueError(f"Parameter {key}: {exc}") from exc
    return effective
