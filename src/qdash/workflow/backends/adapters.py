"""The narrow views core hands plugin backends instead of its own mutable objects.

A backend sees an execution through :class:`~qdash.plugin_sdk.ExecutionConfigProtocol`, so core
passes an immutable :class:`ExecutionConfigView` of the five contract fields rather than its
``CalibConfig``; internal fields such as the MUX mapping or run defaults stay out of reach and
can change without breaking plugins. :func:`resolve_backend_capability` looks a capability up
on the backend instance first and on its published manifest second.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from qdash.common.plugins import iter_backend_specs
from qdash.plugin_sdk import BackendCapability

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.config import CalibConfig

__all__ = ["ExecutionConfigView", "resolve_backend_capability", "to_execution_config_view"]

_CapabilityT = TypeVar("_CapabilityT", bound=BackendCapability)


@dataclass(frozen=True)
class ExecutionConfigView:
    """The calibration execution as ``ExecutionConfigProtocol`` describes it, read-only."""

    username: str
    chip_id: str
    calib_data_path: str
    execution_id: str
    project_id: str | None = None


def to_execution_config_view(config: CalibConfig) -> ExecutionConfigView:
    """The read-only view of ``config`` a backend's ``prepare_for_execution`` receives."""
    return ExecutionConfigView(
        username=config.username,
        chip_id=config.chip_id,
        calib_data_path=config.calib_data_path,
        execution_id=config.execution_id,
        project_id=config.project_id,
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
    for _, spec in iter_backend_specs():
        if spec.name == backend.name and spec.manifest is not None:
            return spec.manifest.get_capability(capability_type)
    return None
