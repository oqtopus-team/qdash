"""MongoDB repository for provenance relations, lineage, impact, and diffs."""

from typing import Any, Literal

from qdash.dbmodel.provenance.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
    ProvenanceRelationType,
)
from qdash.repository.provenance.parameter_version import MongoParameterVersionRepository
from qdash.repository.provenance_types import (
    LineageEdge,
    LineageGraph,
    LineageNode,
    ParameterDiff,
)

NodeType = Literal["entity", "activity"]


class MongoProvenanceRelationRepository:
    """MongoDB implementation for provenance relation persistence.

    This repository handles provenance relationships between entities
    and activities, supporting graph traversal for lineage and impact analysis.

    Example
    -------
        >>> repo = MongoProvenanceRelationRepository()
        >>> repo.create_relation(
        ...     relation_type=ProvenanceRelationType.GENERATED_BY,
        ...     source_type="entity",
        ...     source_id="qubit_frequency:Q0:exec001:task001",
        ...     target_type="activity",
        ...     target_id="exec001:task001",
        ...     project_id="proj-1",
        ... )

    """

    def create_relation(
        self,
        *,
        relation_type: ProvenanceRelationType,
        source_type: Literal["entity", "activity"],
        source_id: str,
        target_type: Literal["entity", "activity"],
        target_id: str,
        project_id: str,
        execution_id: str = "",
    ) -> ProvenanceRelationDocument:
        """Create a provenance relation, or return the stored one with the same ID.

        Parameters
        ----------
        relation_type : ProvenanceRelationType
            Type of relation
        source_type : Literal["entity", "activity"]
            Source node type
        source_id : str
            Source identifier
        target_type : Literal["entity", "activity"]
            Target node type
        target_id : str
            Target identifier
        project_id : str
            Project identifier
        execution_id : str
            Related execution ID

        Returns
        -------
        ProvenanceRelationDocument
            Created or existing relation

        """

        relation_id = ProvenanceRelationDocument.generate_relation_id(
            relation_type, source_id, target_id
        )

        # Check for existing relation
        existing: ProvenanceRelationDocument | None = ProvenanceRelationDocument.find_one(
            {"relation_id": relation_id}
        ).run()
        if existing is not None:
            return existing

        # Create new relation
        relation = ProvenanceRelationDocument(
            relation_id=relation_id,
            relation_type=relation_type,
            source_type=source_type,
            source_id=source_id,
            target_type=target_type,
            target_id=target_id,
            project_id=project_id,
            execution_id=execution_id,
        )
        relation.insert()
        return relation

    def get_relations_from(
        self,
        project_id: str,
        source_type: Literal["entity", "activity"],
        source_id: str,
        relation_types: list[ProvenanceRelationType] | None = None,
    ) -> list[ProvenanceRelationDocument]:
        """Get relations from a source node (forward traversal).

        Parameters
        ----------
        project_id : str
            Project identifier
        source_type : Literal["entity", "activity"]
            Source node type
        source_id : str
            Source identifier
        relation_types : list[ProvenanceRelationType] | None
            Filter by relation types

        Returns
        -------
        list[ProvenanceRelationDocument]
            List of relations

        """
        query: dict[str, Any] = {
            "project_id": project_id,
            "source_type": source_type,
            "source_id": source_id,
        }
        if relation_types is not None and len(relation_types) > 0:
            query["relation_type"] = {"$in": [rt.value for rt in relation_types]}

        return list(ProvenanceRelationDocument.find(query).run())

    def get_relations_to(
        self,
        project_id: str,
        target_type: Literal["entity", "activity"],
        target_id: str,
        relation_types: list[ProvenanceRelationType] | None = None,
    ) -> list[ProvenanceRelationDocument]:
        """Get relations to a target node (backward traversal).

        Parameters
        ----------
        project_id : str
            Project identifier
        target_type : Literal["entity", "activity"]
            Target node type
        target_id : str
            Target identifier
        relation_types : list[ProvenanceRelationType] | None
            Filter by relation types

        Returns
        -------
        list[ProvenanceRelationDocument]
            List of relations

        """
        query: dict[str, Any] = {
            "project_id": project_id,
            "target_type": target_type,
            "target_id": target_id,
        }
        if relation_types is not None and len(relation_types) > 0:
            query["relation_type"] = {"$in": [rt.value for rt in relation_types]}

        return list(ProvenanceRelationDocument.find(query).run())

    def get_lineage(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 5,
    ) -> LineageGraph:
        """Get the lineage (ancestors) of an entity.

        Traverses wasDerivedFrom and wasGeneratedBy relations backward
        to find all entities and activities that contributed to this entity.

        Parameters
        ----------
        project_id : str
            Project identifier
        entity_id : str
            Entity to trace lineage for
        max_depth : int
            Maximum traversal depth

        Returns
        -------
        LineageGraph
            Graph of nodes and edges

        """
        return self._traverse_lineage(project_id, entity_id, "entity", max_depth)

    def get_activity_lineage(
        self,
        project_id: str,
        activity_id: str,
        max_depth: int = 5,
    ) -> LineageGraph:
        """Get the lineage (ancestors) of an activity.

        Starts at the activity and follows ``used`` to the entities it consumed, then
        ``wasGeneratedBy`` and ``wasDerivedFrom`` backward from each entity. Unlike
        :meth:`get_lineage`, this works for a task that produced no output entities,
        such as a failed task.

        Parameters
        ----------
        project_id : str
            Project identifier
        activity_id : str
            Activity to trace lineage for (format: ``execution_id:task_id``)
        max_depth : int
            Maximum traversal depth

        Returns
        -------
        LineageGraph
            Graph of nodes and edges

        """
        return self._traverse_lineage(project_id, activity_id, "activity", max_depth)

    def _traverse_lineage(
        self,
        project_id: str,
        origin_id: str,
        origin_type: NodeType,
        max_depth: int,
    ) -> LineageGraph:
        """Backward PROV traversal from an entity or activity origin.

        Breadth-first, so each node is reached at its shortest depth: a node that is both a
        direct and an indirect ancestor is expanded from the direct path and its own ancestors
        within ``max_depth`` are not cut off. Only edges between included nodes are returned,
        each once.
        """
        return self._traverse(project_id, origin_id, origin_type, max_depth, direction="backward")

    def get_impact(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 5,
    ) -> LineageGraph:
        """Get the impact (descendants) of an entity.

        Follows wasDerivedFrom and used forward from each entity, and wasGeneratedBy forward
        from each activity, breadth-first up to ``max_depth``. Only edges between included
        nodes are returned, each once.

        Parameters
        ----------
        project_id : str
            Project identifier
        entity_id : str
            Entity to trace impact for
        max_depth : int
            Maximum traversal depth

        Returns
        -------
        LineageGraph
            Graph of nodes and edges

        """
        return self._traverse(project_id, entity_id, "entity", max_depth, direction="forward")

    def _traverse(
        self,
        project_id: str,
        origin_id: str,
        origin_type: NodeType,
        max_depth: int,
        *,
        direction: Literal["backward", "forward"],
    ) -> LineageGraph:
        """Level-by-level traversal with one relation query per level and batched hydration.

        Each level's frontier is expanded with a single ``$in`` relation query, and every
        reached node is hydrated at the end with one query per node type, so the number of
        queries grows with the depth of the graph rather than with its size.
        """
        node_types: dict[str, NodeType] = {origin_id: origin_type}
        found_edges: dict[tuple[str, str, str], LineageEdge] = {}
        frontier: list[str] = [origin_id]

        for _depth in range(max_depth):
            if not frontier:
                break
            relations = self._level_relations(project_id, frontier, node_types, direction)
            by_node: dict[str, list[ProvenanceRelationDocument]] = {}
            for rel in relations:
                node_id = rel.source_id if direction == "backward" else rel.target_id
                by_node.setdefault(node_id, []).append(rel)

            next_frontier: list[str] = []
            for node_id in frontier:
                for rel in by_node.get(node_id, []):
                    key = (rel.source_id, rel.target_id, rel.relation_type.value)
                    found_edges.setdefault(
                        key,
                        LineageEdge(
                            source=rel.source_id,
                            target=rel.target_id,
                            relation_type=rel.relation_type.value,
                        ),
                    )
                    if direction == "backward":
                        neighbor_id, neighbor_type = rel.target_id, rel.target_type
                    else:
                        neighbor_id, neighbor_type = rel.source_id, rel.source_type
                    if neighbor_id not in node_types:
                        node_types[neighbor_id] = neighbor_type
                        next_frontier.append(neighbor_id)
            frontier = next_frontier

        nodes = self._hydrate_nodes(project_id, node_types)
        edges = [
            edge
            for edge in found_edges.values()
            if edge["source"] in node_types and edge["target"] in node_types
        ]
        return LineageGraph(nodes=nodes, edges=edges)

    @staticmethod
    def _level_relations(
        project_id: str,
        frontier: list[str],
        node_types: dict[str, NodeType],
        direction: Literal["backward", "forward"],
    ) -> list[ProvenanceRelationDocument]:
        """The relations that lead one step away from every node of a frontier.

        Backward: generatedBy and derivedFrom from entities, used from activities.
        Forward: derivedFrom and used into entities, generatedBy into activities.
        """
        entities = [node_id for node_id in frontier if node_types[node_id] == "entity"]
        activities = [node_id for node_id in frontier if node_types[node_id] == "activity"]
        if direction == "backward":
            side = "source"
            entity_relations = [
                ProvenanceRelationType.GENERATED_BY,
                ProvenanceRelationType.DERIVED_FROM,
            ]
            activity_relations = [ProvenanceRelationType.USED]
        else:
            side = "target"
            entity_relations = [
                ProvenanceRelationType.DERIVED_FROM,
                ProvenanceRelationType.USED,
            ]
            activity_relations = [ProvenanceRelationType.GENERATED_BY]

        branches: list[dict[str, Any]] = []
        for node_type, ids, relation_types in (
            ("entity", entities, entity_relations),
            ("activity", activities, activity_relations),
        ):
            if ids:
                branches.append(
                    {
                        f"{side}_type": node_type,
                        f"{side}_id": {"$in": ids},
                        "relation_type": {"$in": [rt.value for rt in relation_types]},
                    }
                )
        if not branches:
            return []
        query: dict[str, Any] = {"project_id": project_id}
        if len(branches) == 1:
            query.update(branches[0])
        else:
            query["$or"] = branches
        return list(ProvenanceRelationDocument.find(query).run())

    def _hydrate_nodes(
        self,
        project_id: str,
        node_types: dict[str, NodeType],
    ) -> list[LineageNode]:
        """Graph nodes in discovery order, with one lookup per node type."""
        entity_ids = [node_id for node_id, kind in node_types.items() if kind == "entity"]
        activity_ids = [node_id for node_id, kind in node_types.items() if kind == "activity"]
        entities: dict[str, ParameterVersionDocument] = {}
        if entity_ids:
            for entity in ParameterVersionDocument.find(
                {"project_id": project_id, "entity_id": {"$in": entity_ids}}
            ).run():
                entities.setdefault(entity.entity_id, entity)
        activities: dict[str, ActivityDocument] = {}
        if activity_ids:
            for activity in ActivityDocument.find(
                {"project_id": project_id, "activity_id": {"$in": activity_ids}}
            ).run():
                activities.setdefault(activity.activity_id, activity)
        return [
            self._build_node(node_id, kind, entities.get(node_id), activities.get(node_id))
            for node_id, kind in node_types.items()
        ]

    @staticmethod
    def _build_node(
        node_id: str,
        node_type: NodeType,
        entity: ParameterVersionDocument | None,
        activity: ActivityDocument | None,
    ) -> LineageNode:
        """A lineage graph node, with metadata when its document was found."""
        metadata: dict[str, Any] = {}
        name = node_id

        if node_type == "entity" and entity is not None:
            name = f"{entity.parameter_name} ({entity.qid})"
            metadata = {
                "parameter_name": entity.parameter_name,
                "qid": entity.qid,
                "value": entity.value,
                "unit": entity.unit,
                "error": entity.error,
                "value_type": entity.value_type,
                "version": entity.version,
                "task_name": entity.task_name,
                "task_id": entity.task_id,
                "execution_id": entity.execution_id,
                "chip_id": entity.chip_id,
            }
        elif node_type == "activity" and activity is not None:
            name = f"{activity.task_name} ({activity.qid})"
            metadata = {
                "task_name": activity.task_name,
                "task_id": activity.task_id,
                "qid": activity.qid,
                "status": activity.status,
                "execution_id": activity.execution_id,
                "chip_id": activity.chip_id,
            }

        return LineageNode(
            id=node_id,
            type=node_type,
            name=name,
            metadata=metadata,
        )

    def compare_executions(
        self,
        project_id: str,
        execution_id_1: str,
        execution_id_2: str,
    ) -> list[ParameterDiff]:
        """Compare parameter versions between two executions.

        Parameters
        ----------
        project_id : str
            Project identifier
        execution_id_1 : str
            First execution ID (before)
        execution_id_2 : str
            Second execution ID (after)

        Returns
        -------
        list[ParameterDiff]
            List of differences

        """
        param_repo = MongoParameterVersionRepository()

        params_1 = param_repo.get_by_execution(project_id, execution_id_1)
        params_2 = param_repo.get_by_execution(project_id, execution_id_2)

        # Index by (parameter_name, qid)
        map_1: dict[tuple[str, str], ParameterVersionDocument] = {
            (p.parameter_name, p.qid): p for p in params_1
        }
        map_2: dict[tuple[str, str], ParameterVersionDocument] = {
            (p.parameter_name, p.qid): p for p in params_2
        }

        all_keys = set(map_1.keys()) | set(map_2.keys())
        diffs: list[ParameterDiff] = []

        for key in all_keys:
            param_name, qid = key
            p1 = map_1.get(key)
            p2 = map_2.get(key)

            if p1 is None:
                diffs.append(
                    ParameterDiff(
                        parameter_name=param_name,
                        qid=qid,
                        before=None,
                        after=None if p2 is None else {"value": p2.value, "version": p2.version},
                        change_type="added",
                    )
                )
            elif p2 is None:
                diffs.append(
                    ParameterDiff(
                        parameter_name=param_name,
                        qid=qid,
                        before={"value": p1.value, "version": p1.version},
                        after=None,
                        change_type="removed",
                    )
                )
            elif p1.value != p2.value:
                diffs.append(
                    ParameterDiff(
                        parameter_name=param_name,
                        qid=qid,
                        before={"value": p1.value, "version": p1.version},
                        after={"value": p2.value, "version": p2.version},
                        change_type="changed",
                    )
                )

        return diffs

    def count(self, project_id: str) -> int:
        """Count provenance relations for a project.

        Parameters
        ----------
        project_id : str
            Project identifier

        Returns
        -------
        int
            Number of relations

        """
        return ProvenanceRelationDocument.find({"project_id": project_id}).count()

    def count_by_type(self, project_id: str) -> dict[str, int]:
        """Count relations by type for a project.

        Parameters
        ----------
        project_id : str
            Project identifier

        Returns
        -------
        dict[str, int]
            Counts by relation type

        """
        rows = ProvenanceRelationDocument.get_collection().aggregate(
            [
                {"$match": {"project_id": project_id}},
                {"$group": {"_id": "$relation_type", "count": {"$sum": 1}}},
            ]
        )
        stored = {row["_id"]: row["count"] for row in rows}
        # Known types only, in declaration order, as when each type was counted separately.
        return {
            rel_type.value: stored[rel_type.value]
            for rel_type in ProvenanceRelationType
            if stored.get(rel_type.value, 0) > 0
        }
