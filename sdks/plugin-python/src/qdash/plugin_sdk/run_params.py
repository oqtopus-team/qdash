"""Declare a task's run parameters as typed class attributes.

A run parameter declared with one of the factories below is both a ``run_spec`` entry and
a read-only attribute that returns the parameter's current value, decoded and checked::

    class CheckRamsey(MyBackendTask):
        delay_range = sweep_param(value_type="np.linspace", default=(0, 20_000, 101))
        detuning = float_param(default=1e6, unit=Unit.Hz)
        count = int_param(default=1024)

        def run(self, backend, qid):
            delays = self.delay_range  # tuple[float, ...]
            ...

:class:`~qdash.plugin_sdk.BaseTask` merges the specs into the class's ``run_spec``
under the attribute name, or under ``name=`` when the serialized name differs, so the
runtime, re-execution snapshots, and the task catalog see the same declarations a
``run_spec = {...}`` dict would make. A class may combine both forms, but a name must be
declared once.

Reading the attribute on a task instance reads ``run_parameters`` each time, so explicit
values, snapshot values, and changes ``resolve_run_parameters`` makes are seen; a key a
re-execution snapshot lacks reads its declared default. Keep the factory arguments
literal: the task catalog reads them from the source without importing it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Generic, Literal, NoReturn, Self, cast, overload

from typing_extensions import TypeVar, override

from qdash.plugin_sdk._values import _as_float, _as_int, _is_scalar_bool
from qdash.plugin_sdk.parameters import RunParameterSpec
from qdash.plugin_sdk.units import Unit

if TYPE_CHECKING:
    from qdash.plugin_sdk.task import BaseTask

__all__ = [
    "RunParam",
    "bool_param",
    "float_list_param",
    "float_param",
    "int_param",
    "optional_float_param",
    "str_param",
    "sweep_param",
]

_T_co = TypeVar("_T_co", covariant=True)

_Decoder = Callable[["BaseTask", str], Any]


class RunParam(Generic[_T_co]):
    """A run parameter declared as a read-only task class attribute.

    Create one with a factory such as :func:`int_param`; the factory fixes how the value is
    decoded. On the class the attribute is the descriptor itself; on a task instance it is
    the parameter's current value.
    """

    __slots__ = ("_attribute", "_decode", "_key", "_name", "_spec")

    def __init__(self, spec: RunParameterSpec, decode: _Decoder, *, name: str | None) -> None:
        """Hold ``spec``, published under ``name`` or the attribute name.

        Use a factory instead of calling this directly.
        """
        if name is not None and not name:
            raise ValueError("A run parameter name must not be empty")
        self._spec = spec
        self._decode = decode
        self._name = name
        self._attribute: str | None = None
        self._key: str | None = name

    def __set_name__(self, owner: type[Any], name: str) -> None:
        """Bind the descriptor to class attribute ``name``.

        Raises:
            TypeError: The descriptor is already bound to another attribute.
        """
        if self._attribute is not None and self._attribute != name:
            raise TypeError(
                f"A RunParam is bound once: {owner.__name__}.{name} reuses the descriptor "
                f"of attribute {self._attribute!r}; call the factory again"
            )
        self._attribute = name
        self._key = self._name or name

    @property
    def spec(self) -> RunParameterSpec:
        """The declaration merged into the task's ``run_spec``."""
        return self._spec

    @property
    def key(self) -> str:
        """The serialized name the parameter is stored and published under.

        Raises:
            TypeError: The descriptor was never assigned to a class attribute.
        """
        if self._key is None:
            raise TypeError("A RunParam must be assigned to a task class attribute")
        return self._key

    @property
    def attribute(self) -> str | None:
        """The class attribute the descriptor is bound to, or ``None`` before binding."""
        return self._attribute

    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Self: ...

    @overload
    def __get__(self, instance: BaseTask, owner: type[Any]) -> _T_co: ...

    def __get__(self, instance: BaseTask | None, owner: type[Any]) -> Self | _T_co:
        """Return the descriptor from the class, or the decoded value from a task.

        Raises:
            KeyError: The task's ``run_spec`` does not declare the parameter.
            TypeError: The value has the wrong type.
            ValueError: The value is a bool where a number is expected, not finite, or
                otherwise out of the parameter's domain.
        """
        if instance is None:
            return self
        return cast("_T_co", self._decode(instance, self.key))

    def __set__(self, instance: BaseTask, value: object) -> NoReturn:
        """Refuse assignment: set the value in ``run_parameters`` instead.

        Raises:
            AttributeError: Always.
        """
        raise AttributeError(
            f"Run parameter {self.key!r} is read-only; set run_parameters[{self.key!r}].value"
        )

    @override
    def __repr__(self) -> str:
        """Show the serialized key and the declared value type."""
        return f"RunParam({self._key!r}, value_type={self._spec.value_type!r})"


def _spec(
    *, value_type: str, default: object, unit: Unit | str, description: str
) -> RunParameterSpec:
    return RunParameterSpec.model_validate(
        {"unit": unit, "value_type": value_type, "default": default, "description": description}
    )


def _describe(task: BaseTask, key: str) -> str:
    return f"{task.name or type(task).__name__} run parameter {key!r}"


def _decode_int(task: BaseTask, key: str) -> int:
    return _as_int(task._run_model(key).value, _describe(task, key))


def _decode_float(task: BaseTask, key: str) -> float:
    return _as_float(task._run_model(key).value, _describe(task, key))


def _decode_optional_float(task: BaseTask, key: str) -> float | None:
    value = task._run_model(key).value
    return None if value is None else _as_float(value, _describe(task, key))


