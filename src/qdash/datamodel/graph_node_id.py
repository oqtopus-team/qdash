"""The identity of one node of an execution graph, and its text form.

The graph groups an execution's task results by it, and the task result list selects one
node's results with it, so both read and write the text here.
"""

from __future__ import annotations

import json
from typing import Literal, NamedTuple


class GraphNodeKey(NamedTuple):
    """What the task results of one graph node have in common.

    ``("call", step_id, call_id)`` is a planned call, whose ``step_id`` may be None, and
    ``("task", None, task_name)`` the results recorded before task calls existed, which have
    no invocation. The two never share a node.
    """

    kind: Literal["call", "task"]
    step_id: str | None
    name: str


def format_graph_node_id(key: GraphNodeKey) -> str:
    """``key`` as a string no other key maps to, whatever its names contain."""
    return json.dumps(list(key), separators=(",", ":"))


def parse_graph_node_id(node_id: str) -> GraphNodeKey:
    """The key :func:`format_graph_node_id` wrote as ``node_id``.

    Raises:
        ValueError: ``node_id`` is not the text of a key.
    """
    msg = 'expected ["call", step_id or null, call_id] or ["task", null, task_name]'
    try:
        parts = json.loads(node_id)
        # A lone surrogate is valid JSON text but no name MongoDB can store.
        node_id.encode()
        json.dumps(parts, ensure_ascii=False).encode()
    except (ValueError, RecursionError) as err:
        raise ValueError(msg) from err
    match parts:
        case ["call", str() | None as step_id, str() as call_id]:
            return GraphNodeKey("call", step_id, call_id)
        case ["task", None, str() as task_name]:
            return GraphNodeKey("task", None, task_name)
        case _:
            raise ValueError(msg)
