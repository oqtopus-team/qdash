"""Recalibration task recommendations aggregated from a parameter's impact graph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.api.schemas.provenance import RecommendedTaskResponse
from qdash.api.services.provenance.graph import build_lineage_edges, compute_graph_depths
from qdash.api.services.provenance.types import node_metadata

if TYPE_CHECKING:
    from qdash.api.services.provenance.types import LineageNodeMetadata
    from qdash.repository.provenance_types import LineageGraph


@dataclass
class RecommendationTaskInfo:
    """Accumulated impact-graph state for one recommended recalibration task."""

    qids: set[str]
    parameters: set[str]
    min_depth: float
    example: tuple[str, str, int] | None = None


@dataclass(frozen=True)
class RecalibrationRecommendationContext:
    """Shared context derived from the impact graph for recommendation building."""

    source_param_name: str
    source_qid: str
    task_info: dict[str, RecommendationTaskInfo]
    affected_entity_count: int
    max_depth_reached: int


def build_recalibration_recommendation_context(
    *,
    entity_id: str,
    impact_data: LineageGraph,
    source_param_name: str,
    source_qid: str,
) -> RecalibrationRecommendationContext:
    """Impact-graph nodes aggregated into task-level recommendation inputs."""
    edges = build_lineage_edges(impact_data.get("edges", []))
    depths = compute_graph_depths(origin_id=entity_id, edges=edges, reverse=True)

    task_info: dict[str, RecommendationTaskInfo] = {}
    affected_entity_count = 0
    max_depth_reached = 0
    for node_item in impact_data.get("nodes", []):
        node_id = str(node_item.get("id", ""))
        node_depth = depths.get(node_id, 0)
        max_depth_reached = max(max_depth_reached, node_depth)
        node_type = str(node_item.get("type", ""))
        metadata = node_metadata(node_item)
        if node_type == "activity":
            _record_activity(task_info, metadata, node_depth)
        elif node_type == "entity":
            if node_id != entity_id:
                affected_entity_count += 1
            _record_entity(task_info, metadata, node_depth)

    return RecalibrationRecommendationContext(
        source_param_name=source_param_name,
        source_qid=source_qid,
        task_info=task_info,
        affected_entity_count=affected_entity_count,
        max_depth_reached=max_depth_reached,
    )


def _task_entry(
    task_info: dict[str, RecommendationTaskInfo], task_name: str
) -> RecommendationTaskInfo:
    """The accumulator for one task, created on first use."""
    if task_name not in task_info:
        task_info[task_name] = RecommendationTaskInfo(
            qids=set(), parameters=set(), min_depth=float("inf")
        )
    return task_info[task_name]


def _record_activity(
    task_info: dict[str, RecommendationTaskInfo],
    metadata: LineageNodeMetadata,
    node_depth: int,
) -> None:
    """Record the task and qid of an activity node."""
    task_name = str(metadata.get("task_name", ""))
    if not task_name:
        return
    task_entry = _task_entry(task_info, task_name)
    qid = str(metadata.get("qid", ""))
    if qid:
        task_entry.qids.add(qid)
    task_entry.min_depth = min(task_entry.min_depth, node_depth)


def _record_entity(
    task_info: dict[str, RecommendationTaskInfo],
    metadata: LineageNodeMetadata,
    node_depth: int,
) -> None:
    """Record the affected parameter of an entity node."""
    task_name = str(metadata.get("task_name", ""))
    param_name = str(metadata.get("parameter_name", ""))
    if not task_name or not param_name:
        return
    task_entry = _task_entry(task_info, task_name)
    task_entry.parameters.add(param_name)
    qid = str(metadata.get("qid", ""))
    if qid:
        task_entry.qids.add(qid)
    task_entry.min_depth = min(task_entry.min_depth, node_depth)
    if task_entry.example is None or node_depth < task_entry.example[2]:
        task_entry.example = (param_name, qid, node_depth)


def build_recalibration_recommendations(
    context: RecalibrationRecommendationContext,
) -> list[RecommendedTaskResponse]:
    """Recommended tasks, nearest to the changed parameter first."""
    sorted_tasks = sorted(context.task_info.items(), key=lambda item: (item[1].min_depth, item[0]))
    return [
        RecommendedTaskResponse(
            task_name=task_name,
            priority=priority,
            affected_parameters=sorted(info.parameters),
            affected_qids=sorted(info.qids),
            reason=build_recalibration_reason(info, context),
        )
        for priority, (task_name, info) in enumerate(sorted_tasks, start=1)
    ]


def build_recalibration_reason(
    info: RecommendationTaskInfo, context: RecalibrationRecommendationContext
) -> str:
    """The explanatory reason text for one recommended task."""
    min_depth = info.min_depth if info.min_depth != float("inf") else 0
    reason_parts = [
        f"Found in impact graph (min depth={min_depth})",
        f"would update {len(info.parameters)} parameter(s)",
    ]
    if context.source_param_name and context.source_qid:
        reason_parts.append(
            f"triggered by {context.source_param_name} ({context.source_qid}) change"
        )
    if info.example is not None:
        param_name, qid, depth = info.example
        reason_parts.append(f"e.g., {param_name} ({qid}) at depth={depth}")
    return "; ".join(reason_parts)
