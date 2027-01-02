"""An execution's tasks aggregated into one graph node per planned call."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services.execution import service as execution_service
from qdash.api.services.execution.graph import (
    MAX_SAMPLE_QIDS,
    MAX_SAMPLE_TASK_IDS,
    build_execution_graph,
)
from qdash.api.services.execution.service import ExecutionService
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.plugin_sdk import TaskWarning
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.execution_lock import MongoExecutionLockRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository, TaskGraphRow

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

PROJECT_ID = "proj-graph"
T0 = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
WARNING = TaskWarning(code="low_quality_level", message="borderline fit")


def row(
    task_id: str,
    name: str = "CheckRabi",
    *,
    qid: str = "0",
    status: str = "completed",
    upstream_id: str | None = "",
    call: tuple[str | None, str] | None = None,
    warnings: int = 0,
    start: int | None = 0,
    end: int | None = 10,
) -> TaskGraphRow:
    return TaskGraphRow(
        task_id=task_id,
        name=name,
        qid=qid,
        status=status,
        upstream_id=upstream_id,
        invocation=None if call is None else TaskInvocation(step_id=call[0], call_id=call[1]),
        warnings=[WARNING] * warnings,
        start_at=None if start is None else T0 + timedelta(seconds=start),
        end_at=None if end is None else T0 + timedelta(seconds=end),
    )


CHAIN = ("CheckResonatorSpectroscopy", "CheckQubitSpectroscopy", "CheckRabi", "CheckT1")
RABI_ID = '["task",null,"CheckRabi"]'
T1_ID = '["task",null,"CheckT1"]'


def call_id(step_id: str | None, call: str) -> str:
    """The node id of a planned call."""
    return json.dumps(["call", step_id, call], separators=(",", ":"))


def test_1024_qubits_running_four_calls_give_four_nodes() -> None:
    rows = [
        row(
            f"{name}-{qid}",
            name,
            qid=str(qid),
            call=("bringup", name),
            upstream_id=f"{CHAIN[index - 1]}-{qid}" if index else "",
            start=index * 100 + qid % 7,
            end=index * 100 + 50,
        )
        for index, name in enumerate(CHAIN)
        for qid in range(1024)
    ]

    graph = build_execution_graph("exec-1", rows)

    assert (graph.total_tasks, graph.aggregated, len(graph.nodes)) == (4096, True, 4)
    assert [node.node_id for node in graph.nodes] == [call_id("bringup", name) for name in CHAIN]
    assert all(node.total == node.completed == 1024 for node in graph.nodes)
    assert all(node.qids == sorted(str(q) for q in range(1024)) for node in graph.nodes)
    assert all(len(node.sample_task_ids) == MAX_SAMPLE_TASK_IDS for node in graph.nodes)
    assert [(e.source, e.target, e.count) for e in graph.edges] == [
        (call_id("bringup", a), call_id("bringup", b), 1024) for a, b in pairwise(CHAIN)
    ]
    rabi = graph.nodes[2]
    assert (rabi.start_at, rabi.end_at) == (
        T0 + timedelta(seconds=200),
        T0 + timedelta(seconds=250),
    )
    assert rabi.elapsed_time == timedelta(seconds=50)
    assert all(node.qid_count == 1024 for node in graph.nodes)
    assert all(node.sample_qids == node.qids[:MAX_SAMPLE_QIDS] for node in graph.nodes)
    assert len(graph.model_dump_json()) < 30_000

    without_qids = build_execution_graph("exec-1", rows, include_qids=False)

    assert [node.model_dump(exclude={"qids"}) for node in without_qids.nodes] == [
        node.model_dump(exclude={"qids"}) for node in graph.nodes
    ]
    assert all(node.qids == [] for node in without_qids.nodes)
    assert len(without_qids.model_dump_json()) < 8_000


@pytest.mark.parametrize(
    ("statuses", "rolled_up"),
    [
        (["completed", "failed", "running"], "running"),
        (["completed", "scheduled", "failed"], "failed"),
        (["completed", "cancelled", "scheduled"], "scheduled"),
        (["completed", "cancelled"], "cancelled"),
        (["pending", "completed"], "completed"),
        (["pending"], "pending"),
        (["skipped", "pending"], "pending"),
        (["skipped", "aborted"], "aborted"),
    ],
)
def test_a_node_shows_its_most_significant_status(statuses: list[str], rolled_up: str) -> None:
    rows = [row(f"t{i}", status=status) for i, status in enumerate(statuses)]

    [node] = build_execution_graph("exec-1", rows).nodes

    assert node.status == rolled_up


def test_a_node_counts_statuses_warnings_and_targets() -> None:
    rows = [
        row("a", qid="3", status="completed", warnings=2),
        row("b", qid="1", status="failed", warnings=1),
        row("c", qid="3", status="cancelled"),
        row("d", qid="", status="skipped"),
    ]

    [node] = build_execution_graph("exec-1", rows).nodes

    assert (node.total, node.completed, node.failed, node.cancelled, node.running) == (
        4,
        1,
        1,
        1,
        0,
    )
    assert (node.skipped, node.warning_count) == (1, 3)
    # A repeated target counts once, and a task without one is not a target.
    assert (node.qids, node.qid_count, node.sample_qids) == (["1", "3"], 2, ["1", "3"])


def test_an_open_node_has_no_end_and_samples_problems_first() -> None:
    rows = [row(f"ok{i}", qid=str(i)) for i in range(30)]
    rows += [row("late", status="running", end=None), row("bad", status="failed")]

    [node] = build_execution_graph("exec-1", rows).nodes

    assert (node.status, node.end_at, node.elapsed_time) == ("running", None, None)
    assert node.start_at == T0
    assert node.sample_task_ids[:2] == ["bad", "late"]
    assert len(node.sample_task_ids) == MAX_SAMPLE_TASK_IDS


def test_calls_of_one_task_stay_apart_and_older_results_group_by_name() -> None:
    rows = [
        row("c1", call=("ramsey", "coarse")),
        row("f1", call=("ramsey", "fine"), upstream_id="c1"),
        row("f2", call=("ramsey", "fine"), upstream_id="f1"),
        row("o1", "CheckT1"),
        row("o2", "CheckT1", upstream_id="missing"),
    ]

    graph = build_execution_graph("exec-1", rows)

    assert [(n.node_id, n.label, n.step_id, n.call_id, n.total) for n in graph.nodes] == [
        (call_id("ramsey", "coarse"), "CheckRabi (coarse)", "ramsey", "coarse", 1),
        (call_id("ramsey", "fine"), "CheckRabi (fine)", "ramsey", "fine", 2),
        (T1_ID, "CheckT1", None, None, 2),
    ]
    # The fine call's second task ran on the first: a link inside one node is no edge.
    assert [(e.source, e.target, e.count) for e in graph.edges] == [
        (call_id("ramsey", "coarse"), call_id("ramsey", "fine"), 1)
    ]


def test_an_execution_of_one_task_per_call_is_not_aggregated() -> None:
    graph = build_execution_graph("exec-1", [row("a"), row("b", "CheckT1")])

    assert (graph.aggregated, len(graph.nodes)) == (False, 2)
    assert build_execution_graph("exec-1", []).model_dump() == {
        "execution_id": "exec-1",
        "total_tasks": 0,
        "aggregated": False,
        "nodes": [],
        "edges": [],
        "tasks": [],
    }


def test_include_tasks_returns_lightweight_per_task_entries() -> None:
    rows = [
        row("rabi-0", "CheckRabi", qid="0", start=0, end=5),
        row(
            "t1-0",
            "CheckT1",
            qid="0",
            status="failed",
            upstream_id="rabi-0",
            warnings=1,
            start=5,
            end=12,
        ),
    ]

    without_tasks = build_execution_graph("exec-1", rows)
    assert without_tasks.tasks == []

    with_tasks = build_execution_graph("exec-1", rows, include_tasks=True)
    assert [
        (t.task_id, t.node_id, t.qid, t.status, t.upstream_id, t.warning_count, t.elapsed_time)
        for t in with_tasks.tasks
    ] == [
        ("rabi-0", RABI_ID, "0", "completed", None, 0, timedelta(seconds=5)),
        ("t1-0", T1_ID, "0", "failed", "rabi-0", 1, timedelta(seconds=7)),
    ]


def _execution(execution_id: str, *, note: dict[str, Any] | None = None) -> None:
    ExecutionHistoryDocument(
        project_id=PROJECT_ID,
        username="tester",
        name="flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note=note or {},
        status="completed",
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).save()


def _task(execution_id: str, task_id: str, qid: str, *, upstream_id: str = "") -> None:
    TaskResultHistoryDocument(
        project_id=PROJECT_ID,
        username="tester",
        task_id=task_id,
        name="CheckRabi" if not upstream_id else "CheckT1",
        qid=qid,
        upstream_id=upstream_id,
        status="completed",
        message="",
        input_parameters={"heavy": {"value": 1.0}},
        output_parameters={},
        output_parameter_names=[],
        note={"large": "x" * 1000},
        figure_path=[],
        start_at=T0,
        end_at=T0 + timedelta(seconds=5),
        elapsed_time=5.0,
        task_type="qubit",
        system_info=SystemInfoModel(),
        execution_id=execution_id,
        tags=[],
        chip_id="chip-1",
        warnings=[WARNING],
    ).save()


def _seed_execution() -> None:
    _execution("exec-1", note={"flow_run_id": "flow-run-1"})
    for qid in ("0", "1", "2"):
        _task("exec-1", f"rabi-{qid}", qid)
        _task("exec-1", f"t1-{qid}", qid, upstream_id=f"rabi-{qid}")


@pytest.mark.usefixtures("init_db")
def test_graph_rows_keep_call_settings_in_mongodb_and_break_ties_by_task_id() -> None:
    _execution("exec-2")
    for task_id in ("t-c", "t-a", "t-b"):
        _task("exec-2", task_id, "0")
    planned = TaskResultHistoryDocument.find_one({"project_id": PROJECT_ID, "task_id": "t-a"}).run()
    assert planned is not None
    planned.invocation = TaskInvocation(
        step_id="coarse", call_id="fine", settings={"run": {"sweep": list(range(1000))}}
    )
    planned.save()

    rows = MongoTaskResultHistoryRepository().list_graph_rows_by_execution(
        project_id=PROJECT_ID, execution_id="exec-2"
    )

    # The same start time: ordered by task_id.
    assert [r.task_id for r in rows] == ["t-a", "t-b", "t-c"]
    assert rows[0].invocation == TaskInvocation(step_id="coarse", call_id="fine")
    assert rows[1].invocation is None


def _service() -> ExecutionService:
    return ExecutionService(
        execution_history_repository=MongoExecutionHistoryRepository(),
        execution_lock_repository=MongoExecutionLockRepository(),
        task_result_history_repository=MongoTaskResultHistoryRepository(),
    )


@pytest.mark.usefixtures("init_db")
def test_the_service_reads_the_graph_rows_and_accepts_a_flow_run_alias() -> None:
    _seed_execution()

    graph = _service().get_execution_graph(PROJECT_ID, "exec-1")
    by_alias = _service().get_execution_graph(PROJECT_ID, "flow-run-1")

    assert graph is not None and by_alias == graph
    assert [(n.node_id, n.total, n.warning_count) for n in graph.nodes] == [
        (RABI_ID, 3, 3),
        (T1_ID, 3, 3),
    ]
    assert [(e.source, e.target, e.count) for e in graph.edges] == [(RABI_ID, T1_ID, 3)]
    assert graph.tasks == []

    with_tasks = _service().get_execution_graph(PROJECT_ID, "exec-1", include_tasks=True)
    assert with_tasks is not None
    assert len(with_tasks.tasks) == 6
    assert {t.node_id for t in with_tasks.tasks} == {RABI_ID, T1_ID}
    assert _service().get_execution_graph(PROJECT_ID, "missing") is None


@pytest.mark.usefixtures("init_db")
def test_graph_rows_leave_parameters_and_notes_in_mongodb() -> None:
    _seed_execution()

    rows = MongoTaskResultHistoryRepository().list_graph_rows_by_execution(
        project_id=PROJECT_ID, execution_id="exec-1"
    )

    assert len(rows) == 6
    assert set(TaskGraphRow.model_fields) == {
        "task_id",
        "name",
        "qid",
        "status",
        "upstream_id",
        "invocation",
        "warnings",
        "start_at",
        "end_at",
        "elapsed_time",
    }
    assert rows[0].elapsed_time == 5.0 and rows[0].warnings == [WARNING]


@pytest.fixture
def auth_headers(init_db: Any) -> dict[str, str]:
    user = UserDocument(
        username="graph_user",
        hashed_password="hashed",
        access_token="graph_token",
        default_project_id=PROJECT_ID,
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectDocument(
        project_id=PROJECT_ID,
        name="Graph Project",
        owner_user_id=user.user_id,
        owner_username="graph_user",
    ).insert()
    ProjectMembershipDocument(
        project_id=PROJECT_ID,
        user_id=user.user_id,
        username="graph_user",
        role=ProjectRole.VIEWER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="graph_user",
    ).insert()
    return {"Authorization": "Bearer graph_token", "X-Project-Id": PROJECT_ID}


def test_the_graph_route_returns_the_graph_or_404(
    test_client: TestClient, auth_headers: dict[str, str]
) -> None:
    _seed_execution()

    found = test_client.get("/executions/exec-1/graph", headers=auth_headers)
    missing = test_client.get("/executions/missing/graph", headers=auth_headers)

    assert found.status_code == 200, found.text
    body = found.json()
    assert (body["execution_id"], body["total_tasks"], body["aggregated"]) == ("exec-1", 6, True)
    assert [node["node_id"] for node in body["nodes"]] == [RABI_ID, T1_ID]
    assert body["nodes"][0]["elapsed_time"] == "0:00:05"
    assert body["edges"] == [{"source": RABI_ID, "target": T1_ID, "count": 3}]
    assert missing.status_code == 404


def test_the_graph_route_leaves_the_target_lists_out_on_request(
    test_client: TestClient, auth_headers: dict[str, str]
) -> None:
    _seed_execution()

    full = test_client.get("/executions/exec-1/graph", headers=auth_headers).json()
    light = test_client.get(
        "/executions/exec-1/graph", params={"include_qids": False}, headers=auth_headers
    ).json()

    assert [node["qids"] for node in full["nodes"]] == [["0", "1", "2"]] * 2
    assert light["nodes"] == [{**node, "qids": []} for node in full["nodes"]]
    assert light["nodes"][0]["qid_count"] == 3
    assert light["nodes"][0]["sample_qids"] == ["0", "1", "2"]


def test_the_execution_route_leaves_the_tasks_out_on_request(
    test_client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_execution()
    full = test_client.get("/executions/exec-1", headers=auth_headers).json()

    def read_tasks(*_args: object) -> None:
        pytest.fail("the task results were read")

    monkeypatch.setattr(execution_service, "fetch_execution_tasks", read_tasks)
    for execution_id in ("exec-1", "flow-run-1"):
        response = test_client.get(
            f"/executions/{execution_id}", params={"include_tasks": False}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json() == {**full, "task": []}
    assert len(full["task"]) == 6


def test_a_span_that_ends_before_it_starts_has_no_elapsed_time() -> None:
    # One task recorded only its end, the other only its start, a second later.
    rows = [row("a", start=None, end=0), row("b", start=1, end=None)]

    [node] = build_execution_graph("exec-1", rows).nodes

    assert (node.start_at, node.end_at) == (T0 + timedelta(seconds=1), T0)
    assert node.elapsed_time is None


def test_naive_and_aware_times_are_compared_in_utc() -> None:
    tokyo = timezone(timedelta(hours=9))
    naive = TaskGraphRow.model_construct(
        task_id="a",
        name="CheckRabi",
        qid="0",
        status="completed",
        upstream_id="",
        invocation=None,
        warnings=[],
        # Naive times, as an ISO string without an offset parses; read as UTC.
        start_at=T0.replace(tzinfo=None),
        end_at=(T0 + timedelta(seconds=5)).replace(tzinfo=None),
        elapsed_time=None,
    )
    aware = row("b", start=None, end=None).model_copy(
        update={
            "start_at": datetime(2026, 12, 30, 18, 0, 2, tzinfo=tokyo),
            "end_at": datetime(2026, 12, 30, 18, 0, 10, tzinfo=tokyo),
        }
    )

    [node] = build_execution_graph("exec-1", [naive, aware]).nodes

    assert (node.start_at, node.end_at) == (T0, T0 + timedelta(seconds=10))
    assert node.elapsed_time == timedelta(seconds=10)


def test_older_results_and_planned_calls_never_share_a_node() -> None:
    rows = [
        row("legacy", "Rabi"),
        row("planned", "Rabi", call=(None, "Rabi"), upstream_id="legacy"),
    ]

    graph = build_execution_graph("exec-1", rows)

    legacy, planned = graph.nodes
    assert (legacy.node_id, legacy.call_id) == ('["task",null,"Rabi"]', None)
    assert (planned.node_id, planned.call_id) == (call_id(None, "Rabi"), "Rabi")
    assert (legacy.label, planned.label) == ("Rabi", "Rabi")
    assert [(e.source, e.target, e.count) for e in graph.edges] == [
        (legacy.node_id, planned.node_id, 1)
    ]


def test_dots_in_names_never_make_two_groups_share_an_id() -> None:
    rows = [
        row("a", "X", call=("s", "a")),
        row("b", "X", call=(None, "s.a"), upstream_id="a"),
        row("c", "s.a", upstream_id="b"),
    ]

    graph = build_execution_graph("exec-1", rows)

    ids = [node.node_id for node in graph.nodes]
    assert len(set(ids)) == 3
    assert [(e.source, e.target) for e in graph.edges] == [(ids[0], ids[1]), (ids[1], ids[2])]
    assert all(edge.source != edge.target for edge in graph.edges)


def test_an_empty_upstream_id_links_nothing() -> None:
    rows = [row("", "Legacy"), row("b", "CheckT1", upstream_id="")]

    assert build_execution_graph("exec-1", rows).edges == []


def test_graph_rows_read_only_the_invocations_call_identity() -> None:
    projection = TaskGraphRow.Settings.projection

    assert "invocation" not in projection
    assert (projection["invocation.step_id"], projection["invocation.call_id"]) == (1, 1)


def test_a_span_longer_than_an_elapsed_time_may_be_has_none() -> None:
    year_and_a_second = 365 * 24 * 3600 + 1
    rows = [row("a", start=0, end=None), row("b", start=None, end=year_and_a_second)]

    [node] = build_execution_graph("exec-1", rows).nodes

    assert (node.start_at, node.end_at) == (T0, T0 + timedelta(seconds=year_and_a_second))
    assert node.elapsed_time is None
    assert node.model_dump(mode="json")["elapsed_time"] is None


def test_a_task_without_an_id_links_nothing() -> None:
    rows = [row("rabi", "CheckRabi"), row("", "CheckT1", upstream_id="rabi")]

    assert build_execution_graph("exec-1", rows).edges == []


@pytest.mark.usefixtures("init_db")
def test_the_route_serves_a_node_whose_span_exceeds_an_elapsed_time(
    test_client: TestClient, auth_headers: dict[str, str]
) -> None:
    _execution("exec-3")
    _task("exec-3", "early", "0")
    _task("exec-3", "late", "1")
    stretched = TaskResultHistoryDocument.find_one(
        {"project_id": PROJECT_ID, "task_id": "late"}
    ).run()
    assert stretched is not None
    stretched.end_at = T0 + timedelta(days=365, seconds=1)
    stretched.save()

    response = test_client.get("/executions/exec-3/graph", headers=auth_headers)

    assert response.status_code == 200, response.text
    [node] = response.json()["nodes"]
    assert node["elapsed_time"] is None and node["end_at"] is not None
