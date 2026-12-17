"""Plain-dict contracts returned by the provenance repositories' graph and diff queries."""

from typing import Any, Literal, TypedDict


class LineageNode(TypedDict):
    """Node in a lineage graph."""

    id: str
    type: Literal["entity", "activity"]
    name: str
    metadata: dict[str, Any]


class LineageEdge(TypedDict):
    """Edge in a lineage graph."""

    source: str
    target: str
    relation_type: str


class LineageGraph(TypedDict):
    """Complete lineage graph."""

    nodes: list[LineageNode]
    edges: list[LineageEdge]


class ParameterDiff(TypedDict):
    """Difference between two parameter versions."""

    parameter_name: str
    qid: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    change_type: Literal["added", "removed", "changed"]
