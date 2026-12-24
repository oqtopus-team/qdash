"""Declare a task's run parameters as typed attributes.

Group them in a :class:`TaskRunParams` class whose annotations give each parameter its
type, and bind it to the task::

    class CheckRamsey(MyBackendTask):
        class RunParams(TaskRunParams):
            delay_range: tuple[float, ...] = sweep_param(
                "np.linspace", (0, 20_000, 101), unit=Unit.ns
            )
            detuning: float = run_param(1e6, unit=Unit.Hz)
            count: int = run_param(1024)

        run_params = RunParams.bind()

        def run(self, backend, qid):
            delays = self.run_params.delay_range  # tuple[float, ...]
            ...

The older form declares each parameter as a task attribute with a type-specific factory,
such as ``count = int_param(default=1024)``, read as ``self.count``.

:class:`~qdash.plugin_sdk.BaseTask` merges the specs into the class's ``run_spec``
under the attribute name, or under ``key=`` (``name=`` for the older factories) when the
serialized name differs, so the runtime, re-execution snapshots, and the task catalog see
the same declarations a ``run_spec = {...}`` dict would make. A class may combine these
forms, but a name must be declared once.

Reading a parameter reads ``run_parameters`` each time, so explicit values, snapshot
values, and changes ``resolve_run_parameters`` makes are seen; a key a re-execution
snapshot lacks reads its declared default. Only the parameter read is decoded, so an
invalid value of another parameter does not fail the read. Keep the factory arguments
literal: the task catalog reads them from the source without importing it.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Callable, Mapping, Sequence
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Literal,
    NoReturn,
    Self,
    Union,
    cast,
    get_args,
    get_origin,
    overload,
)

from typing_extensions import TypeVar, override

from qdash.plugin_sdk._values import _as_float, _as_int, _is_scalar_bool, _sweep_points
from qdash.plugin_sdk.parameters import RunParameterSpec
from qdash.plugin_sdk.units import Unit

if TYPE_CHECKING:
    from qdash.plugin_sdk.task import BaseTask

__all__ = [
    "RunParam",
    "TaskRunParams",
    "bool_param",
    "float_list_param",
    "float_param",
    "int_param",
    "optional_float_param",
    "run_param",
    "str_param",
    "sweep_param",
]

_T_co = TypeVar("_T_co", covariant=True)
# A field's type: solved from the annotation the factory call is assigned to.
_F = TypeVar("_F")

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
_FieldSweepValueType = Literal["np.linspace", "np.logspace", "np.arange", "range"]


@overload
def sweep_param(
    value_type: _FieldSweepValueType,
    default: tuple[int | float, ...] | None,
    /,
    *,
    unit: Unit | str = ...,
    description: str = ...,
    key: str | None = ...,
) -> _F: ...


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


def sweep_param(*args: Any, **kwargs: Any) -> Any:
    """Declare a sweep run parameter that reads as its points.

    ``value_type`` names the sweep constructor and so what ``default`` holds:
    ``(start, stop, num)`` for ``np.linspace`` and ``np.logspace``, ``(start, stop, step)``
    for ``np.arange`` and ``range``. A value may use any sweep constructor or explicit
    ``list`` points.

    Passed positionally, as ``sweep_param("np.linspace", (0.0, 1.0, 11), unit=Unit.ns)``,
    it declares a field of a :class:`TaskRunParams` class, whose annotation
    (``tuple[float, ...]`` or ``tuple[int, ...]``, optionally ``| None``) sets the point
    type; see :class:`TaskRunParams`. Passed as keywords it declares a task attribute, the
    older form: with ``dtype=float`` (the default) the points read as finite floats, as
    :meth:`~qdash.plugin_sdk.BaseTask.run_sweep` returns them; with ``dtype=int`` every
    point must be integral, as :meth:`~qdash.plugin_sdk.BaseTask.run_int_sweep` requires.

    Raises:
        TypeError: ``dtype`` is neither ``float`` nor ``int``; ``bool`` is refused.
        ValueError: ``value_type`` is not a sweep constructor ``dtype`` supports;
            ``np.logspace`` points are never integral, so ``dtype=int`` refuses it.
    """
    if args:
        return _sweep_field(*args, **kwargs)
    return _sweep_attribute(**kwargs)


def _sweep_attribute(
    *,
    value_type: _SweepValueType,
    default: tuple[float, ...],
    dtype: type[float] = float,
    unit: Unit | str = Unit.none,
    description: str = "",
    name: str | None = None,
) -> RunParam[tuple[float, ...]] | RunParam[tuple[int, ...]]:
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


_P = TypeVar("_P", bound="TaskRunParams")
_Convert = Callable[[object, str], Any]
_FIELD_SWEEP_VALUE_TYPES: Mapping[type, tuple[str, ...]] = {
    float: _FLOAT_SWEEP_VALUE_TYPES,
    int: ("np.linspace", "np.arange", "range"),
}
_ANY_FIELD_SWEEP_VALUE_TYPES = frozenset(_FLOAT_SWEEP_VALUE_TYPES) | {"range"}


def _convert_bool(value: object, description: str) -> bool:
    if not _is_scalar_bool(value):
        raise TypeError(f"{description} must be a bool: {value!r}")
    return bool(value)


def _convert_str(value: object, description: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{description} must be a string: {value!r}")
    return value


def _list_converter(item: _Convert) -> _Convert:
    def convert(value: object, description: str) -> list[Any]:
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"{description} must be a list of numbers: {value!r}")
        return [item(element, f"{description} item") for element in value]

    return convert


# The scalar annotations ``run_param`` supports, each with its value_type and decoder.
_SCALAR_FIELDS: Mapping[type, tuple[str, _Convert]] = {
    int: ("int", _as_int),
    float: ("float", _as_float),
    bool: ("bool", _convert_bool),
    str: ("str", _convert_str),
}
_NUMBER_CONVERTERS: Mapping[type, _Convert] = {int: _as_int, float: _as_float}


class _RunField:
    """A ``run_param`` or ``sweep_param`` call a :class:`TaskRunParams` class has not typed yet."""

    __slots__ = ("default", "description", "key", "sweep", "unit")

    def __init__(
        self,
        *,
        default: object,
        unit: Unit | str,
        description: str,
        key: str | None,
        sweep: str | None,
    ) -> None:
        if key is not None and not key:
            raise ValueError("A run parameter key must not be empty")
        self.default = default
        self.unit = unit
        self.description = description
        self.key = key
        self.sweep = sweep

    @override
    def __repr__(self) -> str:
        factory = "run_param" if self.sweep is None else f"sweep_param({self.sweep!r})"
        return f"<{factory} field, default={self.default!r}>"


def run_param(
    default: object,
    *,
    unit: Unit | str = Unit.none,
    description: str = "",
    key: str | None = None,
) -> _F:
    """Declare a run parameter of a :class:`TaskRunParams` class.

    The field's annotation sets the parameter's ``value_type`` and how its value is read:
    ``int``, ``float``, ``bool``, ``str``, ``list[int]``, or ``list[float]``, each
    optionally ``| None`` (or ``Optional[...]``) to allow a blank value. ``key`` publishes
    the parameter under another name than the attribute's. The return type is solved from
    the annotation, so the annotation, not the default, types the attribute: an ``int``
    field may default to an integral float such as ``153600.0``, which is kept as written.

    Raises:
        ValueError: ``key`` is empty.
    """
    return cast(
        "_F", _RunField(default=default, unit=unit, description=description, key=key, sweep=None)
    )


def _sweep_field(
    value_type: _FieldSweepValueType,
    default: tuple[int | float, ...] | None,
    /,
    *,
    unit: Unit | str = Unit.none,
    description: str = "",
    key: str | None = None,
) -> Any:
    if not isinstance(value_type, str) or value_type not in _ANY_FIELD_SWEEP_VALUE_TYPES:
        raise ValueError(f"sweep_param value_type must name a sweep constructor: {value_type!r}")
    return _RunField(default=default, unit=unit, description=description, key=key, sweep=value_type)


class _BoundField:
    """A typed :class:`TaskRunParams` field; it reads its value from the bound task."""

    __slots__ = ("_convert", "_key", "_optional", "_spec", "_sweep")

    def __init__(
        self,
        *,
        key: str,
        spec: RunParameterSpec,
        convert: _Convert,
        optional: bool,
        sweep: bool,
    ) -> None:
        self._key = key
        self._spec = spec
        self._convert = convert
        self._optional = optional
        self._sweep = sweep

    @property
    def key(self) -> str:
        """The serialized name the parameter is stored and published under."""
        return self._key

    @property
    def spec(self) -> RunParameterSpec:
        """The declaration merged into the task's ``run_spec``."""
        return self._spec

    def decode(self, value_type: str, value: object, description: str) -> Any:
        """Return ``value`` read as the field's type.

        Raises:
            TypeError: The value has the wrong type, or is ``None`` for a field whose
                annotation does not allow it.
            ValueError: The value is a bool where a number is expected, not finite, or
                otherwise out of the field's domain.
        """
        if value is None:
            if self._optional:
                return None
            raise TypeError(f"{description} must not be None")
        if not self._sweep:
            return self._convert(value, description)
        points = _sweep_points(value_type, value, description)
        return tuple(self._convert(point, f"{description} point") for point in points)

    def __get__(self, instance: TaskRunParams | None, owner: type[Any]) -> Any:
        """Return the field from the class, or the decoded value from a bound instance."""
        if instance is None:
            return self
        task = instance._task
        model = task._run_model(self._key)
        return self.decode(model.value_type, model.value, _describe(task, self._key))

    def __set__(self, instance: TaskRunParams, value: object) -> NoReturn:
        """Refuse assignment: set the value in ``run_parameters`` instead.

        Raises:
            AttributeError: Always.
        """
        raise AttributeError(
            f"Run parameter {self._key!r} is read-only; set run_parameters[{self._key!r}].value"
        )

    @override
    def __repr__(self) -> str:
        """Show the serialized key and the declared value type."""
        return f"TaskRunParams field {self._key!r} (value_type={self._spec.value_type!r})"


