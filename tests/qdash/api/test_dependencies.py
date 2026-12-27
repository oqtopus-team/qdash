"""Tests for API dependency providers."""

from qdash.api import dependencies


def _clear_dependency_caches() -> None:
    dependencies.clear_dependency_caches()


def test_provenance_services_use_shared_repository_providers() -> None:
    _clear_dependency_caches()

    parameter_version_repo = dependencies.get_parameter_version_repository()
    provenance_relation_repo = dependencies.get_provenance_relation_repository()
    activity_repo = dependencies.get_activity_repository()

    provenance_service = dependencies.get_provenance_service()
    seed_import_service = dependencies.get_seed_import_service()
    manual_update_service = dependencies.get_manual_update_service()

    assert provenance_service.parameter_version_repo is parameter_version_repo
    assert provenance_service.provenance_relation_repo is provenance_relation_repo
    assert provenance_service.activity_repo is activity_repo
    assert seed_import_service._param_version_repo is parameter_version_repo
    assert seed_import_service._relation_repo is provenance_relation_repo
    assert seed_import_service._activity_repo is activity_repo
    assert manual_update_service._param_version_repo is parameter_version_repo
    assert manual_update_service._relation_repo is provenance_relation_repo
    assert manual_update_service._activity_repo is activity_repo


def test_calibration_writers_share_the_calibration_state_store() -> None:
    _clear_dependency_caches()

    store = dependencies.get_calibration_state_store()

    assert dependencies.get_manual_update_service()._calibration_state is store
    assert dependencies.get_seed_import_service()._calibration_state is store


def test_clear_dependency_caches_rebuilds_cached_providers() -> None:
    _clear_dependency_caches()
    first_service = dependencies.get_config_service()

    dependencies.clear_dependency_caches()
    second_service = dependencies.get_config_service()

    assert second_service is not first_service
