"""Lineage and impact graph responses: nodes, edges, depths from the origin, and staleness."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import TYPE_CHECKING

from qdash.api.schemas.provenance import LineageEdgeResponse, LineageNodeResponse
from qdash.api.services.provenance.serialization import (
    build_activity_from_metadata,
    build_version_from_metadata,
)

if TYPE_CHECKING:
    from qdash.repository.provenance import MongoParameterVersionRepository
    from qdash.repository.provenance_types import LineageEdge, LineageGraph, LineageNode


def build_graph_responses(
    graph_data: LineageGraph,
    *,
    origin_id: str,
    reverse: bool,
) -> tuple[list[LineageNodeResponse], list[LineageEdgeResponse]]:
    """Schema nodes and edges of a raw graph, each node with its depth from the origin."""
    nodes = [build_graph_node(node_item) for node_item in graph_data.get("nodes", [])]
    edges = build_lineage_edges(graph_data.get("edges", []))
    depths = compute_graph_depths(origin_id=origin_id, edges=edges, reverse=reverse)
    for node in nodes:
        node.depth = depths.get(node.node_id, 0)
    return nodes, edges


def build_graph_node(node_item: LineageNode) -> LineageNodeResponse:
    """One raw graph node in the shared response schema."""
    node_type = str(node_item.get("type", "entity"))
    return LineageNodeResponse(
        node_type=node_type,
        node_id=str(node_item.get("id", "")),
        depth=0,
        entity=build_version_from_metadata(node_item) if node_type == "entity" else None,
        activity=build_activity_from_metadata(node_item) if node_type == "activity" else None,
    )


def build_lineage_edges(raw_edges: list[LineageEdge]) -> list[LineageEdgeResponse]:
    """Raw graph edges as schema responses."""
    return [
        LineageEdgeResponse(
            relation_type=str(edge.get("relation_type", "")),
            source_id=str(edge.get("source", "")),
            target_id=str(edge.get("target", "")),
        )
        for edge in raw_edges
    ]


def find_graph_origin(
    nodes: list[LineageNodeResponse],
    origin_id: str,
    *,
    node_type: str = "entity",
) -> LineageNodeResponse:
    """The origin node if present, or a placeholder node of ``node_type`` otherwise."""
    return next(
        (node for node in nodes if node.node_id == origin_id),
        LineageNodeResponse(node_type=node_type, node_id=origin_id, depth=0),
    )


def compute_graph_depths(
    *,
    origin_id: str,
    edges: list[LineageEdgeResponse],
    reverse: bool,
) -> dict[str, int]:
    """Shortest-path depths from the origin along the graph's edges.

    A lineage graph is traversed from ``source_id`` to ``target_id``. An impact graph follows
    recorded PROV edges in reverse (``target_id`` to ``source_id``) to go downstream.
    """
    adjacency: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if reverse:
            adjacency[e.target_id].append(e.source_id)
        else:
            adjacency[e.source_id].append(e.target_id)

    depths: dict[str, int] = {origin_id: 0}
    queue: deque[str] = deque([origin_id])
    while queue:
        current = queue.popleft()
        current_depth = depths[current]
        for nxt in adjacency.get(current, []):
            if nxt in depths:
                continue
            depths[nxt] = current_depth + 1
            queue.append(nxt)
    return depths


def enrich_nodes_with_latest_version(
    parameter_version_repo: MongoParameterVersionRepository,
    project_id: str,
    nodes: list[LineageNodeResponse],
) -> None:
    """Set ``latest_version`` on each entity node whose version is behind the current one.

    Each entity is compared with the current version on its own chip, since qubit ids repeat
    across chips and versions are numbered per chip.
    """
    entity_nodes = [
        (n, n.entity) for n in nodes if n.node_type == "entity" and n.entity is not None
    ]
    if not entity_nodes:
        return
    keys = {(entity.chip_id, entity.parameter_name, entity.qid) for _, entity in entity_nodes}
    current_docs = parameter_version_repo.get_current_many(project_id, keys=sorted(keys))
    current_version_map = {
        (doc.chip_id, doc.parameter_name, doc.qid): doc.version for doc in current_docs
    }
    for node, entity in entity_nodes:
        current_ver = current_version_map.get((entity.chip_id, entity.parameter_name, entity.qid))
        if current_ver is not None and current_ver > entity.version:
            node.latest_version = current_ver
