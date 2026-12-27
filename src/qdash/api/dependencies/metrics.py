"""Providers of the metrics and dashboard services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_chip_repository,
    get_dashboard_repository,
    get_metric_script_repository,
    get_task_result_repository,
)
from qdash.api.services.dashboard_bundle import DashboardBundleService
from qdash.api.services.dashboard_service import DashboardService
from qdash.api.services.metric_script_service import MetricScriptService
from qdash.api.services.metrics_service import MetricsService


@cached_dependency_provider
def get_metrics_service() -> MetricsService:
    """Get the metrics service instance.

    Returns
    -------
    MetricsService
        The metrics service

    """
    return MetricsService(
        task_result_repository=get_task_result_repository(),
        chip_repository=get_chip_repository(),
    )


@cached_dependency_provider
def get_dashboard_service() -> DashboardService:
    """Get the dashboard service instance."""
    return DashboardService(
        dashboard_repository=get_dashboard_repository(),
        metric_script_repository=get_metric_script_repository(),
        metric_script_service=get_metric_script_service(),
    )


@cached_dependency_provider
def get_dashboard_bundle_service() -> DashboardBundleService:
    """Get the dashboard bundle service instance."""
    return DashboardBundleService(
        dashboard_service=get_dashboard_service(),
        metric_script_service=get_metric_script_service(),
        metric_script_repository=get_metric_script_repository(),
    )


@cached_dependency_provider
def get_metric_script_service() -> MetricScriptService:
    """Get the metric script service instance."""
    return MetricScriptService(
        metric_script_repository=get_metric_script_repository(),
        dashboard_repository=get_dashboard_repository(),
        chip_repository=get_chip_repository(),
        metrics_service=get_metrics_service(),
        task_result_repository=get_task_result_repository(),
    )
