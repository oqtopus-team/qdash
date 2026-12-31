"""The narrow views core hands plugin backends instead of its own mutable objects.

A backend sees an execution through :class:`~qdash.plugin_sdk.ExecutionConfigProtocol`, so core
passes an immutable :class:`ExecutionConfigView` of the contract fields rather than its
``ExecutionConfig``; internal fields such as the MUX mapping or run defaults stay out of reach and
can change without breaking plugins. :func:`resolve_backend_capability` looks a capability up
on the backend instance first and on its published manifest second;
:func:`resolve_backend_class_capability` does the same for a backend class before any instance
exists. :func:`run_before_task_hook` runs a backend's pre-measurement check, and
:func:`backend_shared_resource` reports the shared-resource lease a backend declares.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from qdash.common.plugins import iter_backend_specs
from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BeforeTaskRunHook,
    ConfigSyncCapability,
    ParameterExportCapability,
    SharedResourceCapability,
    WiringCapability,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import ParamsUpdater
    from qdash.workflow.execution.config import ExecutionConfig

__all__ = [
    "ExecutionConfigView",
    "backend_config_sync",
    "backend_params_updater",
    "backend_shared_resource",
    "resolve_backend_capability",
    "resolve_backend_class_capability",
    "resource_wiring_path",
    "run_before_task_hook",
    "synced_config_capability",
    "synced_config_root",
    "to_execution_config_view",
]

_CapabilityT = TypeVar("_CapabilityT", bound=BackendCapability)


@dataclass(frozen=True)
class ExecutionConfigView:
    """The calibration execution as ``ExecutionConfigProtocol`` describes it, read-only."""

    username: str
    chip_id: str
    calib_data_path: str
    execution_id: str
    project_id: str | None = None
    shared_data_dir: str = ""


def to_execution_config_view(config: ExecutionConfig) -> ExecutionConfigView:
    """The read-only view of ``config`` a backend's ``prepare_for_execution`` receives."""
    return ExecutionConfigView(
        username=config.username,
        chip_id=config.chip_id,
        calib_data_path=config.calib_data_path,
        execution_id=config.execution_id,
        project_id=config.project_id,
        shared_data_dir=config.shared_data_dir,
    )


def resolve_backend_capability(
    backend: BaseBackend, capability_type: type[_CapabilityT]
) -> _CapabilityT | None:
    """Return ``backend``'s capability of ``capability_type``, or ``None`` without one.

    A capability the instance reports through ``get_capability`` wins; otherwise the
    capability listed on the manifest of the plugin ``BackendSpec`` named ``backend.name``.
    """
    capability = backend.get_capability(capability_type)
    if capability is not None:
        return capability
    return _manifest_capability(backend.name, capability_type)


def resolve_backend_class_capability(
    backend_cls: type[BaseBackend], capability_type: type[_CapabilityT]
) -> _CapabilityT | None:
    """Return the capability of ``capability_type`` that ``backend_cls`` offers without an instance.

    A capability listed in the class-level ``capabilities`` wins; otherwise the capability
    listed on the manifest of the plugin ``BackendSpec`` named ``backend_cls.name``. A
    capability the backend builds per instance in ``get_capabilities`` is not visible here.
    """
    for capability in backend_cls.capabilities:
        if isinstance(capability, capability_type):
            return capability
    return _manifest_capability(backend_cls.name, capability_type)


def _manifest_capability(name: str, capability_type: type[_CapabilityT]) -> _CapabilityT | None:
    for _, spec in iter_backend_specs():
        if spec.name == name and spec.manifest is not None:
            return spec.manifest.get_capability(capability_type)
    return None


def backend_params_updater(backend: BaseBackend, chip_id: str | None) -> ParamsUpdater | None:
    """The writer for ``backend``'s parameter files of ``chip_id``, or ``None`` without one."""
    parameter_export = resolve_backend_capability(backend, ParameterExportCapability)
    return None if parameter_export is None else parameter_export.create_params_updater(chip_id)


def backend_shared_resource(backend: object) -> SharedResourceCapability | None:
    """The shared-resource lease ``backend`` declares, or ``None`` without one.

    The capability describes a lease the backend acquires and releases itself; core only
    reads it to report which physical resources the backend claims. A stand-in session
    object that is not a ``BaseBackend`` declares no lease.
    """
    if not isinstance(backend, BaseBackend):
        return None
    return resolve_backend_capability(backend, SharedResourceCapability)


def backend_config_sync(backend_cls: type[BaseBackend]) -> ConfigSyncCapability | None:
    """The capability GitHub pull and push use for ``backend_cls``, or ``None`` when it does not sync.

    Runs on the backend sync the configuration repository only when this is not ``None``; its
    ``synced_config_root()`` then names the checkout.
    """
    config_sync = resolve_backend_class_capability(backend_cls, ConfigSyncCapability)
    if config_sync is None or config_sync.synced_config_root() is None:
        return None
    return config_sync


def synced_config_capability(backend_name: str | None = None) -> ConfigSyncCapability | None:
    """How ``backend_name`` syncs its configuration files with GitHub.

    ``backend_name`` defaults to the deployment's default backend. Returns ``None``
    when the backend syncs no configuration.
    """
    # Imported here because the registry imports this module.
    from qdash.workflow.backends.registry import backend_class

    return backend_config_sync(backend_class(backend_name))


def synced_config_root(backend_name: str | None = None) -> Path | None:
    """The configuration repository checkout ``backend_name`` syncs, or ``None`` without one."""
    config_sync = synced_config_capability(backend_name)
    return None if config_sync is None else config_sync.synced_config_root()


def resource_wiring_path(chip_id: str, backend_name: str | None = None) -> Path | None:
    """The chip's ``wiring.yaml`` that execution locks read, for backend ``backend_name``.

    ``backend_name`` defaults to the deployment's default backend. The API reserves a
    run's hardware scope from the wiring of the run's ``backend_name`` parameter, or of
    the default backend when the run names none, so the workflow resolves the same file
    to check that its claim fits the reservation. Only that backend is loaded: a worker
    whose environment lacks another backend's adapter, such as the default backend's
    on a separate work pool, still resolves the wiring of the backend it runs.
    """
    # Imported here because the registry imports this module.
    from qdash.workflow.backends.registry import backend_class

    wiring = resolve_backend_class_capability(backend_class(backend_name), WiringCapability)
    return None if wiring is None else wiring.resource_wiring_path(chip_id.strip())


def run_before_task_hook(backend: object, task_name: str, qid: str) -> None:
    """Run ``backend``'s check just before task ``task_name`` measures ``qid``.

    The check is the ``BeforeTaskRunHook`` of a ``BaseBackend``. A backend written against
    ``qdash-plugin-sdk`` 1.0.0 may instead override ``before_task_run`` on the backend itself,
    which the SDK no longer declares; that method still runs, as it does for a stand-in session
    object that is not a ``BaseBackend``.
    """
    if isinstance(backend, BaseBackend):
        hook = resolve_backend_capability(backend, BeforeTaskRunHook)
        if hook is not None:
            hook.before_task_run(task_name, qid)
            return
    legacy_hook = getattr(backend, "before_task_run", None)
    if callable(legacy_hook):
        legacy_hook(task_name, qid)
