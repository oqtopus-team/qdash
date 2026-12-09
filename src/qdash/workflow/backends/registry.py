"""Contract-validated registry of calibration backends.

QDash owns the :class:`BaseBackend` contract; this module decides which
implementations may stand behind a backend name. Every backend, built in or
not, is loaded the same way: from an ``adapter: "<module>:<attribute>"`` entry
under ``backends.<name>`` in ``config/app/backend.yaml``. The built-in
``qubex`` and ``fake`` names fall back to their QDash adapters when the entry
omits ``adapter`` or the file does not exist. In process,
:func:`register_backend` enables a backend under any other name that
``backend.yaml`` does not already claim.

An adapter or registered target is either a concrete ``BaseBackend`` subclass
or a factory callable. QDash calls it with the session config mapping, adds
``mux_mapping=`` when the target declares a ``mux_mapping`` parameter, and
rejects any result that is not a ``BaseBackend`` instance.
"""

import importlib
import inspect
import keyword
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from typing_extensions import override

from qdash.common.config.backend import get_default_backend, load_backend_config
from qdash.workflow.backends.base import BaseBackend

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.mux_mapping import MuxMapping

BackendFactory = Callable[[Mapping[str, Any]], BaseBackend]
"""A ``BaseBackend`` subclass or a callable that builds one from the session config."""

# A validated target whose result is checked when the backend is created.
_CheckedTarget = Callable[..., object]

_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")

# Adapters for the built-in names when backend.yaml gives none. Each module is
# imported when its backend is created, not when this registry is imported.
_DEFAULT_ADAPTER_SPECS: Final[Mapping[str, str]] = {
    "qubex": "qdash.workflow.backends.qubex:QubexBackend",
    "fake": "qdash.workflow.backends.fake:FakeBackend",
}

# Replaces an ImportError raised while loading or constructing an adapter whose
# dependency is an optional install.
_MISSING_DEPENDENCY_HINTS: Final[Mapping[str, str]] = {
    "qdash.workflow.backends.qubex:QubexBackend": (
        "QubexBackend is not available. Did you install qubex?"
    ),
}