class TaskRunParams:
    """A task's run parameters, typed by their annotations.

    Subclass it inside a task, declare each parameter with :func:`run_param` or
    :func:`sweep_param` and a type annotation, and bind it with ``run_params =
    RunParams.bind()``::

        class RunParams(TaskRunParams):
            shots: int = run_param(1024, description="Number of shots")
            detuning: float | None = run_param(None, unit=Unit.MHz)
            delays: tuple[float, ...] = sweep_param("np.linspace", (0.0, 1000.0, 51))

        run_params = RunParams.bind()

    ``self.run_params`` is then a view of the task's ``run_parameters`` whose attributes
    read each parameter on demand, typed as annotated; only the parameter read is
    validated. A field reads ``None`` only when its annotation allows it. A sweep field
    reads as its points, a tuple of finite floats or of integers.

    A subclass inherits the fields of its bases in their method resolution order, and
    replaces one by declaring the attribute again. Every annotated public attribute must
    be a field; methods and private attributes are left alone.

    Raises:
        TypeError: When a subclass is defined, if a field has no annotation or one that is
            not supported, an annotated attribute is not a field, a default does not fit
            the annotation, or two fields use the same key.
        ValueError: When a subclass is defined, if a default is out of the field's
            domain, such as ``nan`` or a fractional ``int``, or a sweep constructor does
            not suit the point type.
    """

    __slots__ = ("_task",)
    __qdash_run_fields__: ClassVar[Mapping[str, _BoundField]] = types.MappingProxyType({})

    def __init__(self, task: BaseTask) -> None:
        """View the run parameters of ``task``; ``self.run_params`` creates it for you."""
        self._task = task

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        _type_own_fields(cls)
        cls.__qdash_run_fields__ = types.MappingProxyType(_collect_fields(cls))

    @classmethod
    def bind(cls: type[_P]) -> _RunParamsBinder[_P]:
        """Return the task attribute that reads these run parameters, typed as ``cls``."""
        return _RunParamsBinder(cls)

    @override
    def __repr__(self) -> str:
        """Name the class and the task it reads."""
        return f"<{type(self).__qualname__} of {self._task!r}>"


