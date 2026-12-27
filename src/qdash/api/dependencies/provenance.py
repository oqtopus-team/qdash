"""Providers of the provenance and parameter update services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_activity_repository,
    get_coupling_calibration_repository,
    get_parameter_version_repository,
    get_provenance_relation_repository,
    get_qubit_calibration_repository,
    get_task_result_repository,
    get_user_repository,
)
from qdash.api.services.manual_update_service import ManualUpdateService
from qdash.api.services.provenance import ProvenanceService
from qdash.api.services.seed_import_service import SeedImportService
from qdash.repository import MongoTaskResultRecordRepository


@cached_dependency_provider
def get_seed_import_service() -> SeedImportService:
    """Get the seed import service instance."""
    return SeedImportService(
        activity_repo=get_activity_repository(),
        param_version_repo=get_parameter_version_repository(),
        relation_repo=get_provenance_relation_repository(),
        user_repository=get_user_repository(),
        qubit_repo=get_qubit_calibration_repository(),
    )


@cached_dependency_provider
def get_manual_update_service() -> ManualUpdateService:
    """Get the manual parameter update service instance."""
    return ManualUpdateService(
        qubit_repo=get_qubit_calibration_repository(),
        coupling_repo=get_coupling_calibration_repository(),
        activity_repo=get_activity_repository(),
        param_version_repo=get_parameter_version_repository(),
        relation_repo=get_provenance_relation_repository(),
        task_result_repo=get_task_result_repository(),
        task_result_record_repo=MongoTaskResultRecordRepository(),
    )


@cached_dependency_provider
def get_provenance_service() -> ProvenanceService:
    """Get the provenance service instance."""
    return ProvenanceService(
        parameter_version_repo=get_parameter_version_repository(),
        provenance_relation_repo=get_provenance_relation_repository(),
        activity_repo=get_activity_repository(),
    )
