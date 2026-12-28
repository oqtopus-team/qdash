"""Providers of the chip, device topology, cryostat, and cool-down services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_calibration_note_repository,
    get_chip_repository,
    get_cooldown_repository,
    get_cooldown_wiring_event_repository,
    get_cryostat_repository,
    get_execution_counter_repository,
    get_execution_history_repository,
    get_task_result_repository,
)
from qdash.api.services.chip import ChipConfigSetup, ChipService
from qdash.api.services.cooldown_service import CooldownService
from qdash.api.services.cooldown_wiring_event_service import CooldownWiringEventService
from qdash.api.services.cryostat_service import CryostatService
from qdash.api.services.device_topology_service import DeviceTopologyService
from qdash.repository import MongoChipAdminRepository


def get_chip_config_setup() -> ChipConfigSetup:
    """Get the service that creates new chips' configuration directories.

    Not cached: the configuration tree is resolved per request, so a mount
    that appears after startup is picked up.
    """
    return ChipConfigSetup()


@cached_dependency_provider
def get_chip_service() -> ChipService:
    """Get the chip service instance.

    Returns
    -------
    ChipService
        The chip service

    """
    return ChipService(
        chip_repository=get_chip_repository(),
        execution_counter_repository=get_execution_counter_repository(),
        task_result_repository=get_task_result_repository(),
        chip_admin_repository=MongoChipAdminRepository(),
    )


@cached_dependency_provider
def get_device_topology_service() -> DeviceTopologyService:
    """Get the device topology service instance.

    Returns
    -------
    DeviceTopologyService
        The device topology service

    """
    return DeviceTopologyService(
        chip_repository=get_chip_repository(),
        calibration_note_repository=get_calibration_note_repository(),
        execution_repository=get_execution_history_repository(),
    )


@cached_dependency_provider
def get_cryostat_service() -> CryostatService:
    """Get the cryostat service instance."""
    return CryostatService(cryostat_repository=get_cryostat_repository())


@cached_dependency_provider
def get_cooldown_service() -> CooldownService:
    """Get the cool-down service instance."""
    return CooldownService(
        cooldown_repository=get_cooldown_repository(),
        cryostat_repository=get_cryostat_repository(),
    )


@cached_dependency_provider
def get_cooldown_wiring_event_service() -> CooldownWiringEventService:
    """Get the cool-down wiring event service instance."""
    return CooldownWiringEventService(
        cooldown_repository=get_cooldown_repository(),
        wiring_event_repository=get_cooldown_wiring_event_repository(),
    )
