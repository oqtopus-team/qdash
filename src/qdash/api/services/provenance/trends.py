"""Degradation trends, recent changes, and execution diffs over parameter versions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.provenance import (
    DegradationTrendResponse,
    ParameterChangeResponse,
    ParameterDiffResponse,
)
from qdash.api.services.provenance.serialization import sanitize_value
from qdash.common.config.metrics import MetricMetadata, load_metrics_config
from qdash.common.utils.datetime import ensure_timezone

if TYPE_CHECKING:
    from qdash.api.services.provenance.types import (
        BulkParameterHistoryEntry,
        ParameterHistoryVersion,
    )
    from qdash.dbmodel.provenance import ParameterVersionDocument
    from qdash.repository.provenance_types import ParameterDiff

# Extra versions to fetch beyond min_streak.
VERSIONS_BUFFER = 5


@dataclass(frozen=True)
class DegradationTrendConfig:
    """Inputs needed to evaluate degradation trends across parameter versions."""

    target_params: list[str]
    eval_modes: dict[str, str]
    all_metrics: dict[str, MetricMetadata]


def load_evaluation_modes() -> tuple[dict[str, str], dict[str, MetricMetadata]]:
    """Evaluation modes of the configured metrics that have one, and every metric's metadata."""
    metrics_config = load_metrics_config()
    eval_modes: dict[str, str] = {}
    all_metrics: dict[str, MetricMetadata] = {}
    for metrics in (metrics_config.qubit_metrics, metrics_config.coupling_metrics):
        for name, meta in metrics.items():
            if meta.evaluation.mode != "none":
                eval_modes[name] = meta.evaluation.mode
            all_metrics[name] = meta
    return eval_modes, all_metrics


def build_degradation_trend_config(parameter_names: list[str] | None) -> DegradationTrendConfig:
    """Metric metadata and the subset of parameters eligible for trend checks."""
    eval_modes, all_metrics = load_evaluation_modes()
    if parameter_names is not None and len(parameter_names) > 0:
        target_params = [name for name in parameter_names if name in eval_modes]
    else:
        target_params = list(eval_modes.keys())
    return DegradationTrendConfig(
        target_params=target_params, eval_modes=eval_modes, all_metrics=all_metrics
    )


def detect_streak(versions: list[ParameterHistoryVersion], mode: str) -> int:
    """Consecutive worsening steps from the newest of ``versions`` (newest first).

    ``mode`` is ``"maximize"`` or ``"minimize"``.
    """
    streak = 0
    for i in range(len(versions) - 1):
        current_val = versions[i].get("value")
        prev_val = versions[i + 1].get("value")
        if not isinstance(current_val, (int, float)) or not isinstance(prev_val, (int, float)):
            break
        is_worse = current_val < prev_val if mode == "maximize" else current_val > prev_val
        if not is_worse:
            break
        streak += 1
    return streak


def calculate_trend_metrics(
    versions: list[ParameterHistoryVersion], streak: int
) -> tuple[float, float, float]:
    """``(total_delta, total_delta_percent, delta_per_step)`` over the worsening streak."""
    newest_val = versions[0].get("value", 0)
    oldest_val = versions[streak].get("value", 0)
    if not isinstance(newest_val, (int, float)) or not isinstance(oldest_val, (int, float)):
        return 0.0, 0.0, 0.0
    total_delta = float(newest_val) - float(oldest_val)
    total_delta_pct = (total_delta / float(oldest_val) * 100) if oldest_val != 0 else 0.0
    delta_per_step = total_delta / streak if streak > 0 else 0.0
    return total_delta, total_delta_pct, delta_per_step


def build_degradation_sparkline_values(
    versions: list[ParameterHistoryVersion], streak: int
) -> list[float]:
    """Oldest-first numeric values of the streak, for trend sparklines."""
    values = [version.get("value") for version in reversed(versions[: streak + 1])]
    return [float(value) for value in values if isinstance(value, (int, float))]


