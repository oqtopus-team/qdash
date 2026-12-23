"""The grouped Execution list of one chip: which rows exist, their order, and the page cut.

Rows are grouped before the page is cut. Membership comes from the resolvers the rest of QDash
uses — ``agent_execution_links`` for the executions an agent session's actions hold, and
``calibration_session_groups`` for a calibration session's pipeline runs and admitted agent
sessions — so an execution is in at most one row. The rows of the cut page are assembled in
``execution_group_rows``. Nothing here writes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.schemas.execution_group import ListExecutionGroupsResponse
from qdash.api.services.calibration_session.agent_execution_links import resolve_chip_links, utc
from qdash.api.services.calibration_session.agent_session_group_summary import EPOCH
from qdash.api.services.calibration_session.groups import resolve_chip_calibration_groups
from qdash.api.services.execution import day_window
from qdash.api.services.execution_group_rows import (
    MAX_LIST_CHILDREN,
    PageEntry,
    RowKind,
    page_items,
)
from qdash.repository.execution_history import MongoExecutionHistoryRepository

if TYPE_CHECKING:
    from datetime import datetime


def list_execution_groups(
    *,
    project_id: str,
    chip_id: str,
    skip: int = 0,
    limit: int = 20,
    date: str | None = None,
    timezone: str = "UTC",
) -> ListExecutionGroupsResponse:
    """A page of rows, newest first: calibration sessions, agent sessions, and executions.

    Rows are grouped before the page is cut, so a session is one row with all of its
    executions. A calibration session row holds the step executions of its pipeline runs
    and its admitted agent sessions (each nested with its own executions); an agent session
    outside one is its own row; every other execution is its own row, ordered by its start
    as in the ungrouped list. A session row is ordered by its latest activity: its latest
    execution start, or its creation before the first. With ``date``, an execution row
    needs its start on that day and a session row its creation or an execution start on
    it; the row is then ordered by its latest activity of that day and still lists every
    execution.
    """
    window = day_window(date, timezone) if date is not None and date != "" else None
    links = resolve_chip_links(project_id, chip_id)
    calib = resolve_chip_calibration_groups(project_id, chip_id, links)

    def in_window(moment: datetime | None) -> bool:
        if window is None:
            return True
        return moment is not None and window[0] <= moment < window[1]

    def agent_moments(session_id: str) -> list[datetime]:
        return [links.session_created[session_id]] + [
            link.start_at
            for link in links.by_session.get(session_id, [])
            if link.start_at is not None
        ]

    rows: list[tuple[datetime, RowKind, str]] = []
    for session_id in links.session_created:
        if session_id in calib.agent_parent:
            continue
        moments = [m for m in agent_moments(session_id) if in_window(m)]
        if moments:
            rows.append((max(moments), "agent_session", session_id))
    for cs_id, doc in calib.sessions.items():
        moments = [utc(doc.get("created_at")) or EPOCH]
        for run in calib.runs.get(cs_id, []):
            moments += [
                e.start_at
                for e in calib.run_executions.get(str(run["run_id"]), [])
                if e.start_at is not None
            ]
        for agent_id in calib.agents.get(cs_id, []):
            moments += agent_moments(agent_id)
        moments = [m for m in moments if in_window(m)]
        if moments:
            rows.append((max(moments), "calibration_session", cs_id))
    rows.sort(key=lambda row: (row[0], row[2]), reverse=True)

    # Every grouped execution was read from this chip with its start, and execution IDs are
    # unique in a project, so the grouped ones in the window are counted here instead of
    # being excluded from the count with a ``$nin`` of every grouped ID.
    grouped_starts: dict[str, datetime | None] = {
        execution_id: link.start_at for execution_id, link in links.by_execution.items()
    }
    for executions in calib.run_executions.values():
        grouped_starts.update({e.execution_id: e.start_at for e in executions})
    grouped_in_window = sum(1 for start_at in grouped_starts.values() if in_window(start_at))
    history = MongoExecutionHistoryRepository()
    total_executions = history.count_by_chip(
        project_id=project_id, chip_id=chip_id, started_between=window
    )
    ungrouped_total = total_executions - grouped_in_window
    # The merged order needs at most skip + limit rows of each kind.
    heads = history.list_heads_by_chip(
        project_id=project_id,
        chip_id=chip_id,
        started_between=window,
        excluding=frozenset(grouped_starts),
        limit=skip + limit,
    )

    merged: list[PageEntry] = []
    i = j = 0
    while len(merged) < skip + limit and (i < len(rows) or j < len(heads)):
        row_at = rows[i][0] if i < len(rows) else None
        head_at = utc(heads[j].get("start_at")) if j < len(heads) else None
        take_row = i < len(rows) and (
            j >= len(heads) or head_at is None or (row_at or EPOCH) >= head_at
        )
        if take_row:
            merged.append((rows[i][1], rows[i][2], row_at))
            i += 1
        else:
            merged.append(("execution", str(heads[j]["execution_id"]), head_at))
            j += 1
    page = merged[skip : skip + limit]

    items = page_items(project_id, page, links, calib, in_window)
    agent_rows = sum(1 for row in rows if row[1] == "agent_session")
    return ListExecutionGroupsResponse(
        items=items,
        total=ungrouped_total + len(rows),
        total_executions=total_executions,
        grouped_executions=total_executions - ungrouped_total,
        agent_sessions=agent_rows,
        calibration_sessions=len(rows) - agent_rows,
        skip=skip,
        limit=limit,
        children_limit=MAX_LIST_CHILDREN,
    )