def _run_params_specs(params: type[TaskRunParams]) -> dict[str, RunParameterSpec]:
    """Return the specs of the fields of ``params``, keyed by their serialized names."""
    return {field.key: field.spec for field in params.__qdash_run_fields__.values()}


class _RunParamsBinder(Generic[_P]):
    """The task attribute :meth:`TaskRunParams.bind` returns.

    On the class it is the binder itself; on a task instance it is a new view of the
    :class:`TaskRunParams` subclass it binds.
    """

    __slots__ = ("_attribute", "_params")

    def __init__(self, params: type[_P]) -> None:
        self._params = params
        self._attribute: str | None = None

    @property
    def params(self) -> type[_P]:
        """The bound :class:`TaskRunParams` subclass."""
        return self._params

    def specs(self) -> dict[str, RunParameterSpec]:
        """The declarations merged into the task's ``run_spec``, in field order."""
        return _run_params_specs(self._params)

    def __set_name__(self, owner: type[Any], name: str) -> None:
        """Bind the binder to class attribute ``name``.

        Raises:
            TypeError: The binder is already bound to another attribute.
        """
        if self._attribute is not None and self._attribute != name:
            raise TypeError(
                f"{owner.__name__}.{name} reuses the binder of attribute {self._attribute!r}; "
                "call bind() again"
            )
        self._attribute = name

    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Self: ...

    @overload
    def __get__(self, instance: BaseTask, owner: type[Any]) -> _P: ...

    def __get__(self, instance: BaseTask | None, owner: type[Any]) -> Self | _P:
        """Return the binder from the class, or a view of the task's run parameters."""
        if instance is None:
            return self
        return self._params(instance)

    def __set__(self, instance: BaseTask, value: object) -> NoReturn:
        """Refuse assignment.

        Raises:
            AttributeError: Always.
        """
        raise AttributeError(f"{self._attribute or 'run_params'} is read-only")

    @override
    def __repr__(self) -> str:
        """Name the bound class."""
        return f"{self._params.__qualname__}.bind()"


