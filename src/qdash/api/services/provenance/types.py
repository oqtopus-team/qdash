"""Shapes of the raw records the provenance repositories return as plain dicts.

The repositories build these from aggregation pipelines and graph traversal; every field can
be missing from an older record, so each is optional and read with ``.get`` and a default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict, cast

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.repository.provenance_types import LineageNode


class LineageNodeMetadata(TypedDict, total=False):
    """Metadata of a lineage graph node: entity fields, activity fields, or none."""

    parameter_name: str
    qid: str
    value: float | int | str | None
    value_type: str | None
    unit: str
    error: float | None
    version: int
    task_name: str
    task_id: str
    status: str
    execution_id: str
    chip_id: str


class ParameterHistoryVersion(TypedDict, total=False):
    """One version of a parameter in a bulk history aggregation, newest first."""

    version: int
    value: float | int | str | None
    unit: str
    error: float | None
    entity_id: str
    valid_from: datetime | None
    valid_until: datetime | None


class BulkParameterHistoryEntry(TypedDict, total=False):
    """The recent versions of one ``(chip_id, parameter_name, qid)`` key."""

    chip_id: str
    parameter_name: str
    qid: str
    versions: list[ParameterHistoryVersion]


class RecentExecutionEntry(TypedDict, total=False):
    """A distinct execution id with the latest ``valid_from`` of its versions."""

    execution_id: str
    valid_from: datetime | None


class ParameterVersionRecord(TypedDict, total=False):
    """A parameter version given as a raw dict instead of a document."""

    entity_id: str
    parameter_name: str
    qid: str
    value: float | int | str | None
    value_type: str
    unit: str
    error: float | None
    version: int
    valid_from: datetime | None
    valid_until: datetime | None
    execution_id: str
    task_id: str
    task_name: str
    project_id: str
    chip_id: str


def node_metadata(node: LineageNode) -> LineageNodeMetadata:
    """A graph node's metadata; the repository types it as an open dict."""
    return cast("LineageNodeMetadata", node.get("metadata") or {})
