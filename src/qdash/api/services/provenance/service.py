"""Provenance service for querying calibration data lineage.

``ProvenanceService`` reads through the provenance repositories and assembles responses with
the graph, trend, recommendation, and serialization helpers of this package.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from qdash.api.schemas.provenance import (
    DegradationTrendsResponse,
    ExecutionComparisonResponse,
    ExecutionIdResponse,
    ImpactResponse,
    LineageResponse,
    ParameterHistoryResponse,
    ProvenanceStatsResponse,
    RecalibrationRecommendationResponse,
    RecentChangesResponse,
    RecentExecutionsResponse,
)
from qdash.api.services.provenance import graph, recommendations, serialization, trends
from qdash.common.utils.datetime import now

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.api.schemas.provenance import ActivityResponse, ParameterVersionResponse
    from qdash.api.services.provenance.types import (
        BulkParameterHistoryEntry,
        RecentExecutionEntry,
    )
    from qdash.repository.provenance import (
        MongoActivityRepository,
        MongoParameterVersionRepository,
        MongoProvenanceRelationRepository,
        ParameterVersionEntity,
    )
    from qdash.repository.provenance_types import LineageNode

logger = logging.getLogger(__name__)


class ProvenanceService:
    """Service for provenance queries.

    Queries calibration data lineage: ancestor and descendant traversal, execution
    comparison, parameter history, trends, and recalibration recommendations.

    Attributes
    ----------
    parameter_version_repo : MongoParameterVersionRepository
        Repository for parameter versions
    provenance_relation_repo : MongoProvenanceRelationRepository
        Repository for provenance relations
    activity_repo : MongoActivityRepository
        Repository for activities

    """

    def __init__(
        self,
        parameter_version_repo: MongoParameterVersionRepository,
        provenance_relation_repo: MongoProvenanceRelationRepository,
        activity_repo: MongoActivityRepository,
    ) -> None:
        self.parameter_version_repo = parameter_version_repo
        self.provenance_relation_repo = provenance_relation_repo
        self.activity_repo = activity_repo

    def get_lineage(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 10,
    ) -> LineageResponse:
        """The lineage (ancestors) of a parameter version, up to ``max_depth``.

        Entity nodes behind their parameter's current version carry ``latest_version``.
        """
        lineage_data = self.provenance_relation_repo.get_lineage(
            project_id=project_id, entity_id=entity_id, max_depth=max_depth
        )
        nodes, edges = graph.build_graph_responses(lineage_data, origin_id=entity_id, reverse=False)
        graph.enrich_nodes_with_latest_version(self.parameter_version_repo, project_id, nodes)
        return LineageResponse(
            origin=graph.find_graph_origin(nodes, entity_id),
            nodes=nodes,
            edges=edges,
            max_depth=max_depth,
        )

    def get_activity_lineage(
        self,
        project_id: str,
        execution_id: str,
        task_id: str,
        max_depth: int = 5,
    ) -> LineageResponse | None:
        """The lineage of one task run, starting from its activity, or None if not recorded.

        Follows the parameters the task used back to the tasks that produced them, so a task
        that failed without generating any entity still has a traceable input history.
        """
        activity_id = f"{execution_id}:{task_id}"
        if self.activity_repo.get_in_project(project_id, activity_id) is None:
            return None
        lineage_data = self.provenance_relation_repo.get_activity_lineage(
            project_id=project_id, activity_id=activity_id, max_depth=max_depth
        )
        nodes, edges = graph.build_graph_responses(
            lineage_data, origin_id=activity_id, reverse=False
        )
        graph.enrich_nodes_with_latest_version(self.parameter_version_repo, project_id, nodes)
        return LineageResponse(
            origin=graph.find_graph_origin(nodes, activity_id, node_type="activity"),
            nodes=nodes,
            edges=edges,
            max_depth=max_depth,
        )

    def get_impact(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 10,
    ) -> ImpactResponse:
        """The impact (descendants) of a parameter version, up to ``max_depth``."""
        impact_data = self.provenance_relation_repo.get_impact(
            project_id=project_id, entity_id=entity_id, max_depth=max_depth
        )
        nodes, edges = graph.build_graph_responses(impact_data, origin_id=entity_id, reverse=True)
        return ImpactResponse(
            origin=graph.find_graph_origin(nodes, entity_id),
            nodes=nodes,
            edges=edges,
            max_depth=max_depth,
        )

    def compare_executions(
        self,
        project_id: str,
        execution_id_before: str,
        execution_id_after: str,
    ) -> ExecutionComparisonResponse:
        """Parameter values added, removed, and changed between two executions."""
        diffs = self.provenance_relation_repo.compare_executions(
            project_id=project_id,
            execution_id_1=execution_id_before,
            execution_id_2=execution_id_after,
        )
        added, removed, changed = trends.partition_execution_diffs(diffs)
        return ExecutionComparisonResponse(
            execution_id_before=execution_id_before,
            execution_id_after=execution_id_after,
            added_parameters=added,
            removed_parameters=removed,
            changed_parameters=changed,
            unchanged_count=0,
        )

    def get_parameter_history(
        self,
        project_id: str,
        parameter_name: str,
        qid: str,
        limit: int = 50,
        chip_id: str | None = None,
    ) -> ParameterHistoryResponse:
        """Up to ``limit`` versions of one parameter of one qubit or coupling.

        ``chip_id`` restricts the history to one chip; ``None`` keeps every chip.
        """
        versions = self.parameter_version_repo.get_version_history(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            limit=limit,
            chip_id=chip_id,
        )
        version_responses = [serialization.build_version_response(v) for v in versions]
        return ParameterHistoryResponse(
            parameter_name=parameter_name,
            qid=qid,
            versions=version_responses,
            total_versions=len(version_responses),
        )

    def get_stats(self, project_id: str) -> ProvenanceStatsResponse:
        """Provenance counts of a project and its recent parameter versions.

        Empty stats are returned when a query fails, as before the collections exist.
        """
        try:
            total_entities = self.parameter_version_repo.count(project_id)
            total_activities = self.activity_repo.count(project_id)
            total_relations = self.provenance_relation_repo.count(project_id)
            relation_counts = self.provenance_relation_repo.count_by_type(project_id)
            # 100 versions, to cover several distinct executions.
            recent_docs = self.parameter_version_repo.get_recent(project_id, limit=100)
            recent_entities = [serialization.build_version_response(doc) for doc in recent_docs]
        except Exception as e:
            logger.warning("Failed to get provenance stats: %s", e)
            return ProvenanceStatsResponse(
                total_entities=0,
                total_activities=0,
                total_relations=0,
                relation_counts={},
                recent_entities=[],
            )
        return ProvenanceStatsResponse(
            total_entities=total_entities,
            total_activities=total_activities,
            total_relations=total_relations,
            relation_counts=relation_counts,
            recent_entities=recent_entities,
        )

    def get_recent_executions(
        self,
        project_id: str,
        limit: int = 20,
    ) -> RecentExecutionsResponse:
        """Up to ``limit`` distinct execution ids, most recent first, in one aggregation."""
        try:
            execution_data = [
                cast("RecentExecutionEntry", item)
                for item in self.parameter_version_repo.get_recent_execution_ids(
                    project_id, limit=limit
                )
            ]
            executions = [
                ExecutionIdResponse(execution_id=execution_id, valid_from=item.get("valid_from"))
                for item in execution_data
                if (execution_id := item.get("execution_id")) is not None and execution_id != ""
            ]
        except Exception as e:
            logger.warning("Failed to get recent executions: %s", e)
            executions = []
        return RecentExecutionsResponse(executions=executions)

    def get_recent_changes(
        self,
        project_id: str,
        limit: int = 20,
        within_hours: int | None = 24,
        parameter_names: list[str] | None = None,
    ) -> RecentChangesResponse:
        """Up to ``limit`` parameter changes of the last ``within_hours`` hours, with deltas.

        ``within_hours`` of None keeps changes of any age. ``parameter_names`` filters by
        parameter name, e.g. the metrics of metrics.yaml. Each change is compared with the
        previous version on the same chip, since versions are numbered per chip.
        """
        try:
            since = now() - timedelta(hours=within_hours) if within_hours is not None else None
            recent_docs = self.parameter_version_repo.get_recent_changes(
                project_id, limit=limit, parameter_names=parameter_names, since=since
            )
            previous_docs = self.parameter_version_repo.get_versions_many(
                project_id,
                keys=[
                    (doc.chip_id, doc.parameter_name, doc.qid, doc.version - 1)
                    for doc in recent_docs
                ],
            )
            previous_by_key = {
                (prev.chip_id, prev.parameter_name, prev.qid, prev.version): prev
                for prev in previous_docs
            }
            changes = [
                trends.build_recent_change(
                    doc,
                    previous_by_key.get(
                        (doc.chip_id, doc.parameter_name, doc.qid, doc.version - 1)
                    ),
                )
                for doc in recent_docs
            ]
            return RecentChangesResponse(changes=changes, total_count=len(changes))
        except Exception as e:
            logger.warning("Failed to get recent changes: %s", e)
            return RecentChangesResponse(changes=[], total_count=0)

    def get_degradation_trends(
        self,
        project_id: str,
        *,
        min_streak: int = 3,
        limit: int = 50,
        parameter_names: list[str] | None = None,
    ) -> DegradationTrendsResponse:
        """Parameters that worsened over at least ``min_streak`` consecutive versions.

        Worse follows each metric's evaluation mode. Trends are sorted by streak length,
        then by total change.
        """
        try:
            trend_config = trends.build_degradation_trend_config(parameter_names)
            if not trend_config.target_params:
                return DegradationTrendsResponse(trends=[], total_count=0)
            bulk_data = [
                cast("BulkParameterHistoryEntry", item)
                for item in self.parameter_version_repo.get_recent_versions_bulk(
                    project_id,
                    parameter_names=trend_config.target_params,
                    versions_per_param=min_streak + trends.VERSIONS_BUFFER,
                )
            ]
            found = trends.build_degradation_trends(
                bulk_data, min_streak=min_streak, trend_config=trend_config
            )
            return DegradationTrendsResponse(trends=found[:limit], total_count=len(found))
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("Failed to compute degradation trends: %s", e)
            return DegradationTrendsResponse(trends=[], total_count=0)
        except Exception:
            logger.exception("Unexpected error in get_degradation_trends")
            raise

    def get_entity(
        self,
        project_id: str,
        entity_id: str,
    ) -> ParameterVersionResponse | None:
        """A parameter version of the project by entity ID, or None."""
        entity = self.parameter_version_repo.get_by_entity_id(entity_id)
        if entity is None or entity.project_id != project_id:
            return None
        return serialization.build_version_response(entity)

    def get_recalibration_recommendations(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 10,
    ) -> RecalibrationRecommendationResponse:
        """Calibration tasks to re-run after a parameter changed, from its impact graph.

        An entity of another project is treated as unknown, as in ``get_entity``.
        """
        source_entity = self.parameter_version_repo.get_by_entity_id(entity_id)
        if source_entity is not None and source_entity.project_id != project_id:
            source_entity = None
        source_param_name, source_qid = (
            (source_entity.parameter_name, source_entity.qid)
            if source_entity is not None
            else ("", "")
        )
        impact_data = self.provenance_relation_repo.get_impact(
            project_id=project_id, entity_id=entity_id, max_depth=max_depth
        )
        context = recommendations.build_recalibration_recommendation_context(
            entity_id=entity_id,
            impact_data=impact_data,
            source_param_name=source_param_name,
            source_qid=source_qid,
        )
        return RecalibrationRecommendationResponse(
            source_entity_id=entity_id,
            source_parameter_name=source_param_name,
            source_qid=source_qid,
            recommended_tasks=recommendations.build_recalibration_recommendations(context),
            total_affected_parameters=context.affected_entity_count,
            max_depth_reached=context.max_depth_reached,
        )

    @staticmethod
    def _build_version_response(
        entity: ParameterVersionEntity | Mapping[str, Any],
    ) -> ParameterVersionResponse:
        return serialization.build_version_response(entity)

    @staticmethod
    def _build_version_from_metadata(item: LineageNode) -> ParameterVersionResponse | None:
        return serialization.build_version_from_metadata(item)

    @staticmethod
    def _build_activity_from_metadata(item: LineageNode) -> ActivityResponse | None:
        return serialization.build_activity_from_metadata(item)
