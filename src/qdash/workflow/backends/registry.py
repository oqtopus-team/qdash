"""Contract-validated registry of calibration backends.

QDash owns the :class:`BaseBackend` contract; this module decides which
implementations may stand behind a backend name. Every backend is loaded from
an ``"<module>:<attribute>"`` adapter reference; QDash core builds in no backend.
The sources, in increasing precedence, are:

1. The ``BackendSpec`` entries of installed ``qdash.plugins`` plugins (see
   ``qdash.common.plugins``). The workspace plugins shipped with QDash provide their
   backends this way. Two plugins may not claim the same name.
2. An explicit ``adapter`` under ``backends.<name>`` in
   ``config/app/plugins.yaml``, or an in-process :func:`register_backend`
   call. Either replaces a plugin's backend of the same name, so a deployment can
   always override an installed package. ``plugins.yaml`` and
   :func:`register_backend` must not claim the same name.

Adapter values are parsed when the backends are listed, but their modules are
imported only when a backend is built or its class is read.

An adapter or registered target is either a concrete ``BaseBackend`` subclass
or a factory callable. QDash calls it with the session config mapping, adds
``mux_mapping=`` when the target declares a ``mux_mapping`` parameter, and
rejects any result that is not a ``BaseBackend`` instance. A target from a ``BackendSpec``
that declares a ``plugin_config`` keyword parameter also receives its plugin's
``plugins.yaml`` ``config``, validated into the plugin's ``config_schema``. A backend class whose
``sdk_api_version`` this QDash's ``PLUGIN_SDK_API_VERSION`` cannot honor is rejected
with ``BackendRegistrationError``.
"""

import importlib
import inspect
import keyword
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from typing_extensions import override

from qdash.common.config.plugins import get_default_backend, load_plugins_config
from qdash.common.plugins import is_valid_backend_name, iter_backend_specs, plugin_origin
from qdash.common.plugins.backend_names import invalid_backend_name_message
from qdash.common.plugins.targets import load_plugin_config
from qdash.plugin_sdk import BaseBackend, PluginCompatibilityError, WiringCapability
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility
from qdash.repository.plugin_services import ensure_server_services
from qdash.workflow.backends.adapters import resolve_backend_class_capability

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import PluginSpec

BackendFactory = Callable[[Mapping[str, Any]], BaseBackend]
"""A ``BaseBackend`` subclass or a callable that builds one from the session config."""

# A validated target whose result is checked when the backend is created.
_CheckedTarget = Callable[..., object]

_MUX_MAPPING_PARAMETER: Final = "mux_mapping"
_PLUGIN_CONFIG_PARAMETER: Final = "plugin_config"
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
    plugin: "PluginSpec | None" = None
    """The ``qdash.plugins`` plugin that contributes the backend, whose config it gets."""


def validate_backend_name(name: str) -> str:
    """Return ``name`` if it is a valid backend name, else raise ``BackendRegistrationError``.

    A backend name is a lowercase identifier: a lowercase letter followed by
    lowercase letters, digits, or underscores.
    """
    if not is_valid_backend_name(name):
        raise BackendRegistrationError(invalid_backend_name_message(name))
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


def _check_backend_sdk_api(name: str, backend_cls: type[BaseBackend]) -> None:
    """Raise ``BackendRegistrationError`` if QDash cannot honor ``backend_cls.sdk_api_version``."""
    try:
        check_sdk_api_compatibility(
            backend_cls.sdk_api_version,
            plugin_name=f"{name} ({backend_cls.__module__}.{backend_cls.__qualname__})",
        )
    except PluginCompatibilityError as e:
        raise BackendRegistrationError(str(e)) from e


