"""Contract-validated registry of calibration backends.

QDash owns the :class:`BaseBackend` contract; this module decides which
implementations may stand behind a backend name. Every backend is loaded from
an ``"<module>:<attribute>"`` adapter reference, taken from these sources in
increasing precedence:

1. The built-in default for ``fake``.
2. ``qdash.backends`` entry points of installed packages, named after the
   backend, such as
   ``qibocal_emulator = "qdash_qibocal_emulator.backend:QibocalEmulatorBackend"``.
   The default workspace plugin ``qdash-qubex`` provides ``qubex`` this way.
   An entry point may not claim a built-in name, and two entry points may not
   claim the same name.
3. An explicit ``adapter`` under ``backends.<name>`` in
   ``config/app/backend.yaml``, or an in-process :func:`register_backend`
   call. Either replaces an entry point of the same name, so a deployment can
   always override an installed package. ``backend.yaml`` and
   :func:`register_backend` must not claim the same name.

Entry point and adapter values are parsed when the backends are listed, but
their modules are imported only when a backend is built or its class is read.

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
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import TYPE_CHECKING, Any, Final

from typing_extensions import override

from qdash.common.config.backend import get_default_backend, load_backend_config
from qdash.plugin_sdk import BaseBackend

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.mux_mapping import MuxMapping

BackendFactory = Callable[[Mapping[str, Any]], BaseBackend]
"""A ``BaseBackend`` subclass or a callable that builds one from the session config."""

# A validated target whose result is checked when the backend is created.
_CheckedTarget = Callable[..., object]

ENTRY_POINT_GROUP: Final = "qdash.backends"
"""The entry point group through which an installed package provides backends."""

_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")

# Adapters for the built-in names when backend.yaml gives none. Each module is
# imported when its backend is created, not when this registry is imported.
_DEFAULT_ADAPTER_SPECS: Final[Mapping[str, str]] = {
    "fake": "qdash.workflow.backends.fake:FakeBackend",
}

# Replaces an ImportError raised while loading or constructing an adapter whose
# dependency is an optional install. qdash-qubex installs without the qubex library
# unless its backend extra (qdash-workflow's qubex extra) is selected.
_MISSING_DEPENDENCY_HINTS: Final[Mapping[str, str]] = {
    "qdash_qubex.backend:QubexBackend": (
        "QubexBackend is not available. Did you install qubex? "
        "Install qdash-qubex with its backend extra (qdash-workflow's qubex extra)."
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

    Deployments enable a backend with an ``adapter`` in ``config/app/backend.yaml``
    or by installing a package with a ``qdash.backends`` entry point; this is for
    tests and code that embeds QDash. A registration replaces an entry point of
    the same name. The built-in names are configured only through
    ``backend.yaml``, and an existing registration is replaced only with
    ``overwrite=True``.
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


def _entry_point_origin(entry_point: EntryPoint) -> str:
    """Describe ``entry_point`` with the distribution that declares it, for error messages."""
    dist = entry_point.dist
    declared_by = f"distribution {dist.name!r}" if dist is not None else "an unknown distribution"
    return f"{ENTRY_POINT_GROUP} entry point {entry_point.value!r} from {declared_by}"


def _entry_point_source(name: str, entry_point: EntryPoint) -> _BackendSource:
    origin = _entry_point_origin(entry_point)
    try:
        return _adapter_source(name, entry_point.value, origin)
    except BackendRegistrationError as e:
        msg = f"{e} (declared by the {origin})"
        raise BackendRegistrationError(msg) from e


def _entry_point_sources() -> dict[str, _BackendSource]:
    """Return a source for each ``qdash.backends`` entry point, without importing it."""
    claims: defaultdict[str, list[EntryPoint]] = defaultdict(list)
    for entry_point in entry_points(group=ENTRY_POINT_GROUP):
        try:
            name = validate_backend_name(entry_point.name)
        except BackendRegistrationError as e:
            msg = f"{e} (declared by the {_entry_point_origin(entry_point)})"
            raise BackendRegistrationError(msg) from e
        claims[name].append(entry_point)
    sources: dict[str, _BackendSource] = {}
    for name, claimants in claims.items():
        if name in _DEFAULT_ADAPTER_SPECS:
            origin = _entry_point_origin(claimants[0])
            msg = f"Backend {name!r} is built in; the {origin} cannot claim it"
            raise BackendRegistrationError(msg)
        if len(claimants) > 1:
            listed = "; ".join(_entry_point_origin(entry_point) for entry_point in claimants)
            msg = f"Backend {name!r} is claimed by several entry points: {listed}"
            raise BackendRegistrationError(msg)
        sources[name] = _entry_point_source(name, claimants[0])
    return sources


def _backend_sources() -> dict[str, _BackendSource]:
    """Collect every backend source, rejecting conflicting names.

    ``qdash.backends`` entry points add names beside the built-in defaults.
    ``backend.yaml`` adapters and ``register_backend()`` targets replace both,
    and must not claim the same name as each other. Adapters are parsed here but
    imported only when their backend is created.
    """
    sources = {
        name: _adapter_source(name, adapter, f"default adapter {adapter!r}")
        for name, adapter in _DEFAULT_ADAPTER_SPECS.items()
    }
    sources.update(_entry_point_sources())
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
        return validate_backend_target(source.name, target)
    except ImportError as e:
        msg = f"Backend {source.name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    except BackendRegistrationError as e:
        msg = f"{e} (from {source.origin})"
        raise BackendRegistrationError(msg) from e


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
