"""What the API may assume about the calibration backend a deployment runs on.

The API never imports a workflow backend, so it cannot ask one what it supports. This
module records, per backend name, the behavior that differs between backends on the API
side as a :class:`~qdash.plugin_sdk.BackendManifest` value: whether chips have a
configuration directory tree (the ``qubex-config`` layout), whether a manual edit is
written back to that tree's parameter YAML and published to the config repository,
whether the session takes the task's ``readout_duration``, which MUX layouts the backend
can drive, and which installed packages the Agent may read.

Manifests come from these sources in increasing precedence:

1. The built-in ``qubex`` and ``fake`` manifests.
2. ``qdash.manifests`` entry points of installed packages, named after the
   backend, such as ``my_lab = "my_lab.manifest:MANIFEST"``. The entry point
   names a ``BackendManifest`` instance or a callable that returns one without
   arguments. An entry point may not claim a built-in name, and two entry points may not
   claim the same name.
3. An in-process :func:`register_backend_manifest` call.

Any other backend, such as a lab adapter enabled in ``backend.yaml`` that publishes no
manifest, gets the defaults of ``BackendManifest``: its chips live only in
MongoDB and no Qubex assumption applies.
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from typing import Final

from qdash.backends.qubex.mux_mapping import qubex_mux_mapping_errors
from qdash.backends.qubex.paths import qubex_wiring_path, resolve_qubex_config_dir
from qdash.common.config.backend import get_default_backend
from qdash.plugin_sdk import BackendManifest

__all__ = [
    "FAKE",
    "MANIFEST_ENTRY_POINT_GROUP",
    "QUBEX",
    "BackendManifest",
    "clear_backend_manifest_cache",
    "get_backend_manifest",
    "list_registered_backend_manifests",
    "register_backend_manifest",
]

MANIFEST_ENTRY_POINT_GROUP: Final[str] = "qdash.manifests"
"""The entry point group through which an installed package publishes a backend manifest."""

QUBEX = BackendManifest(
    name="qubex",
    label="Qubex",
    config_tree=True,
    parameter_yaml_sync=True,
    session_readout_duration=True,
    source_dependencies=("qubex", "qubecalib"),
    mux_mapping_validator=qubex_mux_mapping_errors,
    mux_layout_requirement=(
        "Qubex requires every qubit to be in a MUX, and MUX N to list qubits "
        "4N, 4N+1, 4N+2, 4N+3 in this order"
    ),
    config_tree_resolver=resolve_qubex_config_dir,
    wiring_path_resolver=qubex_wiring_path,
)
# The fake backend simulates Qubex from the same configuration tree, but its results are
# never written back to the tree or published, and it drives any MUX layout.
FAKE = BackendManifest(
    name="fake",
    config_tree=True,
    session_readout_duration=True,
    source_dependencies=("qubex", "qubecalib"),
    config_tree_resolver=resolve_qubex_config_dir,
    wiring_path_resolver=qubex_wiring_path,
)
_BUILTIN: Final[dict[str, BackendManifest]] = {
    manifest.name: manifest for manifest in (QUBEX, FAKE)
}

# The rule of ``validate_backend_name`` in ``qdash.workflow.backends.registry``, which the
# API cannot import.
_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")

_registered: dict[str, BackendManifest] = {}
# Guards _registered so registration and lookups may run on different threads.
_registry_lock = threading.Lock()


def _check_backend_name(name: object) -> str:
    """Return ``name`` if it is a valid backend name, else raise ``ValueError``."""
    if not isinstance(name, str) or _BACKEND_NAME_PATTERN.fullmatch(name) is None:
        msg = (
            f"Invalid backend name {name!r}: a backend name must be a lowercase "
            "identifier such as 'my_backend'"
        )
        raise ValueError(msg)
    return name


def _entry_point_origin(entry_point: EntryPoint) -> str:
    """Describe ``entry_point`` with the distribution that declares it, for error messages."""
    dist = entry_point.dist
    declared_by = f"distribution {dist.name!r}" if dist is not None else "an unknown distribution"
    return f"{MANIFEST_ENTRY_POINT_GROUP} entry point {entry_point.value!r} from {declared_by}"


@cache
def _entry_points_by_name() -> dict[str, EntryPoint]:
    """Return the manifest entry point of each backend, without importing it.

    Raises:
        ValueError: An entry point has an invalid backend name or claims a built-in
            backend, or several claim one name.
    """
    claims: defaultdict[str, list[EntryPoint]] = defaultdict(list)
    for entry_point in entry_points(group=MANIFEST_ENTRY_POINT_GROUP):
        try:
            name = _check_backend_name(entry_point.name)
        except ValueError as e:
            msg = f"{e} (declared by the {_entry_point_origin(entry_point)})"
            raise ValueError(msg) from e
        claims[name].append(entry_point)
    found: dict[str, EntryPoint] = {}
    for name, claimants in claims.items():
        if name in _BUILTIN:
            origin = _entry_point_origin(claimants[0])
            msg = f"Backend manifest {name!r} is built in; the {origin} cannot claim it"
            raise ValueError(msg)
        if len(claimants) > 1:
            listed = "; ".join(_entry_point_origin(entry_point) for entry_point in claimants)
            msg = f"Backend manifest {name!r} is claimed by several entry points: {listed}"
            raise ValueError(msg)
        found[name] = claimants[0]
    return found


@cache
def _load_entry_point(name: str) -> BackendManifest:
    """Load and check the manifest that backend ``name``'s entry point publishes.

    Raises:
        ImportError: The entry point's module cannot be imported, or its factory raised
            ``ImportError``.
        RuntimeError: The entry point's factory raised another exception.
        TypeError: The entry point names neither a manifest nor a callable returning one.
        ValueError: The manifest carries another backend's name.
    """
    entry_point = _entry_points_by_name()[name]
    origin = _entry_point_origin(entry_point)
    try:
        target = entry_point.load()
    except (ImportError, AttributeError) as e:
        msg = f"Backend manifest {name!r} could not be loaded from the {origin}"
        raise ImportError(msg) from e
    manifest = target
    if not isinstance(manifest, BackendManifest) and callable(manifest):
        try:
            manifest = manifest()
        except ImportError as e:
            msg = f"Backend manifest {name!r} factory from the {origin} failed to import"
            raise ImportError(msg) from e
        except Exception as e:
            msg = f"Backend manifest {name!r} factory from the {origin} raised {e!r}"
            raise RuntimeError(msg) from e
    if not isinstance(manifest, BackendManifest):
        msg = (
            f"Backend manifest {name!r} from the {origin} is "
            f"{type(manifest).__name__}, not a BackendManifest or a callable "
            "returning one"
        )
        raise TypeError(msg)
    if manifest.name != name:
        msg = (
            f"Backend manifest from the {origin} is named {manifest.name!r}, "
            f"but the entry point is named {name!r}"
        )
        raise ValueError(msg)
    return manifest


def register_backend_manifest(manifest: BackendManifest) -> None:
    """Register ``manifest`` for this process, replacing any other source of its name.

    Deployments publish manifests through a ``qdash.manifests`` entry point;
    this is for tests and code that embeds QDash.

    Raises:
        TypeError: ``manifest`` is not a ``BackendManifest``.
        ValueError: ``manifest.name`` is not a valid backend name.
    """
    if not isinstance(manifest, BackendManifest):
        msg = f"Expected BackendManifest, got {type(manifest).__name__}"
        raise TypeError(msg)
    _check_backend_name(manifest.name)
    with _registry_lock:
        _registered[manifest.name] = manifest


def clear_backend_manifest_cache() -> None:
    """Forget registrations and loaded entry points, so the next lookup rediscovers them."""
    with _registry_lock:
        _registered.clear()
    _entry_points_by_name.cache_clear()
    _load_entry_point.cache_clear()


def list_registered_backend_manifests() -> dict[str, BackendManifest]:
    """Return the manifest of every known backend, keyed by backend name.

    Built-in manifests come first, then entry points, then registrations, each later
    source replacing an earlier one of the same name. Every entry point is loaded.
    """
    merged = dict(_BUILTIN)
    for name in sorted(_entry_points_by_name()):
        merged[name] = _load_entry_point(name)
    with _registry_lock:
        merged.update(_registered)
    return merged


def get_backend_manifest(backend: str | None = None) -> BackendManifest:
    """Return the manifest of ``backend``, or of the deployment's default backend.

    Only the entry point of the requested backend is loaded. A backend without a
    manifest from any source is database-only: no configuration tree, no YAML
    write-back, no session-wide ``readout_duration``, and no MUX layout rule.
    """
    name = get_default_backend() if backend is None or backend == "" else backend
    with _registry_lock:
        registered = _registered.get(name)
    if registered is not None:
        return registered
    builtin = _BUILTIN.get(name)
    if builtin is not None:
        return builtin
    if name in _entry_points_by_name():
        return _load_entry_point(name)
    return BackendManifest(name=name)