def _decode_bool(task: BaseTask, key: str) -> bool:
    value = task._run_model(key).value
    if not _is_scalar_bool(value):
        raise TypeError(f"{_describe(task, key)} must be a bool: {value!r}")
    return bool(value)


def _decode_str(task: BaseTask, key: str) -> str:
    value = task._run_model(key).value
    if not isinstance(value, str):
        raise TypeError(f"{_describe(task, key)} must be a string: {value!r}")
    return value


def _decode_float_sweep(task: BaseTask, key: str) -> tuple[float, ...]:
    return task.run_sweep(key)


def _decode_int_sweep(task: BaseTask, key: str) -> tuple[int, ...]:
    return task.run_int_sweep(key)


def _decode_float_list(task: BaseTask, key: str) -> tuple[float, ...]:
    value = task._run_model(key).value
    description = _describe(task, key)
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{description} must be a list of numbers: {value!r}")
    return tuple(_as_float(item, f"{description} item") for item in value)


def int_param(
    *,
    default: int,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[int]:
    """Declare an integer run parameter; an integral float such as ``1024.0`` reads as ``1024``.

    Reading it raises ``ValueError`` for a bool, a non-finite, or a non-integral value.
    """
    spec = _spec(value_type="int", default=default, unit=unit, description=description)
    return RunParam(spec, _decode_int, name=name)


def float_param(
    *,
    default: float,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[float]:
    """Declare a finite float run parameter; reading a bool or a non-finite value raises."""
    spec = _spec(value_type="float", default=default, unit=unit, description=description)
    return RunParam(spec, _decode_float, name=name)


def optional_float_param(
    *,
    default: float | None = None,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[float | None]:
    """Declare a float run parameter a blank value leaves ``None``."""
    spec = _spec(value_type="float", default=default, unit=unit, description=description)
    return RunParam(spec, _decode_optional_float, name=name)


def bool_param(
    *,
    default: bool,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[bool]:
    """Declare a bool run parameter.

    A Python bool or a NumPy boolean scalar reads as ``bool``; ``0``, ``1``, a string such
    as ``"true"``, and ``None`` raise ``TypeError``.
    """
    spec = _spec(value_type="bool", default=default, unit=unit, description=description)
    return RunParam(spec, _decode_bool, name=name)


def str_param(
    *,
    default: str,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[str]:
    """Declare a string run parameter; reading any other value raises ``TypeError``."""
    spec = _spec(value_type="str", default=default, unit=unit, description=description)
    return RunParam(spec, _decode_str, name=name)


_SweepValueType = Literal["np.linspace", "np.logspace", "np.arange"]
_INT_SWEEP_VALUE_TYPES: tuple[str, ...] = ("np.linspace", "np.arange")
_FLOAT_SWEEP_VALUE_TYPES: tuple[str, ...] = ("np.linspace", "np.logspace", "np.arange")


@overload
def sweep_param(
    *,
    value_type: Literal["np.linspace", "np.arange"],
    default: tuple[int | float, ...],
    dtype: type[int],
    unit: Unit | str = ...,
    description: str = ...,
    name: str | None = ...,
) -> RunParam[tuple[int, ...]]: ...


@overload
def sweep_param(
    *,
    value_type: _SweepValueType,
    default: tuple[float, ...],
    dtype: type[float] = ...,
    unit: Unit | str = ...,
    description: str = ...,
    name: str | None = ...,
) -> RunParam[tuple[float, ...]]: ...


def sweep_param(
    *,
    value_type: _SweepValueType,
    default: tuple[float, ...],
    dtype: type[float] = float,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[tuple[float, ...]] | RunParam[tuple[int, ...]]:
    """Declare a sweep run parameter that reads as its points.

    ``value_type`` names the sweep constructor and so what ``default`` holds:
    ``(start, stop, num)`` for ``np.linspace`` and ``np.logspace``, ``(start, stop, step)``
    for ``np.arange``. A value may use any sweep constructor or explicit ``list`` points.
    With ``dtype=float`` (the default) the points read as finite floats, as
    :meth:`~qdash.plugin_sdk.BaseTask.run_sweep` returns them; with ``dtype=int`` every
    point must be integral, as :meth:`~qdash.plugin_sdk.BaseTask.run_int_sweep` requires.

    Raises:
        TypeError: ``dtype`` is neither ``float`` nor ``int``; ``bool`` is refused.
        ValueError: ``value_type`` is not a sweep constructor ``dtype`` supports;
            ``np.logspace`` points are never integral, so ``dtype=int`` refuses it.
    """
    if dtype is float:
        allowed, decode = _FLOAT_SWEEP_VALUE_TYPES, _decode_float_sweep
    elif dtype is int:
        allowed, decode = _INT_SWEEP_VALUE_TYPES, _decode_int_sweep
    else:
        raise TypeError(f"sweep_param dtype must be float or int, not {dtype!r}")
    if value_type not in allowed:
        raise ValueError(
            f"sweep_param with dtype={dtype.__name__} takes value_type "
            f"{' or '.join(repr(allowed_type) for allowed_type in allowed)}, not {value_type!r}"
        )
    spec = _spec(value_type=value_type, default=default, unit=unit, description=description)
    return RunParam(spec, decode, name=name)


def float_list_param(
    *,
    default: Sequence[float] | None = (),
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[tuple[float, ...]]:
    """Declare a ``list`` run parameter that reads as a tuple of finite floats.

    An empty list, and a blank (``None``) value, read as ``()``. Reading raises when an item
    is a bool, not finite, or not a number.
    """
    stored = None if default is None else tuple(default)
    spec = _spec(value_type="list", default=stored, unit=unit, description=description)
    return RunParam(spec, _decode_float_list, name=name)
