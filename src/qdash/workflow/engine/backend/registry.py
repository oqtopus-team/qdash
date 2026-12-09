"""Contract-validated registry of calibration backends.

QDash owns the :class:`BaseBackend` contract; this module decides which
implementations may stand behind a backend name. The built-in ``qubex`` and
``fake`` backends always own their names. Another backend is enabled
explicitly, by an ``adapter: "<module>:<attribute>"`` entry under
``backends.<name>`` in ``config/app/backend.yaml``, or in process by
:func:`register_backend`; neither may claim a built-in name or a name the other
already claims.

An adapter or registered target is either a concrete ``BaseBackend`` subclass
or a factory callable; QDash calls it with the session config mapping and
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

from qdash.common.config.backend import load_backend_config
from qdash.workflow.engine.backend.base import BaseBackend

if TYPE_CHECKING:
    from qdash.common.mux_mapping import MuxMapping

BackendFactory = Callable[[Mapping[str, Any]], BaseBackend]
"""A ``BaseBackend`` subclass or a callable that builds one from the session config."""

# A validated target whose result is checked when the backend is created.
_CheckedTarget = Callable[..., object]

_BuiltinLoader = Callable[[Mapping[str, Any], "MuxMapping | None"], BaseBackend]

_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")


class BackendRegistrationError(ValueError):
    """A backend name or target violates QDash's backend contract."""


def _load_qubex_backend(config: Mapping[str, Any], mux_mapping: "MuxMapping | None") -> BaseBackend:
    try:
        from qdash.workflow.engine.backend.qubex import QubexBackend

        return QubexBackend(config, mux_mapping=mux_mapping)
    except ImportError as e:
        msg = "QubexBackend is not available. Did you install qubex?"
        raise ImportError(msg) from e


def _load_fake_backend(config: Mapping[str, Any], mux_mapping: "MuxMapping | None") -> BaseBackend:
    # The fake backend accepts any MUX mapping and ignores it.
    from qdash.workflow.engine.backend.fake import FakeBackend

    return FakeBackend(config)


# Each backend class module is imported when its backend is created, not when
# this registry is imported.
_BUILTIN_LOADERS: Final[Mapping[str, _BuiltinLoader]] = {
    "qubex": _load_qubex_backend,
    "fake": _load_fake_backend,
}

_registered: dict[str, _CheckedTarget] = {}
# Guards _registered so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


@dataclass(frozen=True)
class _PluginSource:
    """Where a non-built-in backend name comes from."""

    name: str
    origin: str
    load: Callable[[], object]


@dataclass(frozen=True)
class AdapterSpec:
    """A parsed ``"<module>:<attribute>"`` adapter reference."""

    module: str
    attribute: str

    def load(self) -> object:
        """Import the module and return the referenced attribute."""
        target: object = importlib.import_module(self.module)
        for part in self.attribute.split("."):
            try:
                target = getattr(target, part)
            except AttributeError as e:
                msg = f"Adapter '{self.module}:{self.attribute}' has no attribute {part!r}"
                raise BackendRegistrationError(msg) from e
        return target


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


def _is_dotted_identifier(path: str) -> bool:
    return all(part.isidentifier() and not keyword.iskeyword(part) for part in path.split("."))


def parse_adapter(backend: str, adapter: str) -> AdapterSpec:
    """Parse ``adapter`` as ``"<module.path>:<attribute.path>"`` or raise.

    Both sides are dotted Python identifiers, without empty segments or
    surrounding whitespace.
    """
    module, sep, attribute = adapter.partition(":")
    if not sep or not _is_dotted_identifier(module) or not _is_dotted_identifier(attribute):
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
    this is for tests and code that embeds QDash. Built-in names cannot be
    registered, and an existing registration is replaced only with ``overwrite=True``.
    """
    validate_backend_name(name)
    if name in _BUILTIN_LOADERS:
        msg = f"Backend {name!r} is built in and cannot be replaced"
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


def _plugin_sources() -> dict[str, _PluginSource]:
    """Collect registered and configured backends, rejecting conflicting names.

    Adapters are parsed here but imported only when their backend is created.
    """
    with _registry_lock:
        registered = dict(_registered)
    sources: dict[str, _PluginSource] = {
        name: _PluginSource(name=name, origin="register_backend()", load=lambda f=factory: f)
        for name, factory in registered.items()
    }
    for name, adapter in _configured_adapters().items():
        origin = f"backend.yaml adapter {adapter!r}"
        if name in _BUILTIN_LOADERS:
            msg = f"Backend {name!r} is built in; remove its {origin}"
            raise BackendRegistrationError(msg)
        validate_backend_name(name)
        spec = parse_adapter(name, adapter)
        existing = sources.get(name)
        if existing is not None:
            msg = f"Backend {name!r} {origin} conflicts with {existing.origin}"
            raise BackendRegistrationError(msg)
        sources[name] = _PluginSource(name=name, origin=origin, load=spec.load)
    return sources


def available_backends() -> tuple[str, ...]:
    """Return the built-in backend names followed by the plugin backend names in order."""
    return (*_BUILTIN_LOADERS, *sorted(_plugin_sources()))


def _load_plugin_target(source: _PluginSource) -> _CheckedTarget:
    try:
        target = source.load()
    except ImportError as e:
        msg = f"Backend {source.name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    return validate_backend_target(source.name, target)


def build_backend(
    name: str, config: Mapping[str, Any], *, mux_mapping: "MuxMapping | None" = None
) -> BaseBackend:
    """Create the backend registered as ``name``.

    Plugin backends are called with ``config`` alone; only the Qubex backend
    consumes ``mux_mapping``.
    """
    # Conflicts are checked even for built-ins, so a hijack attempt fails loudly.
    sources = _plugin_sources()
    builtin = _BUILTIN_LOADERS.get(name)
    if builtin is not None:
        return builtin(config, mux_mapping)
    source = sources.get(name)
    if source is None:
        available = ", ".join(repr(n) for n in (*_BUILTIN_LOADERS, *sorted(sources)))
        msg = f"Unsupported BACKEND: {name!r}. Available backends: {available}."
        raise ValueError(msg)
    instance = _load_plugin_target(source)(config)
    if not isinstance(instance, BaseBackend):
        msg = (
            f"Backend {name!r} factory from {source.origin} returned "
            f"{type(instance).__qualname__}, not a BaseBackend instance"
        )
        raise BackendRegistrationError(msg)
    return instance
