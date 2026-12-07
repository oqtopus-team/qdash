"""MongoDB repository for provenance relations, lineage, impact, and diffs."""

from collections import deque
from typing import Any, Literal

from qdash.dbmodel.provenance import (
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
        """Create a provenance relation.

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
            Created relation

        """
        result: ProvenanceRelationDocument = ProvenanceRelationDocument.create_relation(
            relation_type=relation_type,
            source_type=source_type,
            source_id=source_id,
            target_type=target_type,
            target_id=target_id,
            project_id=project_id,
            execution_id=execution_id,
        )
        return result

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
        origin_type: Literal["entity", "activity"],
        max_depth: int,
    ) -> LineageGraph:
        """Backward PROV traversal from an entity or activity origin.

        Breadth-first, so each node is reached at its shortest depth: a node that is both a
        direct and an indirect ancestor is expanded from the direct path and its own ancestors
        within ``max_depth`` are not cut off. Only edges between included nodes are returned,
        each once.
        """
        nodes: dict[str, LineageNode] = {}
        depths: dict[str, int] = {origin_id: 0}
        found_edges: dict[tuple[str, str, str], LineageEdge] = {}
        queue: deque[tuple[str, Literal["entity", "activity"]]] = deque([(origin_id, origin_type)])

        while queue:
            node_id, node_type = queue.popleft()
            nodes[node_id] = self._create_node(project_id, node_id, node_type)
            depth = depths[node_id]
            if depth >= max_depth:
                continue
            for rel in self._backward_relations(project_id, node_id, node_type):
                key = (node_id, rel.target_id, rel.relation_type.value)
                found_edges.setdefault(
                    key,
                    LineageEdge(
                        source=node_id,
                        target=rel.target_id,
                        relation_type=rel.relation_type.value,
                    ),
                )
                if rel.target_id not in depths:
                    depths[rel.target_id] = depth + 1
                    queue.append((rel.target_id, rel.target_type))

        edges = [
            edge
            for edge in found_edges.values()
            if edge["source"] in nodes and edge["target"] in nodes
        ]
        return LineageGraph(nodes=list(nodes.values()), edges=edges)

    def _backward_relations(
        self,
        project_id: str,
        node_id: str,
        node_type: Literal["entity", "activity"],
    ) -> list[ProvenanceRelationDocument]:
        """Relations toward a node's ancestors: generatedBy and derivedFrom, or used."""
        if node_type == "entity":
            return self.get_relations_from(
                project_id=project_id,
                source_type="entity",
                source_id=node_id,
                relation_types=[
                    ProvenanceRelationType.GENERATED_BY,
                    ProvenanceRelationType.DERIVED_FROM,
                ],
            )
        return self.get_relations_from(
            project_id=project_id,
            source_type="activity",
            source_id=node_id,
            relation_types=[ProvenanceRelationType.USED],
        )

    def get_impact(
        self,
        project_id: str,
        entity_id: str,
        max_depth: int = 5,
    ) -> LineageGraph:
        """Get the impact (descendants) of an entity.

        Traverses wasDerivedFrom relations forward to find all entities
        that were derived from this entity.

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
        nodes: dict[str, LineageNode] = {}
        edges: list[LineageEdge] = []
        visited: set[str] = set()

        def traverse(node_id: str, node_type: Literal["entity", "activity"], depth: int) -> None:
            if depth > max_depth or node_id in visited:
                return
            visited.add(node_id)

            if node_id not in nodes:
                nodes[node_id] = self._create_node(project_id, node_id, node_type)

            # Get forward relations (reverse of lineage)
            if node_type == "entity":
                # Find entities that were derived from this entity
                relations = self.get_relations_to(
                    project_id=project_id,
                    target_type="entity",
                    target_id=node_id,
                    relation_types=[ProvenanceRelationType.DERIVED_FROM],
                )
                for rel in relations:
                    edges.append(
                        LineageEdge(
                            source=rel.source_id,
                            target=node_id,
                            relation_type=rel.relation_type.value,
                        )
                    )
                    traverse(rel.source_id, rel.source_type, depth + 1)

                # Find activities that used this entity
                relations = self.get_relations_to(
                    project_id=project_id,
                    target_type="entity",
                    target_id=node_id,
                    relation_types=[ProvenanceRelationType.USED],
                )
                for rel in relations:
                    edges.append(
                        LineageEdge(
                            source=rel.source_id,
                            target=node_id,
                            relation_type=rel.relation_type.value,
                        )
                    )
                    traverse(rel.source_id, rel.source_type, depth + 1)

            else:  # activity
                # Find entities generated by this activity
                relations = self.get_relations_to(
                    project_id=project_id,
                    target_type="activity",
                    target_id=node_id,
                    relation_types=[ProvenanceRelationType.GENERATED_BY],
                )
                for rel in relations:
                    edges.append(
                        LineageEdge(
                            source=rel.source_id,
                            target=node_id,
                            relation_type=rel.relation_type.value,
                        )
                    )
                    traverse(rel.source_id, rel.source_type, depth + 1)

        traverse(entity_id, "entity", 0)
        return LineageGraph(nodes=list(nodes.values()), edges=edges)

    def _create_node(
        self,
        project_id: str,
        node_id: str,
        node_type: Literal["entity", "activity"],
    ) -> LineageNode:
        """Create a node for the lineage graph.

        Parameters
        ----------
        project_id : str
            Project identifier
        node_id : str
            Node identifier
        node_type : Literal["entity", "activity"]
            Type of node

        Returns
        -------
        LineageNode
            Node data

        """
        metadata: dict[str, Any] = {}
        name = node_id

        if node_type == "entity":
            entity = ParameterVersionDocument.find_one(
                {"project_id": project_id, "entity_id": node_id}
            ).run()
            if entity:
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
        else:  # activity
            activity = ActivityDocument.find_one(
                {"project_id": project_id, "activity_id": node_id}
            ).run()
            if activity:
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
