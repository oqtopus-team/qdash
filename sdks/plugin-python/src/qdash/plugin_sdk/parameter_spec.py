"""Declare task parameter specs from shared parameter definitions.

A backend keeps one ``ParameterDef`` per calibration parameter it reads or writes,
so the unit, value type, and description live in one place. Tasks then build their
``input_spec`` and ``output_spec`` dicts with ``inputs(...)`` and ``outputs(...)``::

    input_spec = inputs(
        params.qubit_frequency,
        params.t1.optional(),
        params.readout_amplitude.or_default(0.1),
        control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
    )
    output_spec = outputs(params.t1, params.qubit_frequency.publish("control_frequency"))

Both return plain ``dict[str, InputParameterSpec]`` and ``dict[str, OutputParameterSpec]``
values, the same declarations a task could write by hand.

``ParameterDef`` and ``ParameterRef`` are generic in the Python type their value reads as,
``float`` unless annotated otherwise (``ParameterDef[int]``). The type parameter is for
static checkers only: at run time a task decodes an input with the definition's
``value_type``, see :class:`~qdash.plugin_sdk.TaskInputs`.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Generic, Literal, TypedDict, Unpack

from typing_extensions import TypeVar, override

from qdash.plugin_sdk.parameters import InputParameterSpec, OutputParameterSpec
from qdash.plugin_sdk.units import normalize_unit_label

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk.units import Unit

__all__ = [
    "DatabaseResolution",
    "InputOverrides",
    "ParameterDef",
    "ParameterEntry",
    "ParameterRef",
    "inputs",
    "outputs",
]

_Spec = TypeVar("_Spec", InputParameterSpec, OutputParameterSpec)
# The Python type a parameter's value reads as. Covariant so a ``ParameterDef[int]`` is
# usable wherever a ``ParameterDef[float]`` is expected; it defaults to ``float``, the
# type of a definition declared without a type argument.
_T_co = TypeVar("_T_co", covariant=True, default=float)

DatabaseResolution = Literal["database_required", "database_optional", "database_or_default"]


class InputOverrides(TypedDict, total=False):
    """Task-specific input metadata a modifier may add to a parameter definition."""

    user_override: Literal["allowed", "forbidden"]
    parameter_aliases: tuple[str, ...]
    fallback_parameter_names: tuple[str, ...]
    greater_than: float
    less_than: float
    greater_than_or_equal: float
    less_than_or_equal: float
    ui_group: str
    ui_group_collapsed: bool
    invalidates_outputs: bool


class _Modifiers(Generic[_T_co]):
    """Fluent modifiers shared by ``ParameterDef`` and ``ParameterRef``.

    Every modifier returns a new ``ParameterRef`` of the same value type; nothing is mutated.
    """

    __slots__ = ()

    def _ref(self) -> ParameterRef[_T_co]:
        raise NotImplementedError

    def role(self, qid_role: str) -> ParameterRef[_T_co]:
        """Read or write the parameter on the qubit or coupling that ``qid_role`` names."""
        return dataclasses.replace(self._ref(), qid_role=qid_role)

    def with_description(self, description: str) -> ParameterRef[_T_co]:
        """Replace the shared description for this task."""
        return dataclasses.replace(self._ref(), description=description)

    def required(self, **overrides: Unpack[InputOverrides]) -> ParameterRef[_T_co]:
        """Declare an input that must exist in the calibration database."""
        return self._ref()._resolve("database_required", None, overrides)

    def optional(self, **overrides: Unpack[InputOverrides]) -> ParameterRef[_T_co]:
        """Declare an input that stays ``None`` when absent from the database."""
        return self._ref()._resolve("database_optional", None, overrides)

    def or_default(
        self, default: float | int, **overrides: Unpack[InputOverrides]
    ) -> ParameterRef[_T_co]:
        """Declare a database input that falls back to ``default`` when absent."""
        return self._ref()._resolve("database_or_default", default, overrides)

    def publish(self, *targets: str) -> ParameterRef[_T_co]:
        """Write the output to each database parameter in ``targets``."""
        return dataclasses.replace(self._ref(), publish_targets=targets)

    def with_default(self, default: float | int | None) -> ParameterRef[_T_co]:
        """Initialize the output to ``default`` instead of ``0``."""
        return dataclasses.replace(self._ref(), output_default=default, has_output_default=True)


@dataclass(frozen=True, slots=True)
class ParameterDef(_Modifiers[_T_co]):
    """Shared definition of one calibration parameter.

    Used bare in ``inputs(...)`` it declares a required database input; used bare in
    ``outputs(...)`` it declares an output. The modifiers derive task-specific
    declarations from it. ``unit`` is a ``Unit`` or a custom unit label such as ``"mV"``,
    normalized with :func:`~qdash.plugin_sdk.units.normalize_unit_label`.

    The optional type argument names the Python type the value reads as for static
    checkers, ``float`` by default: annotate an integer parameter as
    ``count: ParameterDef[int] = ParameterDef(..., value_type="int")``.

    Raises:
        ValueError: If ``unit`` is not a valid unit label.
    """

    name: str
    unit: Unit | str
    description: str
    value_type: str = "float"

    def __post_init__(self) -> None:
        """Store the canonical ``Unit`` for a known unit spelling."""
        object.__setattr__(self, "unit", normalize_unit_label(self.unit))

    @override
    def _ref(self) -> ParameterRef[_T_co]:
        return ParameterRef(self)


@dataclass(frozen=True, slots=True)
class ParameterRef(_Modifiers[_T_co]):
    """A ``ParameterDef`` with task-specific modifiers applied."""

    parameter: ParameterDef[_T_co]
    qid_role: str | None = None
    description: str | None = None
    resolution: DatabaseResolution | None = None
    default: float | int | None = None
    input_overrides: Mapping[str, object] = field(default_factory=dict)
    publish_targets: tuple[str, ...] = ()
    output_default: float | int | None = 0
    has_output_default: bool = False

    @override
    def _ref(self) -> ParameterRef[_T_co]:
        return self

    def _resolve(
        self,
        resolution: DatabaseResolution,
        default: float | int | None,
        overrides: Mapping[str, object],
    ) -> ParameterRef[_T_co]:
        unknown = set(overrides) - InputOverrides.__optional_keys__
        if unknown:
            raise TypeError(f"Unsupported input overrides: {', '.join(sorted(unknown))}")
        return dataclasses.replace(
            self,
            resolution=resolution,
            default=default,
            input_overrides={**self.input_overrides, **overrides},
        )

    @property
    def _input_modified(self) -> bool:
        return self.resolution is not None or bool(self.input_overrides)

    @property
    def _output_modified(self) -> bool:
        return bool(self.publish_targets) or self.has_output_default

    def input_spec(self, key: str) -> InputParameterSpec:
        """Return the input declaration published under ``key``.

        Raises:
            TypeError: If an output-only modifier was applied.

        """
        if self._output_modified:
            raise TypeError(f"Input {key!r} uses an output-only modifier")
        parameter = self.parameter
        metadata: dict[str, object] = {
            "unit": parameter.unit,
            "value_type": parameter.value_type,
            "description": _first_set(self.description, parameter.description),
            "resolution": self.resolution or "database_required",
            "user_override": "allowed",
            "default": self.default,
            **self.input_overrides,
        }
        if self.qid_role is not None:
            metadata["qid_role"] = self.qid_role
        if key != parameter.name:
            metadata["parameter_name"] = parameter.name
        return InputParameterSpec.model_validate(metadata)

    def output_spec(self, key: str) -> OutputParameterSpec:
        """Return the output declaration published under ``key``.

        Raises:
            TypeError: If an input-only modifier was applied.
            ValueError: If ``key`` is not the parameter name.

        """
        if self._input_modified:
            raise TypeError(f"Output {key!r} uses an input-only modifier")
        parameter = self.parameter
        if key != parameter.name:
            raise ValueError(f"Output {key!r} must be published as {parameter.name!r}")
        return OutputParameterSpec(
            unit=parameter.unit,
            value_type=parameter.value_type,
            description=_first_set(self.description, parameter.description),
            qid_role=self.qid_role or "",
            publish_targets=self.publish_targets,
            default=self.output_default,
        )


ParameterEntry = ParameterDef | ParameterRef


def _first_set(override: str | None, shared: str) -> str:
    return shared if override is None else override


def _add(specs: dict[str, _Spec], key: str, spec: _Spec) -> None:
    if key in specs:
        raise ValueError(f"Parameter {key!r} is declared more than once")
    specs[key] = spec


def inputs(
    *entries: ParameterEntry, **named: ParameterEntry | InputParameterSpec
) -> dict[str, InputParameterSpec]:
    """Return a task ``input_spec`` built from parameter definitions.

    A positional entry is published under its parameter name. A keyword entry is
    published under the keyword; a definition published under another name reads
    its own parameter name from the database. A keyword ``InputParameterSpec`` is
    included as written.

    Raises:
        ValueError: If a key is declared more than once.
        TypeError: If an entry uses an output-only modifier.

    """
    specs: dict[str, InputParameterSpec] = {}
    for entry in entries:
        ref = entry._ref()
        _add(specs, ref.parameter.name, ref.input_spec(ref.parameter.name))
    for key, value in named.items():
        spec = value if isinstance(value, InputParameterSpec) else value._ref().input_spec(key)
        _add(specs, key, spec)
    return specs


def outputs(
    *entries: ParameterEntry, **named: ParameterEntry | OutputParameterSpec
) -> dict[str, OutputParameterSpec]:
    """Return a task ``output_spec`` built from parameter definitions.

    A definition is published under its parameter name. A keyword
    ``OutputParameterSpec`` is included as written.

    Raises:
        ValueError: If a key is declared more than once, or a keyword definition is
            published under a name other than its own.
        TypeError: If an entry uses an input-only modifier.

    """
    specs: dict[str, OutputParameterSpec] = {}
    for entry in entries:
        ref = entry._ref()
        _add(specs, ref.parameter.name, ref.output_spec(ref.parameter.name))
    for key, value in named.items():
        spec = value if isinstance(value, OutputParameterSpec) else value._ref().output_spec(key)
        _add(specs, key, spec)
    return specs