def _split_optional(annotation: object) -> tuple[object, bool]:
    """Return the type ``annotation`` names and whether it also allows ``None``."""
    if get_origin(annotation) in (Union, types.UnionType):
        arguments = get_args(annotation)
        others = [argument for argument in arguments if argument is not type(None)]
        if len(arguments) == 2 and len(others) == 1:
            return others[0], True
    return annotation, False


def _value_field(annotation: object) -> tuple[str, _Convert] | None:
    if isinstance(annotation, type) and annotation in _SCALAR_FIELDS:
        return _SCALAR_FIELDS[annotation]
    if get_origin(annotation) is list:
        arguments = get_args(annotation)
        if len(arguments) == 1 and arguments[0] in (int, float):
            return "list", _list_converter(_NUMBER_CONVERTERS[arguments[0]])
    return None


def _sweep_element(annotation: object) -> type | None:
    if get_origin(annotation) is not tuple:
        return None
    arguments = get_args(annotation)
    if len(arguments) != 2 or arguments[1] is not Ellipsis:
        return None
    return next((element for element in (int, float) if arguments[0] is element), None)


def _bind_field(owner: type, attribute: str, field: _RunField, annotation: object) -> _BoundField:
    where = f"{owner.__qualname__}.{attribute}"
    inner, optional = _split_optional(annotation)
    stored = field.default
    if field.sweep is None:
        resolved = _value_field(inner)
        if resolved is None:
            raise TypeError(
                f"{where}: run_param supports int, float, bool, str, list[int], and "
                f"list[float], each optionally | None, not {annotation!r}"
            )
        value_type, convert = resolved
        sweep = False
        if value_type == "list" and isinstance(stored, (list, tuple)):
            stored = tuple(stored)
    else:
        element = _sweep_element(inner)
        if element is None:
            raise TypeError(
                f"{where}: sweep_param needs a tuple[float, ...] or tuple[int, ...] "
                f"annotation, optionally | None, not {annotation!r}"
            )
        allowed = _FIELD_SWEEP_VALUE_TYPES[element]
        if field.sweep not in allowed:
            raise ValueError(
                f"{where}: a sweep of {element.__name__} points takes value_type "
                f"{', '.join(repr(allowed_type) for allowed_type in allowed)}, "
                f"not {field.sweep!r}"
            )
        value_type, convert, sweep = field.sweep, _NUMBER_CONVERTERS[element], True
        if isinstance(stored, list):
            stored = tuple(stored)
    key = field.key or attribute
    spec = _spec(
        value_type=value_type, default=stored, unit=field.unit, description=field.description
    )
    bound = _BoundField(key=key, spec=spec, convert=convert, optional=optional, sweep=sweep)
    # The default must read back as the annotation says, so a bad one fails here, not in a run.
    bound.decode(value_type, field.default, f"{where} default")
    return bound