def validate_backend_target(name: str, target: object) -> _CheckedTarget:
    """Return ``target`` if it can stand behind a backend name.

    A class must be a concrete ``BaseBackend`` subclass whose ``sdk_api_version`` this
    QDash honors. Any other callable is a factory whose result is checked when the
    backend is created.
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
        _check_backend_sdk_api(name, target)
        return target
    if callable(target):
        return target
    msg = f"Backend {name!r} target {target!r} is neither a BaseBackend subclass nor a callable"
    raise BackendRegistrationError(msg)


def register_backend(name: str, target: BackendFactory, *, overwrite: bool = False) -> None:
    """Register a backend under ``name`` for this process.

    Deployments enable a backend with an ``adapter`` in ``config/app/plugins.yaml``
    or by installing a ``qdash.plugins`` plugin that contributes it; this is for
    tests and code that embeds QDash. A registration replaces a plugin's backend of
    the same name, and an existing registration is replaced only with
    ``overwrite=True``.
    """
    validate_backend_name(name)
    factory = validate_backend_target(name, target)
    with _registry_lock:
        if name in _registered and not overwrite:
            msg = f"Backend {name!r} is already registered; pass overwrite=True to replace it"
            raise BackendRegistrationError(msg)
        _registered[name] = factory


def _configured_adapters() -> dict[str, str]:
    """Return the ``adapter`` of each ``plugins.yaml`` entry that sets one."""
    return {
        name: definition.adapter
        for name, definition in load_plugins_config().backends.items()
        if definition.adapter is not None
    }


def _adapter_source(
    name: str, adapter: str, origin: str, plugin: "PluginSpec | None" = None
) -> _BackendSource:
    spec = parse_adapter(name, adapter)
    return _BackendSource(name=name, origin=origin, load=spec.load, adapter=spec, plugin=plugin)


def _plugin_sources() -> dict[str, _BackendSource]:
    """Return a source for each backend a ``qdash.plugins`` plugin contributes.

    Adapters are parsed but not imported. A name two plugins claim is rejected.
    """
    sources: dict[str, _BackendSource] = {}
    for spec, backend in iter_backend_specs():
        origin = f"{plugin_origin(spec)} backend spec"
        claimed = sources.get(backend.name)
        if claimed is not None:
            msg = f"Backend {backend.name!r} is claimed by the {claimed.origin} and the {origin}"
            raise BackendRegistrationError(msg)
        sources[backend.name] = _adapter_source(backend.name, backend.adapter, origin, spec)
    return sources


def _backend_sources() -> dict[str, _BackendSource]:
    """Collect every backend source, rejecting conflicting names.

    ``plugins.yaml`` adapters and ``register_backend()`` targets replace the backends
    of ``qdash.plugins`` plugins, and must not claim the same name as each other.
    Adapters are parsed here but imported only when their backend is created.
    """
    sources = _plugin_sources()
    with _registry_lock:
        registered = dict(_registered)
    for name, factory in registered.items():
        sources[name] = _BackendSource(
            name=name, origin="register_backend()", load=lambda f=factory: f
        )
    for name, adapter in _configured_adapters().items():
        validate_backend_name(name)
        origin = f"plugins.yaml adapter {adapter!r}"
        source = _adapter_source(name, adapter, origin)
        if name in registered:
            msg = f"Backend {name!r} {origin} conflicts with register_backend()"
            raise BackendRegistrationError(msg)
        sources[name] = source
    return sources


def _ordered_names(sources: Mapping[str, _BackendSource]) -> tuple[str, ...]:
    return tuple(sorted(sources))


def available_backends() -> tuple[str, ...]:
    """Return the name of every discovered backend, in alphabetical order."""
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


def _accepts_keyword(target: _CheckedTarget, name: str) -> bool:
    """Return whether ``target`` declares a parameter ``name`` it can take by keyword."""
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(name)
    return parameter is not None and parameter.kind in _KEYWORD_PARAMETER_KINDS


def _instantiate(
    source: _BackendSource, config: Mapping[str, Any], mux_mapping: "MuxMapping | None"
) -> object:
    target = _load_target(source)
    keywords: dict[str, object] = {}
    if _accepts_keyword(target, _MUX_MAPPING_PARAMETER):
        keywords[_MUX_MAPPING_PARAMETER] = mux_mapping
    if source.plugin is not None and _accepts_keyword(target, _PLUGIN_CONFIG_PARAMETER):
        keywords[_PLUGIN_CONFIG_PARAMETER] = load_plugin_config(source.plugin)
    return target(config, **keywords)


def backend_class(name: str | None = None) -> type[BaseBackend]:
    """The class whose class-level hooks describe backend ``name``, without building it.

    ``name`` defaults to the deployment's default backend. A name served by a
    factory, or not configured at all, gets ``BaseBackend`` and so its default
    hooks; ``build_backend`` still rejects an unknown name when the run connects.
    QDash's server services are installed first, since loading the class imports the
    plugin's module.
    """
    ensure_server_services()
    if name is None:
        name = get_default_backend()
    source = _backend_sources().get(name)
    if source is None:
        return BaseBackend
    target = _load_target(source)
    if isinstance(target, type) and issubclass(target, BaseBackend):
        return target
    return BaseBackend


def resource_wiring_path(chip_id: str, backend_name: str | None = None) -> "Path | None":
    """The chip's ``wiring.yaml`` that execution locks read, for backend ``backend_name``.

    ``backend_name`` defaults to the deployment's default backend. The API reserves a
    run's hardware scope from the wiring of the run's ``backend_name`` parameter, or of
    the default backend when the run names none, so the workflow resolves the same file
    to check that its claim fits the reservation. Only that backend is loaded: a worker
    whose environment lacks another backend's adapter, such as the default backend's
    on a separate work pool, still resolves the wiring of the backend it runs.
    """
    wiring = resolve_backend_class_capability(backend_class(backend_name), WiringCapability)
    return None if wiring is None else wiring.resource_wiring_path(chip_id.strip())


def build_backend(
    name: str, config: Mapping[str, Any], *, mux_mapping: "MuxMapping | None" = None
) -> BaseBackend:
    """Create the backend registered as ``name``.

    The target is called with ``config``, plus ``mux_mapping`` when it declares
    a ``mux_mapping`` parameter and, for a plugin's backend, ``plugin_config`` when it
    declares a ``plugin_config`` parameter. An ``ImportError`` from loading or calling the
    target propagates unchanged; a plugin with an optional dependency raises its
    own install guidance. QDash's server services are installed first, so the
    backend can reach them through ``qdash.plugin_sdk.get_services``.
    """
    ensure_server_services()
    # Every source is collected, so a conflicting configuration fails loudly
    # even when an unrelated backend is selected.
    sources = _backend_sources()
    source = sources.get(name)
    if source is None:
        available = ", ".join(repr(n) for n in _ordered_names(sources))
        msg = f"Unsupported BACKEND: {name!r}. Available backends: {available}."
        raise ValueError(msg)
    instance = _instantiate(source, config, mux_mapping)
    if not isinstance(instance, BaseBackend):
        msg = (
            f"Backend {name!r} factory from {source.origin} returned "
            f"{type(instance).__qualname__}, not a BaseBackend instance"
        )
        raise BackendRegistrationError(msg)
    # A class target was checked when it loaded; a factory's result is checked here.
    _check_backend_sdk_api(name, type(instance))
    return instance