_MUX_MAPPING_PARAMETER: Final = "mux_mapping"
_KEYWORD_PARAMETER_KINDS: Final = frozenset(
    {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
)

_registered: dict[str, _CheckedTarget] = {}
# Guards _registered so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


class BackendRegistrationError(ValueError):
    """A backend name or target violates QDash's backend contract."""


@dataclass(frozen=True)
class AdapterSpec:
    """A parsed ``"<module>:<attribute>"`` adapter reference."""

    module: str
    attribute: str

    @override
    def __str__(self) -> str:
        return f"{self.module}:{self.attribute}"

    def load(self) -> object:
        """Import the module and return the referenced attribute."""
        target: object = importlib.import_module(self.module)
        for part in self.attribute.split("."):
            try:
                target = getattr(target, part)
            except AttributeError as e:
                msg = f"Adapter '{self}' has no attribute {part!r}"
                raise BackendRegistrationError(msg) from e
        return target


@dataclass(frozen=True)
class _BackendSource:
    """Where a backend name's target comes from."""

    name: str
    origin: str
    load: Callable[[], object]
    adapter: AdapterSpec | None = None


def validate_backend_name(name: str) -> str:
    """Return ``name`` if it is a valid backend name, else raise ``BackendRegistrationError``.

    A backend name is a lowercase identifier: a lowercase letter followed by
    lowercase letters, digits, or underscores.
    """
    if not isinstance(name, str) or _BACKEND_NAME_PATTERN.fullmatch(name) is None:
        msg = (
            f"Invalid backend name {name!r}: a backend name must be a lowercase "
            "identifier such as 'my_backend'"
        )
        raise BackendRegistrationError(msg)
    return name


def is_dotted_identifier(path: str) -> bool:
    """Return whether ``path`` is a dotted Python identifier such as ``my_lab.tasks``.

    Empty segments, keywords, and whitespace are rejected.
    """
    return all(part.isidentifier() and not keyword.iskeyword(part) for part in path.split("."))


def parse_adapter(backend: str, adapter: str) -> AdapterSpec:
    """Parse ``adapter`` as ``"<module.path>:<attribute.path>"`` or raise.

    Both sides are dotted Python identifiers, without empty segments or
    surrounding whitespace.
    """
    module, sep, attribute = adapter.partition(":")
    if not sep or not is_dotted_identifier(module) or not is_dotted_identifier(attribute):
        msg = (
            f"Backend {backend!r} adapter {adapter!r} is malformed: expected "
            "'<module.path>:<AttributeName>', such as 'my_lab.backend:MyBackend'"
        )
        raise BackendRegistrationError(msg)
    return AdapterSpec(module=module, attribute=attribute)


def validate_backend_target(name: str, target: object) -> _CheckedTarget:
    """Return ``target`` if it can stand behind a backend name.

    A class must be a concrete ``BaseBackend`` subclass. Any other callable is a
    factory whose result is checked when the backend is created.
    """
    if isinstance(target, type):
        if not issubclass(target, BaseBackend):
            msg = f"Backend {name!r} target {target.__qualname__} is not a BaseBackend subclass"
            raise BackendRegistrationError(msg)
        if target is BaseBackend or inspect.isabstract(target):
            msg = (
                f"Backend {name!r} target {target.__qualname__} is abstract; "
                "implement every abstract BaseBackend method"
            )
            raise BackendRegistrationError(msg)
        return target
    if callable(target):
        return target
    msg = f"Backend {name!r} target {target!r} is neither a BaseBackend subclass nor a callable"
    raise BackendRegistrationError(msg)


def register_backend(name: str, target: BackendFactory, *, overwrite: bool = False) -> None:
    """Register a backend under ``name`` for this process.

    Deployments enable a backend with an ``adapter`` in ``config/app/backend.yaml``;
    this is for tests and code that embeds QDash. The built-in names are
    configured only through ``backend.yaml``, and an existing registration is
    replaced only with ``overwrite=True``.
    """
    validate_backend_name(name)
    if name in _DEFAULT_ADAPTER_SPECS:
        msg = f"Backend {name!r} is built in; set its adapter in backend.yaml instead"
        raise BackendRegistrationError(msg)
    factory = validate_backend_target(name, target)
    with _registry_lock:
        if name in _registered and not overwrite:
            msg = f"Backend {name!r} is already registered; pass overwrite=True to replace it"
            raise BackendRegistrationError(msg)
        _registered[name] = factory


def _configured_adapters() -> dict[str, str]:
    """Return the ``adapter`` of each ``backend.yaml`` entry that sets one."""
    return {
        name: definition.adapter
        for name, definition in load_backend_config().backends.items()
        if definition.adapter is not None
    }


def _adapter_source(name: str, adapter: str, origin: str) -> _BackendSource:
    spec = parse_adapter(name, adapter)
    return _BackendSource(name=name, origin=origin, load=spec.load, adapter=spec)


def _backend_sources() -> dict[str, _BackendSource]:
    """Collect every backend source, rejecting conflicting names.

    ``backend.yaml`` adapters replace the built-in defaults and must not claim a
    name already registered in process. Adapters are parsed here but imported
    only when their backend is created.
    """
    sources = {
        name: _adapter_source(name, adapter, f"default adapter {adapter!r}")
        for name, adapter in _DEFAULT_ADAPTER_SPECS.items()
    }
    with _registry_lock:
        registered = dict(_registered)
    for name, factory in registered.items():
        sources[name] = _BackendSource(
            name=name, origin="register_backend()", load=lambda f=factory: f
        )
    for name, adapter in _configured_adapters().items():
        validate_backend_name(name)
        origin = f"backend.yaml adapter {adapter!r}"
        source = _adapter_source(name, adapter, origin)
        if name in registered:
            msg = f"Backend {name!r} {origin} conflicts with register_backend()"
            raise BackendRegistrationError(msg)
        sources[name] = source
    return sources


def _ordered_names(sources: Mapping[str, _BackendSource]) -> tuple[str, ...]:
    return (*_DEFAULT_ADAPTER_SPECS, *sorted(sources.keys() - _DEFAULT_ADAPTER_SPECS.keys()))


def available_backends() -> tuple[str, ...]:
    """Return the built-in backend names followed by the other backend names in order."""
    return _ordered_names(_backend_sources())


def _load_target(source: _BackendSource) -> _CheckedTarget:
    try:
        target = source.load()
    except ImportError as e:
        msg = f"Backend {source.name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    return validate_backend_target(source.name, target)


def _accepts_mux_mapping(target: _CheckedTarget) -> bool:
    """Return whether ``target`` declares a ``mux_mapping`` parameter it can take by keyword."""
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(_MUX_MAPPING_PARAMETER)
    return parameter is not None and parameter.kind in _KEYWORD_PARAMETER_KINDS


def _instantiate(
    source: _BackendSource, config: Mapping[str, Any], mux_mapping: "MuxMapping | None"
) -> object:
    target = _load_target(source)
    if _accepts_mux_mapping(target):
        return target(config, mux_mapping=mux_mapping)
    return target(config)


def backend_class(name: str | None = None) -> type[BaseBackend]:
    """The class whose class-level hooks describe backend ``name``, without building it.

    ``name`` defaults to the deployment's default backend. A name served by a
    factory, or not configured at all, gets ``BaseBackend`` and so its default
    hooks; ``build_backend`` still rejects an unknown name when the run connects.
    """
    if name is None:
        name = get_default_backend()
    source = _backend_sources().get(name)
    if source is None:
        return BaseBackend
    target = _load_target(source)
    if isinstance(target, type) and issubclass(target, BaseBackend):
        return target
    return BaseBackend


def resource_wiring_path(chip_id: str) -> "Path | None":
    """The chip's ``wiring.yaml`` that execution locks read, for the default backend.

    The API reserves a run's hardware scope from the deployment's default backend
    before the run picks its own backend, so the workflow resolves the same file to
    check that its claim fits the reservation.
    """
    return backend_class().resource_wiring_path(chip_id.strip())


def build_backend(
    name: str, config: Mapping[str, Any], *, mux_mapping: "MuxMapping | None" = None
) -> BaseBackend:
    """Create the backend registered as ``name``.

    The target is called with ``config``, plus ``mux_mapping`` when it declares
    a ``mux_mapping`` parameter, as ``QubexBackend`` does.
    """
    # Every source is collected, so a conflicting configuration fails loudly
    # even when an unrelated backend is selected.
    sources = _backend_sources()
    source = sources.get(name)
    if source is None:
        available = ", ".join(repr(n) for n in _ordered_names(sources))
        msg = f"Unsupported BACKEND: {name!r}. Available backends: {available}."
        raise ValueError(msg)
    hint = _MISSING_DEPENDENCY_HINTS.get(str(source.adapter)) if source.adapter else None
    try:
        instance = _instantiate(source, config, mux_mapping)
    except ImportError as e:
        if hint is None:
            raise
        raise ImportError(hint) from e
    if not isinstance(instance, BaseBackend):
        msg = (
            f"Backend {name!r} factory from {source.origin} returned "
            f"{type(instance).__qualname__}, not a BaseBackend instance"
        )
        raise BackendRegistrationError(msg)
    return instance
