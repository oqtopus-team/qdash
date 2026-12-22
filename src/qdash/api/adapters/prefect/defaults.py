"""Default Prefect implementations of the orchestrator ports.

Services take an orchestrator implementation as a constructor argument and fall back to these
factories. A service imports them inside the function that needs one, so importing a service
never loads Prefect, and ``qdash.api.services.orchestration`` stays free of adapter imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient
from qdash.api.adapters.prefect.flow_runs import PrefectFlowRunClient
from qdash.api.adapters.prefect.gateway import PrefectGateway
from qdash.api.adapters.prefect.schedules import PrefectScheduleClient

if TYPE_CHECKING:
    from qdash.api.services.orchestration import (
        DeploymentRegistrar,
        FlowDispatcher,
        FlowRunController,
        ScheduleOrchestrator,
    )


def default_flow_dispatcher() -> FlowDispatcher:
    """The Prefect implementation of ``FlowDispatcher``."""
    return PrefectGateway()


def default_deployment_registrar() -> DeploymentRegistrar:
    """The Prefect implementation of ``DeploymentRegistrar``."""
    return PrefectDeploymentClient()


def default_flow_run_controller() -> FlowRunController:
    """The Prefect implementation of ``FlowRunController``."""
    return PrefectFlowRunClient()


def default_schedule_orchestrator() -> ScheduleOrchestrator:
    """The Prefect implementation of ``ScheduleOrchestrator``."""
    return PrefectScheduleClient()
