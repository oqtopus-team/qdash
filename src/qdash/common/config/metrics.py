"""Metrics configuration loader.

The core ``config/domain/metrics.yaml`` defines the metrics QDash shows. An enabled plugin
backend may add metrics with a ``metrics.yaml`` file that its manifest's
``metrics_path_resolver`` returns. Only the file's ``qubit_metrics`` and
``coupling_metrics`` sections are read; a core metric wins over a plugin one with the same
key, and among plugins the backend whose name sorts first wins. A plugin file or metric
that cannot be read or validated is logged and skipped, so it never hides the core metrics
or another plugin's.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

from qdash.common.config.loader import ConfigLoader
from qdash.common.units.metrics import resolve_metric_storage_unit
from qdash.plugin_sdk import Unit, UnitLabel  # noqa: TC001 - Pydantic resolves these annotations

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

METRIC_SECTIONS: Final = ("qubit_metrics", "coupling_metrics")
"""The sections of a plugin ``metrics.yaml`` that QDash merges into the core metrics."""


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
    unit: UnitLabel = Field(
        description=(
            "A canonical unit, or a custom label such as 'dBm'. Only frequency and time "
            "units are converted between stored records; other labels are displayed as is."
        )
    )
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


def _plugin_metrics_files() -> list[tuple[str, Path]]:
    """Return ``(backend name, metrics file)`` for each enabled backend that has one.

    Sorted by backend name. A resolver that raises is logged and skipped, and a failure to
    discover the plugins at all leaves only the core metrics.
    """
    # Imported here: ``qdash.common.plugins`` imports ``qdash.common.config`` while loading.
    from qdash.common.plugins import iter_backend_specs

    try:
        backends = iter_backend_specs()
    except Exception:
        logger.warning("Plugin metrics are skipped: plugins could not be listed", exc_info=True)
        return []
    files: list[tuple[str, Path]] = []
    for _spec, backend in backends:
        manifest = backend.manifest
        if manifest is None:
            continue
        try:
            path = manifest.resolve_metrics_path()
        except Exception:
            logger.warning(
                "Backend %r metrics file could not be resolved", manifest.name, exc_info=True
            )
            continue
        if path is not None:
            files.append((manifest.name, path))
    return sorted(files, key=lambda item: item[0])


def _read_plugin_metrics_file(backend_name: str, path: Path) -> dict[str, Any] | None:
    """Return the YAML mapping of a plugin's metrics file, or ``None`` when it is unusable.

    The file must exist and, after following symlinks, stay inside the directory that
    holds ``path``.
    """
    try:
        # strict: a missing file, a dangling link, or a symlink loop raises.
        root = path.parent.resolve(strict=True)
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        logger.warning("Skipping backend %r metrics file %s: %s", backend_name, path, exc)
        return None
    if not resolved.is_relative_to(root):
        logger.warning(
            "Skipping backend %r metrics file %s: it resolves outside %s", backend_name, path, root
        )
        return None
    if not resolved.is_file():
        logger.warning("Skipping backend %r metrics file %s: not a file", backend_name, path)
        return None
    try:
        with resolved.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        logger.warning("Skipping backend %r metrics file %s: %s", backend_name, path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning(
            "Skipping backend %r metrics file %s: it must be a mapping", backend_name, path
        )
        return None
    ignored = sorted(str(key) for key in data if key not in METRIC_SECTIONS)
    if ignored:
        logger.warning(
            "Ignoring sections %s of backend %r metrics file %s; plugins contribute only %s",
            ignored,
            backend_name,
            path,
            list(METRIC_SECTIONS),
        )
    return data


def _plugin_section_metrics(
    backend_name: str, path: Path, section: str, entries: object
) -> dict[str, MetricMetadata]:
    """Return the valid metrics of one section of a plugin file; log and skip the rest."""
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        logger.warning(
            "Skipping %s of backend %r metrics file %s: it must be a mapping",
            section,
            backend_name,
            path,
        )
        return {}
    metrics: dict[str, MetricMetadata] = {}
    for key, entry in entries.items():
        if not isinstance(key, str) or not key:
            logger.warning(
                "Skipping %s key %r of backend %r: keys must be non-empty strings",
                section,
                key,
                backend_name,
            )
            continue
        try:
            metrics[key] = MetricMetadata.model_validate(entry)
        except ValidationError as exc:
            logger.warning(
                "Skipping invalid %s %r of backend %r: %s", section, key, backend_name, exc
            )
    return metrics


def _merge_plugin_metrics(config: MetricsConfig) -> MetricsConfig:
    """Return ``config`` with the valid metrics of every enabled plugin added."""
    sections: dict[str, dict[str, MetricMetadata]] = {
        section: dict(getattr(config, section)) for section in METRIC_SECTIONS
    }
    owners: dict[str, dict[str, str]] = {section: {} for section in METRIC_SECTIONS}
    for backend_name, path in _plugin_metrics_files():
        data = _read_plugin_metrics_file(backend_name, path)
        if data is None:
            continue
        for section in METRIC_SECTIONS:
            merged = sections[section]
            section_owners = owners[section]
            plugin_metrics = _plugin_section_metrics(backend_name, path, section, data.get(section))
            for key, metadata in plugin_metrics.items():
                if key in section_owners:
                    logger.warning(
                        "Ignoring %s %r of backend %r: backend %r already declares it",
                        section,
                        key,
                        backend_name,
                        section_owners[key],
                    )
                    continue
                if key in merged:
                    logger.warning(
                        "Ignoring %s %r of backend %r: a core metric has the same key",
                        section,
                        key,
                        backend_name,
                    )
                    continue
                section_owners[key] = backend_name
                merged[key] = metadata
    return config.model_copy(update=sections)


@lru_cache(maxsize=1)
def load_metrics_config() -> MetricsConfig:
    """Load the core metrics configuration and add the metrics enabled plugins contribute.

    Raises:
        ValueError: The core ``metrics.yaml`` is invalid. A broken plugin file never raises.
    """
    data = ConfigLoader.load_metrics()
    try:
        config = MetricsConfig(**data)
    except Exception as e:
        raise ValueError(f"Invalid metrics configuration: {e}") from e
    return _merge_plugin_metrics(config)


def clear_metrics_config_cache() -> None:
    """Forget the loaded metrics so the core and plugin ``metrics.yaml`` files are read again."""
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


def metric_expected_units(metrics: dict[str, MetricMetadata]) -> dict[str, str]:
    """Map each metric to the unit label records of it must be compatible with.

    Metrics declared without a unit are left out, so their records are never filtered by
    unit; see :func:`~qdash.common.units.metrics.is_compatible_metric_unit`.
    """
    return {key: str(metadata.unit) for key, metadata in metrics.items() if str(metadata.unit)}


def get_metric_storage_unit(metric_key: str) -> Unit | None:
    """Return the raw API unit of a qubit or coupling metric, or ``None`` if it has none."""
    metadata = get_qubit_metric_metadata(metric_key) or get_coupling_metric_metadata(metric_key)
    if metadata is None:
        return None
    return resolve_metric_storage_unit(metadata.unit, metadata.scale)
