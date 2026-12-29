"""What the API may assume about the calibration backend a deployment runs on.

The API never imports a workflow backend, so it cannot ask one what it supports. This
module records, per backend name, the behavior that differs between backends on the API
side as a :class:`~qdash.plugin_sdk.BackendManifest` value: whether chips have a
configuration directory tree, how a new chip's directory is set up and its seed parameters
imported, whether a manual edit is written back to that tree's parameter YAML and
published to the config repository, whether the session takes the task's
``readout_duration``, which MUX layouts the backend can drive, which installed packages the
Agent may read, and the task catalog a plugin ships with its bundled tasks.

QDash core builds in no manifest. Manifests come from these sources in increasing
precedence:

1. The ``manifest`` of each ``BackendSpec`` of an installed ``qdash.plugins``
   plugin (see ``qdash.common.plugins``). The workspace plugins ``qdash-qubex`` and
   ``qdash-qubex-emulator`` publish the ``qubex`` and ``qubex_emulator`` manifests this
   way. A backend whose manifest two plugins publish is rejected.
2. An in-process :func:`register_backend_manifest` call.

Any other backend, such as a lab adapter enabled in ``plugins.yaml`` that publishes no
manifest, gets the defaults of ``BackendManifest``: its chips live only in
MongoDB and no Qubex assumption applies.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from qdash.common.config.plugins import get_default_backend
from qdash.common.plugins import iter_backend_specs, plugin_origin, validate_backend_name
from qdash.plugin_sdk import BackendManifest, ConfigSyncCapability
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility
from qdash.repository.backend_apply_lease import in_config_repository
from qdash.repository.plugin_services import ensure_server_services

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "BackendManifest",
    "chip_params_directory",
    "clear_backend_manifest_cache",
    "get_backend_manifest",
    "list_registered_backend_manifests",
    "manifest_in_config_repository",
    "register_backend_manifest",
]

_registered: dict[str, BackendManifest] = {}
# Guards _registered so registration and lookups may run on different threads.
_registry_lock = threading.Lock()


def _plugin_manifests(only: str | None = None) -> dict[str, BackendManifest]:
    """Return the manifest each ``qdash.plugins`` backend spec publishes, by name.

    With ``only``, the manifests of other backends are neither returned nor checked, so an
    incompatible manifest of one backend does not break the lookup of another. The plugin
    registry caches the loaded specs, so this does not import plugins again.

    QDash's server services are installed first, since a manifest's callbacks run plugin
    code that reaches them through ``qdash.plugin_sdk.get_services``.

    Raises:
        ValueError: Two plugins publish the manifest of the same backend.
        PluginCompatibilityError: A manifest's ``sdk_api_version`` is incompatible with
            this QDash's ``PLUGIN_SDK_API_VERSION``.
    """
    ensure_server_services()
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


def chip_params_directory(manifest: BackendManifest, config_base: Path, chip_id: str) -> Path:
    """Return ``chip_id``'s parameter directory under ``manifest``'s configuration tree.

    A backend with a ``seed_import`` capability places it through its
    ``params_dir_resolver``; any other backend uses ``<config_base>/<chip_id>/params``.
    ``chip_id`` must already be validated against path traversal.
    """
    if manifest.seed_import is not None:
        return manifest.seed_import.params_dir_resolver(config_base, chip_id)
    return config_base / chip_id / "params"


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
    with _registry_lock:
        _registered[manifest.name] = manifest


def clear_backend_manifest_cache() -> None:
    """Forget the in-process registrations.

    Plugin specs are cached by ``qdash.common.plugins``; clear them with
    ``clear_plugin_registry_cache``.
    """
    with _registry_lock:
        _registered.clear()


def manifest_in_config_repository(manifest: BackendManifest) -> bool:
    """Whether the backend keeps its parameter files in the configuration checkout.

    The workflow applies the same rule to the backend class.
    """
    return in_config_repository(manifest.get_capability(ConfigSyncCapability), manifest.config_tree)


def list_registered_backend_manifests() -> dict[str, BackendManifest]:
    """Return the manifest of every known backend, keyed by backend name.

    ``qdash.plugins`` manifests come first, then registrations, each registration
    replacing a manifest of the same name.
    """
    merged = _plugin_manifests()
    with _registry_lock:
        merged.update(_registered)
    return {name: merged[name] for name in sorted(merged)}


def get_backend_manifest(backend: str | None = None) -> BackendManifest:
    """Return the manifest of ``backend``, or of the deployment's default backend.

    ``qdash.plugins`` specs are loaded once per process by ``qdash.common.plugins``. Only the
    manifest of ``backend`` is checked, so another backend's incompatible manifest does not
    break this lookup. A backend without a manifest from any source is database-only: no
    configuration tree, no YAML write-back, no session-wide ``readout_duration``, and no MUX
    layout rule.
    """
    ensure_server_services()
    name = get_default_backend() if backend is None or backend == "" else backend
    with _registry_lock:
        registered = _registered.get(name)
    if registered is not None:
        return registered
    plugin_manifest = _plugin_manifests(only=name).get(name)
    if plugin_manifest is not None:
        return plugin_manifest
    return BackendManifest(name=name)
