"""Statistics, value formatting, and metric selection for the metrics PDF report."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from qdash.api.lib.metrics_pdf.types import (
    CdfSeries,
    CouplingDirection,
    MetricData,
    MetricStatistics,
    MetricType,
    SummaryMetricRow,
)

if TYPE_CHECKING:
    from qdash.api.schemas.metrics import ChipMetricsResponse
    from qdash.common.config.metrics import CdfGroup, MetricMetadata, MetricsConfig
    from qdash.common.config.topology import TopologyDefinition

# Configuration keys whose ChipMetricsResponse attribute is named differently
_QUBIT_SCHEMA_KEYS = {"bare_frequency": "qubit_frequency"}


def map_config_to_schema_key(config_key: str, metric_type: MetricType) -> str:
    """Map a metrics configuration key to its ChipMetricsResponse key."""
    if metric_type == "qubit":
        return _QUBIT_SCHEMA_KEYS.get(config_key, config_key)
    return config_key


def metric_sources(
    metrics_response: ChipMetricsResponse,
    config: MetricsConfig,
    metric_type: MetricType,
) -> tuple[dict[str, MetricData], dict[str, MetricMetadata]]:
    """Return the response data and configuration entries for one metric type."""
    if metric_type == "qubit":
        return metrics_response.qubit_metrics, config.qubit_metrics
    return metrics_response.coupling_metrics, config.coupling_metrics


def scaled_values(metric_data: MetricData, metric_scale: float) -> list[float]:
    """Return the present values of ``metric_data`` multiplied by ``metric_scale``."""
    return [
        metric_value.value * metric_scale
        for metric_value in metric_data.values()
        if metric_value.value is not None
    ]


def expected_total_count(
    metric_type: MetricType,
    metric_data: MetricData,
    n_qubits: int,
    topology: TopologyDefinition | None,
) -> int:
    """Return how many entities a metric should cover on the chip."""
    if metric_type == "qubit":
        return n_qubits
    if topology and topology.couplings:
        return len(topology.couplings)
    # Without a topology, the coupling pairs present in the data are all that is known
    return len(metric_data)


def calculate_statistics(
    metric_data: MetricData,
    metric_scale: float,
    total_count: int,
) -> MetricStatistics:
    """Calculate coverage and value statistics of the scaled metric values."""
    values = scaled_values(metric_data, metric_scale)
    if not values:
        return MetricStatistics(
            coverage=0.0,
            coverage_count=0,
            total_count=total_count,
            average=None,
            median=None,
            minimum=None,
            maximum=None,
        )

    data_count = len(values)
    return MetricStatistics(
        coverage=(data_count / total_count * 100) if total_count > 0 else 0.0,
        coverage_count=data_count,
        total_count=total_count,
        average=float(np.mean(values)),
        median=float(np.median(values)),
        minimum=float(np.min(values)),
        maximum=float(np.max(values)),
    )


def format_stat_value(value: float | None) -> str:
    """Format a statistic value with precision that shrinks as magnitude grows."""
    if value is None:
        return "N/A"
    if abs(value) >= 100:
        return f"{value:.2f}"
    if abs(value) >= 10:
        return f"{value:.3f}"
    if abs(value) >= 1:
        return f"{value:.4f}"
    return f"{value:.5f}"


def filter_coupling_by_direction(
    metric_data: MetricData,
    direction: CouplingDirection,
    topology: TopologyDefinition | None,
) -> MetricData:
    """Keep the coupling entries of one direction.

    The topology defines couplings as ``[control, target]`` pairs: ``forward`` keeps
    ``"control-target"`` keys and ``reverse`` keeps ``"target-control"`` keys. Without a
    topology every entry counts as forward.
    """
    if not topology or not topology.couplings:
        return metric_data if direction == "forward" else {}

    valid_keys = {
        f"{qid1}-{qid2}" if direction == "forward" else f"{qid2}-{qid1}"
        for qid1, qid2, *_ in topology.couplings
    }
    return {key: value for key, value in metric_data.items() if key in valid_keys}


def collect_summary_metrics(
    metrics_response: ChipMetricsResponse,
    config: MetricsConfig,
    n_qubits: int,
    topology: TopologyDefinition | None,
) -> list[SummaryMetricRow]:
    """Collect summary rows for every populated metric in configuration order."""
    rows: list[SummaryMetricRow] = []
    metric_types: tuple[MetricType, ...] = ("qubit", "coupling")
    for metric_type in metric_types:
        source, metrics_config = metric_sources(metrics_response, config, metric_type)
        for metric_key, metric_meta in metrics_config.items():
            metric_data = source.get(map_config_to_schema_key(metric_key, metric_type))
            if metric_data is None or len(metric_data) == 0:
                continue
            total_count = expected_total_count(metric_type, metric_data, n_qubits, topology)
            rows.append(
                SummaryMetricRow(
                    title=metric_meta.title,
                    unit=metric_meta.unit,
                    type="Qubit" if metric_type == "qubit" else "Coupling",
                    stats=calculate_statistics(metric_data, metric_meta.scale, total_count),
                )
            )
    return rows


def cdf_series(
    cdf_group: CdfGroup,
    metric_type: MetricType,
    metrics_response: ChipMetricsResponse,
    config: MetricsConfig,
) -> list[CdfSeries]:
    """Return the sorted, scaled values of each CDF group metric that has data."""
    source, metrics_config = metric_sources(metrics_response, config, metric_type)
    series: list[CdfSeries] = []
    for index, metric_key in enumerate(cdf_group.metrics):
        metric_meta = metrics_config.get(metric_key)
        if not metric_meta:
            continue
        metric_data = source.get(map_config_to_schema_key(metric_key, metric_type))
        if metric_data is None or len(metric_data) == 0:
            continue
        values = scaled_values(metric_data, metric_meta.scale)
        if values:
            series.append(CdfSeries(metric_meta.title, sorted(values), index))
    return series
