"""JSON-safe values and the version and activity responses provenance reads return."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from qdash.api.schemas.provenance import ActivityResponse, ParameterVersionResponse
from qdash.api.services.provenance.types import node_metadata
from qdash.common.utils.datetime import ensure_timezone, now

if TYPE_CHECKING:
    from qdash.api.services.provenance.types import ParameterVersionRecord
    from qdash.dbmodel.provenance import ParameterVersionDocument
    from qdash.repository.provenance_types import LineageNode


def sanitize_value(value: Any) -> float | int | str:
    """A JSON-safe parameter value: inf, -inf, and nan become 0.0, and None becomes 0."""
    if value is None:
        return 0
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return 0.0
        return value
    if isinstance(value, (int, str)):
        return value
    return str(value)


def sanitize_error(value: Any) -> float:
    """A JSON-safe error value: a finite float, or 0.0."""
    if value is None:
        return 0.0
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return 0.0
        return value
    if isinstance(value, int):
        return float(value)
    return 0.0


def build_version_response(
    entity: ParameterVersionDocument | Mapping[str, Any],
) -> ParameterVersionResponse:
    """A ParameterVersionResponse from a version document or a raw dict."""
    if isinstance(entity, Mapping):
        return _version_response_from_dict(cast("ParameterVersionRecord", entity))
    return ParameterVersionResponse(
        entity_id=entity.entity_id,
        parameter_name=entity.parameter_name,
        qid=entity.qid,
        value=sanitize_value(entity.value),
        value_type=entity.value_type,
        unit=entity.unit,
        error=sanitize_error(entity.error),
        version=entity.version,
        valid_from=ensure_timezone(entity.valid_from),
        valid_until=ensure_timezone(entity.valid_until),
        execution_id=entity.execution_id,
        task_id=entity.task_id,
        task_name=entity.task_name,
        project_id=entity.project_id,
        chip_id=entity.chip_id,
    )


def _version_response_from_dict(entity: ParameterVersionRecord) -> ParameterVersionResponse:
    return ParameterVersionResponse(
        entity_id=entity.get("entity_id", ""),
        parameter_name=entity.get("parameter_name", ""),
        qid=entity.get("qid", ""),
        value=sanitize_value(entity.get("value", 0)),
        value_type=entity.get("value_type", "float"),
        unit=entity.get("unit", ""),
        error=sanitize_error(entity.get("error", 0.0)),
        version=entity.get("version", 1),
        valid_from=ensure_timezone(entity.get("valid_from")),
        valid_until=ensure_timezone(entity.get("valid_until")),
        execution_id=entity.get("execution_id", ""),
        task_id=entity.get("task_id", ""),
        task_name=entity.get("task_name", ""),
        project_id=entity.get("project_id", ""),
        chip_id=entity.get("chip_id", ""),
    )


def build_version_from_metadata(item: LineageNode) -> ParameterVersionResponse | None:
    """A ParameterVersionResponse from an entity node's metadata, or None without any."""
    metadata = node_metadata(item)
    if not metadata:
        return None
    return ParameterVersionResponse(
        entity_id=item.get("id", ""),
        parameter_name=metadata.get("parameter_name", ""),
        qid=metadata.get("qid", ""),
        value=sanitize_value(metadata.get("value", 0)),
        value_type=str(metadata.get("value_type", "float") or "float"),
        unit=metadata.get("unit", ""),
        error=sanitize_error(metadata.get("error", 0.0)),
        version=metadata.get("version", 1),
        valid_from=now(),
        valid_until=None,
        execution_id=metadata.get("execution_id", ""),
        task_id=metadata.get("task_id", ""),
        task_name=metadata.get("task_name", ""),
        project_id="",
        chip_id=metadata.get("chip_id", ""),
    )


def build_activity_from_metadata(item: LineageNode) -> ActivityResponse | None:
    """An ActivityResponse from an activity node's metadata, or None without any."""
    metadata = node_metadata(item)
    if not metadata:
        return None
    return ActivityResponse(
        activity_id=item.get("id", ""),
        execution_id=metadata.get("execution_id", ""),
        task_id=metadata.get("task_id", ""),
        task_name=metadata.get("task_name", ""),
        task_type="",
        qid=metadata.get("qid", ""),
        started_at=None,
        ended_at=None,
        status=metadata.get("status", ""),
        project_id="",
        chip_id=metadata.get("chip_id", ""),
    )