def _type_own_fields(cls: type[TaskRunParams]) -> None:
    """Replace each ``run_param``/``sweep_param`` call in ``cls``'s body with its field."""
    own = dict(vars(cls))
    try:
        annotations = inspect.get_annotations(cls, eval_str=True)
    except (NameError, AttributeError, TypeError, SyntaxError) as e:
        raise TypeError(f"{cls.__qualname__}: cannot evaluate its annotations: {e}") from e
    for attribute, value in own.items():
        if isinstance(value, RunParam):
            raise TypeError(
                f"{cls.__qualname__}.{attribute}: declare a TaskRunParams field with "
                "run_param(...) or sweep_param(value_type, default), not a RunParam factory"
            )
        if not isinstance(value, _RunField):
            continue
        if attribute.startswith("_") or hasattr(TaskRunParams, attribute):
            raise TypeError(f"{cls.__qualname__}.{attribute}: a field name must be public")
        if attribute not in annotations:
            raise TypeError(
                f"{cls.__qualname__}.{attribute} needs a type annotation, such as "
                f"{attribute}: int = run_param(...)"
            )
        setattr(cls, attribute, _bind_field(cls, attribute, value, annotations[attribute]))
    for attribute in annotations:
        if not attribute.startswith("_") and not isinstance(own.get(attribute), _RunField):
            raise TypeError(
                f"{cls.__qualname__}.{attribute} is annotated but not declared with "
                "run_param(...) or sweep_param(...)"
            )


def _collect_fields(cls: type[TaskRunParams]) -> dict[str, _BoundField]:
    """Return the fields of ``cls``, bases first in method resolution order."""
    fields: dict[str, _BoundField] = {}
    for klass in reversed(cls.__mro__):
        for attribute, value in vars(klass).items():
            if isinstance(value, _BoundField):
                fields[attribute] = value
            elif attribute in fields:
                raise TypeError(
                    f"{klass.__qualname__}.{attribute} replaces run parameter "
                    f"{fields[attribute].key!r} of a base class"
                )
    keys: dict[str, str] = {}
    for attribute, field in fields.items():
        other = keys.setdefault(field.key, attribute)
        if other != attribute:
            raise TypeError(
                f"{cls.__qualname__}.{attribute} declares run parameter {field.key!r}, "
                f"which attribute {other!r} already declares"
            )
    return fields