def build_degradation_trend(
    item: BulkParameterHistoryEntry,
    *,
    min_streak: int,
    trend_config: DegradationTrendConfig,
) -> DegradationTrendResponse | None:
    """One degradation trend from a bulk-data item, or None below ``min_streak``."""
    param_name = item.get("parameter_name", "")
    versions = item.get("versions", [])
    if param_name not in trend_config.eval_modes or len(versions) < 2:
        return None

    mode = trend_config.eval_modes[param_name]
    streak = detect_streak(versions, mode)
    if streak < min_streak:
        return None

    total_delta, total_delta_pct, delta_per_step = calculate_trend_metrics(versions, streak)
    param_meta = trend_config.all_metrics.get(param_name)
    newest = versions[0]
    return DegradationTrendResponse(
        parameter_name=param_name,
        qid=item.get("qid", ""),
        evaluation_mode=mode,
        streak_count=streak,
        total_delta=total_delta,
        total_delta_percent=total_delta_pct,
        delta_per_step=delta_per_step,
        current_value=sanitize_value(newest.get("value", 0)),
        current_entity_id=newest.get("entity_id", ""),
        unit=param_meta.unit if param_meta else "",
        values=build_degradation_sparkline_values(versions, streak),
        valid_from=ensure_timezone(newest.get("valid_from")),
    )


def build_degradation_trends(
    bulk_data: list[BulkParameterHistoryEntry],
    *,
    min_streak: int,
    trend_config: DegradationTrendConfig,
) -> list[DegradationTrendResponse]:
    """Degradation trends of the bulk data, longest streak and largest change first."""
    trends = [
        trend
        for item in bulk_data
        if (
            trend := build_degradation_trend(item, min_streak=min_streak, trend_config=trend_config)
        )
        is not None
    ]
    trends.sort(key=lambda trend: (-trend.streak_count, -abs(trend.total_delta_percent)))
    return trends


def recent_change_fetch_limit(limit: int, parameter_names: list[str] | None) -> int:
    """Versions to read so that filtering and version checks still leave ``limit`` changes."""
    return limit * 5 if parameter_names not in (None, []) else limit * 2


def is_recent_change_candidate(
    doc: ParameterVersionDocument, parameter_names: list[str] | None
) -> bool:
    """Whether a recent version should be diffed against its predecessor."""
    if parameter_names not in (None, []) and doc.parameter_name not in parameter_names:
        return False
    return doc.version > 1


def calculate_value_delta(current: Any, previous: Any) -> tuple[float | None, float | None]:
    """Absolute and percent change between two numeric values; None for a non-number."""
    if not isinstance(current, (int, float)) or not isinstance(previous, (int, float)):
        return None, None
    delta = float(current) - float(previous)
    if previous == 0:
        return delta, None
    return delta, (delta / float(previous)) * 100


def build_recent_change(
    doc: ParameterVersionDocument, previous: ParameterVersionDocument | None
) -> ParameterChangeResponse:
    """A recent-change response from a version and the version before it."""
    previous_value = previous.value if previous is not None else None
    delta, delta_percent = calculate_value_delta(doc.value, previous_value)
    return ParameterChangeResponse(
        entity_id=doc.entity_id,
        parameter_name=doc.parameter_name,
        qid=doc.qid,
        value=sanitize_value(doc.value),
        previous_value=sanitize_value(previous_value) if previous_value is not None else None,
        unit=doc.unit,
        delta=delta,
        delta_percent=delta_percent,
        version=doc.version,
        valid_from=ensure_timezone(doc.valid_from),
        task_name=doc.task_name,
        execution_id=doc.execution_id,
        error=doc.error,
        previous_error=previous.error if previous is not None else None,
    )


def partition_execution_diffs(
    diffs: list[ParameterDiff],
) -> tuple[list[ParameterDiffResponse], list[ParameterDiffResponse], list[ParameterDiffResponse]]:
    """Raw execution diffs split into added, removed, and changed responses."""
    groups: dict[str, list[ParameterDiffResponse]] = {"added": [], "removed": [], "changed": []}
    for diff in diffs:
        param_diff = build_execution_diff(diff)
        group = groups.get(diff.get("change_type", ""))
        if group is not None:
            group.append(param_diff)
    return groups["added"], groups["removed"], groups["changed"]


def build_execution_diff(diff: ParameterDiff) -> ParameterDiffResponse:
    """One raw repository diff in the API response schema."""
    before_data = diff.get("before")
    after_data = diff.get("after")
    value_before = before_data.get("value") if before_data is not None else None
    value_after = after_data.get("value") if after_data is not None else None
    delta, delta_percent = (
        calculate_value_delta(value_after, value_before)
        if diff.get("change_type", "") == "changed"
        else (None, None)
    )
    return ParameterDiffResponse(
        parameter_name=diff.get("parameter_name", ""),
        qid=diff.get("qid", ""),
        value_before=value_before,
        value_after=value_after,
        delta=delta,
        delta_percent=delta_percent,
    )
