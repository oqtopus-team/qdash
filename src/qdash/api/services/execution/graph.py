"""An execution's tasks aggregated into a graph of planned calls.

An execution on 1,024 qubits records thousands of task results; a graph with one node per
result is too large to draw or read. This module groups the results by the planned call
that ran them, so the graph follows the plan, and rolls each group's statuses, warnings,
targets and times up into one node. Edges keep the upstream relation between groups.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from qdash.api.schemas.execution import (
    ExecutionGraphEdge,
    ExecutionGraphNode,
    ExecutionGraphResponse,
    ExecutionGraphTask,
)
from qdash.common.utils.datetime import MAX_ELAPSED_TIME_SECONDS
from qdash.datamodel.graph_node_id import GraphNodeKey, format_graph_node_id

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import timedelta

    from qdash.repository.task_result_history import TaskGraphRow

# The status a node shows: the first of these any of its tasks has.
_STATUS_PRECEDENCE = ("running", "failed", "scheduled", "cancelled", "completed", "pending")
# Tasks that have not ended, so the node has no end time yet.
_OPEN_STATUSES = frozenset({"running", "scheduled", "pending"})
# Task IDs a node carries to open one of its results, problems first.
MAX_SAMPLE_TASK_IDS = 20
_SAMPLE_FIRST = ("failed", "running")
# Targets a node names even when the full list is left out.
MAX_SAMPLE_QIDS = 8


@dataclass
class _Group:
    key: GraphNodeKey
    task_name: str
    rows: list[TaskGraphRow] = field(default_factory=list)


def _group_key(row: TaskGraphRow) -> GraphNodeKey:
    """The planned call that ran ``row``, or its task name without an invocation."""
    if row.invocation is not None:
        return GraphNodeKey("call", row.invocation.step_id, row.invocation.call_id)
    return GraphNodeKey("task", None, row.name)


def _utc(moment: datetime) -> datetime:
    """``moment`` in UTC; a naive datetime is read as UTC, as MongoDB stores times."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _rolled_up_status(statuses: set[str]) -> str:
    """The most significant status, or the first other one, sorted, for unknown ones."""
    for status in _STATUS_PRECEDENCE:
        if status in statuses:
            return status
    return min(statuses) if statuses else "pending"


def _sample_task_ids(rows: Sequence[TaskGraphRow]) -> list[str]:
    ordered = [row for status in _SAMPLE_FIRST for row in rows if row.status == status]
    ordered += [row for row in rows if row.status not in _SAMPLE_FIRST]
    return [row.task_id for row in ordered[:MAX_SAMPLE_TASK_IDS]]


def _node(group: _Group, *, include_qids: bool) -> ExecutionGraphNode:
    rows = group.rows
    qids = sorted({row.qid for row in rows if row.qid})
    statuses = [row.status for row in rows]
    starts = [_utc(row.start_at) for row in rows if row.start_at is not None]
    ends = [_utc(row.end_at) for row in rows if row.end_at is not None]
    start_at = min(starts) if starts else None
    end_at = None
    if ends and not any(status in _OPEN_STATUSES for status in statuses):
        end_at = max(ends)
    # Tasks recorded with only one of their times can end the span before it starts, and
    # stale times can stretch it past what an elapsed time may be; neither has a duration.
    elapsed: timedelta | None = None
    if start_at is not None and end_at is not None:
        span = end_at - start_at
        if 0 <= span.total_seconds() <= MAX_ELAPSED_TIME_SECONDS:
            elapsed = span
    kind, step_id, name = group.key
    call_id = name if kind == "call" else None
    label = group.task_name
    if call_id is not None and call_id != group.task_name:
        label = f"{group.task_name} ({call_id})"
    return ExecutionGraphNode(
        node_id=format_graph_node_id(group.key),
        label=label,
        task_name=group.task_name,
        call_id=call_id,
        step_id=step_id,
        status=_rolled_up_status(set(statuses)),
        total=len(rows),
        completed=statuses.count("completed"),
        running=statuses.count("running"),
        scheduled=statuses.count("scheduled"),
        failed=statuses.count("failed"),
        cancelled=statuses.count("cancelled"),
        skipped=statuses.count("skipped"),
        warning_count=sum(len(row.warnings) for row in rows),
        qids=qids if include_qids else [],
        qid_count=len(qids),
        sample_qids=qids[:MAX_SAMPLE_QIDS],
        sample_task_ids=_sample_task_ids(rows),
        start_at=start_at,
        end_at=end_at,
        elapsed_time=elapsed,
    )


def _task_elapsed(row: TaskGraphRow) -> timedelta | None:
    if row.start_at is None or row.end_at is None:
        return None
    span = _utc(row.end_at) - _utc(row.start_at)
    if 0 <= span.total_seconds() <= MAX_ELAPSED_TIME_SECONDS:
        return span
    return None


def build_execution_graph(
    execution_id: str,
    rows: Sequence[TaskGraphRow],
    *,
    include_qids: bool = True,
    include_tasks: bool = False,
) -> ExecutionGraphResponse:
    """Aggregate ``rows``, an execution's task results, into one node per planned call.

    Tasks are grouped by the ``step_id`` and ``call_id`` of their invocation, or by task
    name without one, in the order groups first appear. An edge links two groups when a
    task of the second records a task of the first as its upstream (``upstream_id``); its
    ``count`` is the number of such tasks. Links inside a group, and empty task or
    upstream IDs, link nothing.

    Without ``include_qids`` the nodes leave ``qids`` empty and keep only ``qid_count`` and
    ``sample_qids``, so the size of the graph does not depend on the number of targets.
    """
    groups: dict[GraphNodeKey, _Group] = {}
    keyed: list[tuple[TaskGraphRow, GraphNodeKey]] = []
    group_of_task: dict[str, GraphNodeKey] = {}
    for row in rows:
        key = _group_key(row)
        group = groups.get(key)
        if group is None:
            group = groups[key] = _Group(key, row.name)
        group.rows.append(row)
        keyed.append((row, key))
        if row.task_id:
            group_of_task[row.task_id] = key

    counts: dict[tuple[GraphNodeKey, GraphNodeKey], int] = {}
    for row, target in keyed:
        # A task without an ID, or with no upstream task, links nothing.
        if not row.task_id or row.upstream_id in (None, ""):
            continue
        source = group_of_task.get(row.upstream_id)
        if source is not None and source != target:
            counts[source, target] = counts.get((source, target), 0) + 1

    nodes = [_node(group, include_qids=include_qids) for group in groups.values()]
    tasks = (
        [
            ExecutionGraphTask(
                task_id=row.task_id,
                node_id=format_graph_node_id(key),
                name=row.name,
                qid=row.qid,
                status=row.status,
                upstream_id=row.upstream_id or None,
                warning_count=len(row.warnings),
                elapsed_time=_task_elapsed(row),
            )
            for row, key in keyed
            if row.task_id
        ]
        if include_tasks
        else []
    )
    return ExecutionGraphResponse(
        execution_id=execution_id,
        total_tasks=len(rows),
        aggregated=len(nodes) < len(rows),
        nodes=nodes,
        edges=[
            ExecutionGraphEdge(
                source=format_graph_node_id(source),
                target=format_graph_node_id(target),
                count=count,
            )
            for (source, target), count in counts.items()
        ],
        tasks=tasks,
    )
