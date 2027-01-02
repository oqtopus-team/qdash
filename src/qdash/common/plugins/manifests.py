"""The manifest of each calibration backend, for the API and the workflow alike.

Both layers look a :class:`~qdash.plugin_sdk.BackendManifest` up here, so what the API previews
from a manifest is what the worker runs. Manifests come from these sources in increasing
precedence:

1. The ``manifest`` of each ``BackendSpec`` of an installed ``qdash.plugins`` plugin. A
   backend whose manifest two plugins publish is rejected.
2. An in-process :func:`register_backend_manifest` call.

A manifest whose ``sdk_api_version`` this QDash cannot honor is refused. A backend without a
manifest gets the defaults of ``BackendManifest``. Nothing here imports an adapter.
"""

from __future__ import annotations

from qdash.common.plugins.backend_names import validate_backend_name
from qdash.common.plugins.registry import iter_backend_specs, plugin_origin
from qdash.plugin_sdk import BackendManifest
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility

__all__ = [
    "clear_backend_manifest_cache",
    "get_backend_manifest",
    "list_registered_backend_manifests",
    "register_backend_manifest",
]

_registered: dict[str, BackendManifest] = {}


def _plugin_manifests(only: str | None = None) -> dict[str, BackendManifest]:
    """Return the manifest each ``qdash.plugins`` backend spec publishes, by name.

    With ``only``, the manifests of other backends are neither returned nor checked, so an
    incompatible manifest of one backend does not break the lookup of another. The plugin
    registry caches the loaded specs, so this does not import plugins again.

    Raises:
        ValueError: Two plugins publish the manifest of the same backend.
        PluginCompatibilityError: A manifest's ``sdk_api_version`` is incompatible with
            this QDash's ``PLUGIN_SDK_API_VERSION``.
    """
    found: dict[str, BackendManifest] = {}
    origins: dict[str, str] = {}
    for spec, backend in iter_backend_specs():
        manifest = backend.manifest
        if manifest is None or (only is not None and backend.name != only):
            continue
        name = backend.name
        origin = plugin_origin(spec)
        if name in found:
            msg = f"Backend manifest {name!r} is published by the {origins[name]} and the {origin}"
            raise ValueError(msg)
        check_sdk_api_compatibility(manifest.sdk_api_version, plugin_name=f"{name} ({origin})")
        found[name] = manifest
        origins[name] = origin
    return found


def register_backend_manifest(manifest: BackendManifest) -> None:
    """Register ``manifest`` for this process, replacing any other source of its name.

    Deployments publish manifests from the ``BackendSpec`` of a ``qdash.plugins``
    plugin; this is for tests and code that embeds QDash.

    Raises:
        TypeError: ``manifest`` is not a ``BackendManifest``.
        ValueError: ``manifest.name`` is not a valid backend name.
        PluginCompatibilityError: The manifest's ``sdk_api_version`` is incompatible with
            this QDash's ``PLUGIN_SDK_API_VERSION``.
    """
    if not isinstance(manifest, BackendManifest):
        msg = f"Expected BackendManifest, got {type(manifest).__name__}"
        raise TypeError(msg)
    validate_backend_name(manifest.name)
    check_sdk_api_compatibility(manifest.sdk_api_version, plugin_name=manifest.name)
    _registered[manifest.name] = manifest


def clear_backend_manifest_cache() -> None:
    """Forget the in-process registrations.

    Plugin specs are cached by the plugin registry; clear them with
    ``clear_plugin_registry_cache``.
    """
    _registered.clear()


def list_registered_backend_manifests() -> dict[str, BackendManifest]:
    """Return the manifest of every known backend, keyed by backend name.

    ``qdash.plugins`` manifests come first, then registrations, each registration
    replacing a manifest of the same name.

    Raises:
        ValueError: Two plugins publish the manifest of the same backend.
        PluginCompatibilityError: A plugin's manifest needs an incompatible SDK.
    """
    merged = _plugin_manifests() | _registered
    return {name: merged[name] for name in sorted(merged)}


def get_backend_manifest(name: str) -> BackendManifest:
    """Return the manifest of backend ``name``.

    Only that backend's manifest is checked, so another backend's incompatible manifest does
    not break this lookup. A backend without a manifest from any source gets the defaults of
    ``BackendManifest``.

    Raises:
        ValueError: Two plugins publish the manifest of ``name``.
        PluginCompatibilityError: The manifest needs an incompatible SDK.
    """
    registered = _registered.get(name)
    if registered is not None:
        return registered
    return _plugin_manifests(only=name).get(name, BackendManifest(name=name))
