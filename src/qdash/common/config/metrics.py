"""Metrics configuration loader."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from qdash.common.config.loader import ConfigLoader
from qdash.common.units import Unit  # noqa: TC001 - Pydantic resolves this runtime annotation
from qdash.common.units.metrics import resolve_metric_storage_unit


class EvaluationConfig(BaseModel):
    """Evaluation configuration for a metric."""

    mode: Literal["maximize", "minimize", "none"]


class ThresholdRange(BaseModel):
    """Range configuration for threshold slider."""

    min: float
    max: float
    step: float


class ThresholdConfig(BaseModel):
    """Threshold configuration for a metric."""

    value: float
    range: ThresholdRange


class ColorRange(BaseModel):
    """Default heatmap color range for a metric, in raw (unscaled) units."""

    min: float
    max: float

    @model_validator(mode="after")
    def _check_order(self) -> ColorRange:
        if not self.min < self.max:
            msg = f"color_range.min ({self.min}) must be less than color_range.max ({self.max})"
            raise ValueError(msg)
        return self


class MetricMetadata(BaseModel):
    """Metadata for a single metric."""

    title: str
    unit: Unit
    scale: float
    description: str | None = None
    evaluation: EvaluationConfig
    threshold: ThresholdConfig | None = None
    color_range: ColorRange | None = None


class ColorScaleConfig(BaseModel):
    """Ordered palette shared by every metric heatmap, low to high."""

    colors: list[str] = Field(min_length=2)


class CdfGroup(BaseModel):
    """CDF chart group configuration."""

    id: str
    title: str
    unit: Unit
    metrics: list[str]


class CdfGroupsConfig(BaseModel):
    """CDF groups configuration by metric type."""

    qubit: list[CdfGroup] = []
    coupling: list[CdfGroup] = []


class MetricsConfig(BaseModel):
    """Complete metrics configuration."""

    qubit_metrics: dict[str, MetricMetadata]
    coupling_metrics: dict[str, MetricMetadata]
    color_scale: ColorScaleConfig
    cdf_groups: CdfGroupsConfig = Field(default_factory=CdfGroupsConfig)


@lru_cache(maxsize=1)
def load_metrics_config() -> MetricsConfig:
    """Load metrics configuration from YAML file."""
    data = ConfigLoader.load_metrics()
    try:
        return MetricsConfig(**data)
    except Exception as e:
        raise ValueError(f"Invalid metrics configuration: {e}") from e


def clear_metrics_config_cache() -> None:
    """Clear the cached metrics configuration."""
    load_metrics_config.cache_clear()


def get_qubit_metric_metadata(metric_key: str) -> MetricMetadata | None:
    """Get metadata for a qubit metric."""
    return load_metrics_config().qubit_metrics.get(metric_key)


def get_coupling_metric_metadata(metric_key: str) -> MetricMetadata | None:
    """Get metadata for a coupling metric."""
    return load_metrics_config().coupling_metrics.get(metric_key)


def metric_storage_units(metrics: dict[str, MetricMetadata]) -> dict[str, Unit | None]:
    """Map each metric to the raw API unit its ``unit`` and ``scale`` imply.

    ``None`` marks a metric whose stored values are returned without unit conversion.
    """
    return {
        key: resolve_metric_storage_unit(metadata.unit, metadata.scale)
        for key, metadata in metrics.items()
    }


def get_metric_storage_unit(metric_key: str) -> Unit | None:
    """Return the raw API unit of a qubit or coupling metric, or ``None`` if it has none."""
    metadata = get_qubit_metric_metadata(metric_key) or get_coupling_metric_metadata(metric_key)
    if metadata is None:
        return None
    return resolve_metric_storage_unit(metadata.unit, metadata.scale)
