from __future__ import annotations

import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest

from qdash.api.services.execution.graph import build_execution_graph
from qdash.api.services.reanalysis.resolution import ReanalyzabilityLookup
from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.repository.task_result_record import MongoTaskResultRecordRepository

if TYPE_CHECKING:
    from qdash.repository.protocols import ChipRepository, TaskResultHistoryRepository


class _TaskResultDoc(SimpleNamespace):
    saved: bool = False

    def save(self) -> None:
        self.saved = True


class _ChipRepo:
    def get_qubit_ids(self, project_id: str, chip_id: str) -> list[str]:
        return ["0", "1", "2"]

    def get_coupling_ids(self, project_id: str, chip_id: str) -> list[str]:
        return ["0-1"]

    def get_historical_qubit_ids(self, project_id: str, chip_id: str, date: str) -> list[str]:
        return ["0", "1"]

    def get_historical_coupling_ids(self, project_id: str, chip_id: str, date: str) -> list[str]:
        return ["0-1"]


class _TaskResultRepo:
    def __init__(self, docs: list[_TaskResultDoc]) -> None:
        self.docs = docs
        self.last_query: dict[str, Any] | None = None
        self.last_latest_call: dict[str, Any] | None = None

    def find(
        self,
        query: dict[str, Any],
        sort: list[tuple[str, Any]] | None = None,
        limit: int | None = None,
    ) -> list[_TaskResultDoc]:
        self.last_query = query
        return self.docs

    def find_with_projection(
        self,
        query: dict[str, Any],
        projection_model: Any,
        sort: list[tuple[str, Any]] | None = None,
        limit: int | None = None,
    ) -> list[_TaskResultDoc]:
        self.last_query = query
        return self.docs

    def find_latest_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[_TaskResultDoc]:
        self.last_latest_call = {
            "project_id": project_id,
            "chip_id": chip_id,
            "qids": qids,
            "task_names": task_names,
        }
        return self.docs


def _doc(task_id: str, qid: str, end_at: datetime) -> _TaskResultDoc:
    return _TaskResultDoc(
        project_id="proj-1",
        user_id="user-1",
        username="alice",
        task_id=task_id,
        name="CheckRabi",
        upstream_id="",
        status="completed",
        message="",
        stack_trace="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=[],
        run_parameters={},
        note={},
        figure_path=[],
        json_figure_path=[],
        raw_data_path=[],
        start_at=end_at - timedelta(minutes=1),
        end_at=end_at,
        elapsed_time=timedelta(minutes=1),
        task_type="qubit",
        system_info=SystemInfoModel(),
        qid=qid,
        execution_id=f"exec-{task_id}",
        tags=[],
        chip_id="chip-1",
        source_task_id=None,
        # Results recorded before task calls have no invocation.
        invocation=None,
        warnings=[],
        # Results recorded before backends were stored name none.
        backend=None,
    )


def _service(repo: _TaskResultRepo) -> TaskResultService:
    return TaskResultService(
        chip_repository=cast("ChipRepository", _ChipRepo()),
        task_result_repository=cast("TaskResultHistoryRepository", repo),
    )


def test_get_latest_results_keeps_latest_per_qid_and_fills_missing() -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    # qid "0" has two rows (newest first, as the repo returns latest-per-group);
    # qid "1" has one; qid "2" (from _ChipRepo.get_qubit_ids) has none.
    docs = [
        _doc("q0-new", "0", now),
        _doc("q0-old", "0", now - timedelta(days=1)),
        _doc("q1", "1", now),
    ]
    repo = _TaskResultRepo(docs)

    resp = _service(repo).get_latest_results("proj-1", "chip-1", "CheckRabi", "qubit")

    assert resp.task_name == "CheckRabi"
    # latest kept per qid
    assert resp.result["0"].task_id == "q0-new"
    assert resp.result["1"].task_id == "q1"
    # missing qid gets a default (qubit view) placeholder, not an error
    assert resp.result["2"].task_id is None
    assert resp.result["2"].name == "CheckRabi"
    # uses the optimized DB-side path scoped to the single requested task
    assert repo.last_latest_call is not None
    assert repo.last_latest_call["task_names"] == ["CheckRabi"]
    assert repo.last_latest_call["qids"] == ["0", "1", "2"]


def test_get_latest_results_coupling_uses_coupling_ids() -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    doc = _doc("c01", "0-1", now)
    doc.task_type = "coupling"
    repo = _TaskResultRepo([doc])

    resp = _service(repo).get_latest_results("proj-1", "chip-1", "CheckCrossResonance", "coupling")

    assert resp.result["0-1"].task_id == "c01"
    # coupling ids come from the chip repo, single task name is forwarded
    assert repo.last_latest_call is not None
    assert repo.last_latest_call["qids"] == ["0-1"]
    assert repo.last_latest_call["task_names"] == ["CheckCrossResonance"]


def _insert_task_result(**fields: Any) -> None:
    """Store a task result row as the worker writes it."""
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    TaskResultHistoryDocument.get_collection().insert_one(
        _stored_task_result(**fields).to_bson(include_id=False)
    )


def test_list_task_results_filters_failed_rows_and_paginates(init_db: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    _insert_task_result(
        task_id="failed-q0",
        qid="0",
        start_at=now,
        status="failed",
        message="RuntimeError: bad calibration",
        stack_trace="Traceback...",
    )
    _insert_task_result(
        task_id="failed-q1",
        qid="1",
        start_at=now - timedelta(minutes=5),
        status="failed",
        message="Timeout waiting for backend",
    )
    _insert_task_result(
        task_id="completed-q2",
        qid="2",
        start_at=now - timedelta(minutes=10),
        message="calibration converged",
    )

    response = _service(_TaskResultRepo([])).list_task_results(
        project_id="proj-1",
        status="failed",
        chip_id="chip-1",
        message_contains="calibration",
        skip=0,
        limit=10,
    )

    assert response.total == 1
    assert response.status_counts == {"completed": 1, "failed": 1}
    assert [item.task_id for item in response.items] == ["failed-q0"]
    assert response.items[0].message == "RuntimeError: bad calibration"
    assert response.items[0].has_stack_trace is True
    assert response.items[0].invocation is None


def test_list_task_results_pages_newest_first_and_totals_every_status(init_db: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    for minutes, (task_id, status) in enumerate(
        [("t0", "completed"), ("t1", "failed"), ("t2", "completed"), ("t3", "running")]
    ):
        _insert_task_result(
            task_id=task_id, status=status, start_at=now - timedelta(minutes=minutes)
        )

    service = _service(_TaskResultRepo([]))
    first = service.list_task_results(project_id="proj-1", skip=0, limit=2)
    second = service.list_task_results(project_id="proj-1", skip=2, limit=2)

    assert [item.task_id for item in first.items] == ["t0", "t1"]
    assert [item.task_id for item in second.items] == ["t2", "t3"]
    assert first.total == 4
    assert first.status_counts == {"completed": 2, "failed": 1, "running": 1}
    assert first.items[0].has_stack_trace is False


def test_list_task_results_breaks_start_time_ties_by_task_id(init_db: Any) -> None:
    """Results that started together keep one order, so no page repeats or skips one."""
    same = datetime(2026, 5, 5, tzinfo=UTC)
    for task_id in ["t-c", "t-a", "t-d", "t-b"]:
        _insert_task_result(task_id=task_id, start_at=same)
    _insert_task_result(task_id="t-newest", start_at=same + timedelta(minutes=1))

    service = _service(_TaskResultRepo([]))
    pages = [
        service.list_task_results(project_id="proj-1", skip=skip, limit=2) for skip in (0, 2, 4)
    ]

    assert [item.task_id for page in pages for item in page.items] == [
        "t-newest",
        "t-a",
        "t-b",
        "t-c",
        "t-d",
    ]


def test_task_result_indexes_cover_the_list_sort() -> None:
    """Both list scopes, with and without a chip, sort on an index instead of in memory."""
    from pymongo import ASCENDING, DESCENDING

    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    keys = [
        list(index.document["key"].items()) for index in TaskResultHistoryDocument.Settings.indexes
    ]
    sort = [("start_at", DESCENDING), ("task_id", ASCENDING)]
    assert [("project_id", ASCENDING), ("chip_id", ASCENDING), *sort] in keys
    assert [("project_id", ASCENDING), *sort] in keys


def test_list_task_results_total_counts_only_the_stored_status_filtered_on(
    init_db: Any,
) -> None:
    """A row stored without a status is counted as unknown but never matches status=unknown."""
    _insert_task_result(task_id="blank", status="")
    _insert_task_result(task_id="done", status="completed")

    service = _service(_TaskResultRepo([]))
    unknown = service.list_task_results(project_id="proj-1", status="unknown")
    blank_filter = service.list_task_results(project_id="proj-1", status="")

    assert unknown.items == []
    assert unknown.total == 0
    assert unknown.status_counts == {"completed": 1, "unknown": 1}
    assert blank_filter.total == 2
    assert len(blank_filter.items) == 2


def test_list_task_results_reads_only_the_list_fields(init_db: Any) -> None:
    """Parameters, notes and raw data stay in MongoDB, so a row the full model rejects lists."""
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
    from qdash.repository.task_result_history import TaskResultListRow

    row = _stored_task_result(task_id="heavy").to_bson(include_id=False)
    row["input_parameters"] = "not a parameter map"
    row["note"] = {"stage_results": "x" * 1000}
    TaskResultHistoryDocument.get_collection().insert_one(row)

    response = _service(_TaskResultRepo([])).list_task_results(project_id="proj-1")

    assert [item.task_id for item in response.items] == ["heavy"]
    heavy = {
        "input_parameters",
        "output_parameters",
        "output_parameter_names",
        "run_parameters",
        "note",
        "json_figure_path",
        "raw_data_path",
        "system_info",
        "tags",
        "quality_metrics",
    }
    assert heavy.isdisjoint(TaskResultListRow.Settings.projection)


def test_list_task_results_counts_figures_without_exposing_paths(init_db: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    stored: dict[str, Any] = {
        "two": ["proj-1/fig/a.png", "proj-1/fig/b.png"],
        "blank": ["", " ", "proj-1/fig/a.png"],
        "empty": [],
        "null": None,
    }
    for minutes, (task_id, figure_path) in enumerate(stored.items()):
        _insert_raw_task_result(
            task_id=task_id, figure_path=figure_path, start_at=now - timedelta(minutes=minutes)
        )

    response = _service(_TaskResultRepo([])).list_task_results(project_id="proj-1")

    assert [(item.task_id, item.figure_count) for item in response.items] == [
        ("two", 2),
        ("blank", 1),
        ("empty", 0),
        ("null", 0),
    ]
    assert "fig/" not in response.model_dump_json()


def test_list_task_results_without_counts_skips_the_aggregation(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for task_id in ("t0", "t1", "t2"):
        _insert_raw_task_result(task_id=task_id)

    def refuse(self: MongoTaskResultRecordRepository, query: dict[str, Any]) -> None:
        pytest.fail("count_by_status must not run")

    monkeypatch.setattr(MongoTaskResultRecordRepository, "count_by_status", refuse)

    response = _service(_TaskResultRepo([])).list_task_results(
        project_id="proj-1", limit=2, include_counts=False
    )

    assert [item.task_id for item in response.items] == ["t0", "t1"]
    assert response.total == 2
    assert response.status_counts == {}


@pytest.mark.parametrize(
    ("sort_order", "pages"),
    [("desc", [["t2", "t1"], ["t0"]]), ("asc", [["t0", "t1"], ["t2"]])],
)
def test_list_task_results_pages_in_the_requested_order(
    init_db: Any, sort_order: Literal["desc", "asc"], pages: list[list[str]]
) -> None:
    start = datetime(2026, 5, 5, tzinfo=UTC)
    for hours, task_id in enumerate(("t0", "t1", "t2")):
        _insert_raw_task_result(task_id=task_id, start_at=start + timedelta(hours=hours))
    service = _service(_TaskResultRepo([]))

    responses = [
        service.list_task_results(project_id="proj-1", skip=skip, limit=2, sort_order=sort_order)
        for skip in (0, 2)
    ]

    assert [[item.task_id for item in response.items] for response in responses] == pages
    assert [response.total for response in responses] == [3, 3]


@pytest.mark.parametrize(
    ("sort_order", "expected"),
    [
        ("desc", ["t-new", "t-a", "t-b", "t-c", "t-old", "t-undated-a", "t-undated-b"]),
        ("asc", ["t-undated-b", "t-undated-a", "t-old", "t-c", "t-b", "t-a", "t-new"]),
    ],
)
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_list_task_results_follows_cursors_through_every_result(
    init_db: Any, sort_order: Literal["desc", "asc"], expected: list[str], limit: int
) -> None:
    """A page without a cursor is followed with ``skip``, as the start times may be missing."""
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    same = datetime(2026, 5, 5, 9, 0, 0, 123000, tzinfo=UTC)
    for task_id in ("t-b", "t-a", "t-c", "t-undated-a", "t-undated-b"):
        _insert_raw_task_result(task_id=task_id, start_at=same)
    _insert_raw_task_result(task_id="t-new", start_at=same + timedelta(milliseconds=1))
    _insert_raw_task_result(task_id="t-old", start_at=same - timedelta(milliseconds=1))
    TaskResultHistoryDocument.get_collection().update_many(
        {"task_id": {"$in": ["t-undated-a", "t-undated-b"]}}, {"$set": {"start_at": None}}
    )
    service = _service(_TaskResultRepo([]))

    listed: list[str] = []
    cursor: str | None = None
    while True:
        response = service.list_task_results(
            project_id="proj-1",
            skip=len(listed),
            limit=limit,
            sort_order=sort_order,
            cursor=cursor,
        )
        assert response.total == len(expected)
        assert response.skip == (len(listed) if cursor is None else 0)
        listed += [item.task_id for item in response.items]
        cursor = response.next_cursor
        if len(response.items) < limit:
            assert cursor is None
            break

    assert listed == expected


def test_list_task_results_selects_one_call_by_its_identity(init_db: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    _insert_task_result(
        task_id="coarse-q0",
        start_at=now,
        invocation={"step_id": "ramsey", "call_id": "ramsey_coarse"},
    )
    _insert_task_result(
        task_id="fine-q0",
        start_at=now - timedelta(minutes=1),
        invocation={"step_id": "ramsey", "call_id": "ramsey_fine"},
    )

    response = _service(_TaskResultRepo([])).list_task_results(
        project_id="proj-1", step_id="ramsey", call_id="ramsey_fine"
    )

    assert [item.task_id for item in response.items] == ["fine-q0"]
    assert response.total == 1
    assert response.items[0].invocation is not None
    assert response.items[0].invocation.call_id == "ramsey_fine"


def test_list_task_results_selects_exactly_what_a_graph_node_counts(init_db: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    invocations: dict[str, dict[str, Any] | None] = {
        "legacy": None,
        "no-step": {"step_id": None, "call_id": "Rabi"},
        "coarse": {"step_id": "coarse", "call_id": "Rabi"},
    }
    for task_id, invocation in invocations.items():
        _insert_task_result(
            task_id=task_id, name="Rabi", start_at=now, execution_id="e1", invocation=invocation
        )
    rows = MongoTaskResultHistoryRepository().list_graph_rows_by_execution(
        project_id="proj-1", execution_id="e1"
    )
    graph = build_execution_graph("e1", rows)

    def listed(**filters: Any) -> list[str]:
        response = _service(_TaskResultRepo([])).list_task_results(
            project_id="proj-1", execution_id="e1", **filters
        )
        assert response.total == len(response.items)
        return sorted(item.task_id for item in response.items)

    assert {node.node_id: listed(graph_node_id=node.node_id) for node in graph.nodes} == {
        '["task",null,"Rabi"]': ["legacy"],
        '["call",null,"Rabi"]': ["no-step"],
        '["call","coarse","Rabi"]': ["coarse"],
    }
    # It narrows the older filters, which cannot tell the three apart, instead of replacing them.
    assert listed(task_name="Rabi") == ["coarse", "legacy", "no-step"]
    assert listed(graph_node_id='["call",null,"Rabi"]', step_id="coarse") == []


@pytest.mark.parametrize("path", ["/app/calib_data/proj-1/figure.json", "proj-1/figure.json"])
def test_create_figures_zip_takes_stored_paths(tmp_path, monkeypatch, path) -> None:
    local_base = tmp_path / "calib_data"
    figure = local_base / "proj-1" / "figure.json"
    figure.parent.mkdir(parents=True)
    figure.write_text('{"data":[]}', encoding="utf-8")
    monkeypatch.setenv("CALIB_DATA_PATH", str(local_base))

    archive_path, filename = TaskResultService.create_figures_zip(
        [path],
        "artifacts.zip",
    )

    assert filename == "artifacts.zip"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            assert archive.namelist() == ["figure.json"]
            assert archive.read("figure.json").decode() == '{"data":[]}'
    finally:
        archive_path.unlink(missing_ok=True)


def test_get_timeseries_filters_by_tag() -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    repo = _TaskResultRepo([])

    _service(repo).get_timeseries(
        chip_id="chip-1",
        tag="t1",
        parameter="t1",
        project_id="proj-1",
        start_at=(now - timedelta(days=1)).isoformat(),
        end_at=now.isoformat(),
    )

    assert repo.last_query is not None
    assert repo.last_query["tags"] == "t1"
    assert repo.last_query["project_id"] == "proj-1"
    assert repo.last_query["chip_id"] == "chip-1"
    assert repo.last_query["output_parameter_names"] == "t1"


def test_get_timeseries_filters_by_qid_in_the_query() -> None:
    repo = _TaskResultRepo([])

    _service(repo).get_timeseries(
        chip_id="chip-1", tag=None, parameter="t1", project_id="proj-1", target_qid="3"
    )

    assert repo.last_query is not None
    assert repo.last_query["qid"] == "3"


def test_get_timeseries_reads_every_qid_without_a_target() -> None:
    repo = _TaskResultRepo([])

    _service(repo).get_timeseries(chip_id="chip-1", tag=None, parameter="t1", project_id="proj-1")

    assert repo.last_query is not None
    assert "qid" not in repo.last_query


def _timeseries_row(qid: str, parameter: str, data: dict[str, Any]) -> _TaskResultDoc:
    return _TaskResultDoc(
        qid=qid,
        output_parameters={parameter: data},
        start_at=datetime(2026, 5, 5, tzinfo=UTC),
    )


def test_get_timeseries_normalizes_metric_records_to_the_raw_unit() -> None:
    stored = {"value": -0.23, "error": 0.002, "unit": "GHz"}
    repo = _TaskResultRepo(
        [
            _timeseries_row("0", "qubit_anharmonicity", {"value": -0.21, "unit": "GHz"}),
            _timeseries_row("0", "qubit_anharmonicity", stored),
            _timeseries_row("1", "qubit_anharmonicity", {"value": -200.0, "unit": ""}),
            _timeseries_row("1", "qubit_anharmonicity", {"value": 3.0, "unit": "ns"}),
        ]
    )

    data = (
        _service(repo)
        .get_timeseries(
            chip_id="chip-1", tag=None, parameter="qubit_anharmonicity", project_id="proj-1"
        )
        .data
    )

    assert [(p.value, p.unit) for p in data["0"]] == [
        (pytest.approx(-210.0), "MHz"),
        (pytest.approx(-230.0), "MHz"),
    ]
    assert data["0"][1].error == pytest.approx(2.0)
    # Unlabeled and incompatible records are returned as stored.
    assert [(p.value, p.unit) for p in data["1"]] == [(-200.0, ""), (3.0, "ns")]
    assert stored == {"value": -0.23, "error": 0.002, "unit": "GHz"}


def test_get_timeseries_normalizes_coupling_metrics() -> None:
    repo = _TaskResultRepo(
        [_timeseries_row("0-1", "static_zz_interaction", {"value": -0.00002, "unit": "GHz"})]
    )

    data = (
        _service(repo)
        .get_timeseries(
            chip_id="chip-1", tag=None, parameter="static_zz_interaction", project_id="proj-1"
        )
        .data
    )

    point = data["0-1"][0]
    assert (point.value, point.unit) == (pytest.approx(-20.0), "kHz")


def test_get_timeseries_keeps_non_metric_parameters_as_stored() -> None:
    repo = _TaskResultRepo(
        [_timeseries_row("0", "control_amplitude", {"value": 250.0, "unit": "MHz"})]
    )

    data = (
        _service(repo)
        .get_timeseries(
            chip_id="chip-1", tag=None, parameter="control_amplitude", project_id="proj-1"
        )
        .data
    )

    assert (data["0"][0].value, data["0"][0].unit) == (250.0, "MHz")


@pytest.mark.parametrize(
    ("parameter", "qid", "legacy", "new", "expected"),
    [
        ("qubit_anharmonicity", "0", -0.33, -310.0, (-330.0, -310.0, "MHz")),
        ("qubit_qubit_coupling_strength", "0-1", 0.005, 4.0, (5.0, 4.0, "MHz")),
        ("static_zz_interaction", "0-1", 0.0001, 80.0, (100.0, 80.0, "kHz")),
    ],
)
def test_get_timeseries_reads_legacy_ghz_records_in_the_new_storage_unit(
    parameter: str, qid: str, legacy: float, new: float, expected: tuple[float, float, str]
) -> None:
    legacy_value, new_value, unit = expected
    repo = _TaskResultRepo(
        [
            _timeseries_row(qid, parameter, {"value": legacy, "unit": "GHz"}),
            _timeseries_row(qid, parameter, {"value": new, "unit": unit}),
        ]
    )

    data = (
        _service(repo)
        .get_timeseries(chip_id="chip-1", tag=None, parameter=parameter, project_id="proj-1")
        .data
    )

    assert [(p.value, p.unit) for p in data[qid]] == [
        (pytest.approx(legacy_value), unit),
        (pytest.approx(new_value), unit),
    ]


def _stored_task_result(**fields: Any) -> Any:
    """A task result document parsed from a raw Mongo row, as the ODM loads it."""
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    row: dict[str, Any] = {
        "project_id": "proj-1",
        "username": "alice",
        "task_id": "task-1",
        "name": "CheckRabi",
        "upstream_id": "",
        "status": "completed",
        "message": "",
        "input_parameters": {},
        "output_parameters": {},
        "output_parameter_names": [],
        "note": {},
        "figure_path": [],
        "start_at": None,
        "end_at": None,
        "elapsed_time": None,
        "task_type": "qubit",
        "system_info": {},
        "qid": "0",
        "execution_id": "exec-1",
        "tags": [],
        "chip_id": "chip-1",
        **fields,
    }
    return TaskResultHistoryDocument.model_validate(row)


def _list_row(doc: Any) -> Any:
    from qdash.repository.task_result_history import TaskResultListRow

    return TaskResultListRow.model_validate(doc.to_bson(include_id=False))


def test_list_row_of_a_full_document_counts_what_it_holds(init_db: Any) -> None:
    doc = _stored_task_result(stack_trace="Traceback", figure_path=["a.png", " ", "b.png"])

    item = TaskResultService._row_to_list_item(_list_row(doc))

    assert (item.has_stack_trace, item.figure_count) == (True, 2)


def test_task_result_schemas_expose_warnings(init_db: Any) -> None:
    from qdash.api.services.task_result_service import _document_to_task_result

    doc = _stored_task_result(
        warnings=[
            {"code": "frequency_near_window_edge", "message": "Fit sits at the scan edge"},
            {"code": "amplitude_saturated", "message": "Amplitude hit the upper bound"},
        ]
    )

    result = _document_to_task_result(doc, ReanalyzabilityLookup()).model_dump(mode="json")
    item = TaskResultService._row_to_list_item(_list_row(doc)).model_dump(mode="json")

    expected = [
        {"code": "frequency_near_window_edge", "message": "Fit sits at the scan edge"},
        {"code": "amplitude_saturated", "message": "Amplitude hit the upper bound"},
    ]
    assert result["warnings"] == expected
    assert item["warnings"] == expected


def test_task_result_schemas_read_legacy_rows_without_warnings_as_empty(init_db: Any) -> None:
    from qdash.api.services.task_result_service import _document_to_task_result

    doc = _stored_task_result()

    assert _document_to_task_result(doc, ReanalyzabilityLookup()).warnings == []
    assert TaskResultService._row_to_list_item(_list_row(doc)).warnings == []


def _insert_raw_task_result(**fields: Any) -> None:
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    start_at = fields.pop("start_at", datetime(2026, 5, 5, 9, tzinfo=UTC))
    row: dict[str, Any] = {
        "project_id": "proj-1",
        "username": "alice",
        "task_id": "task-1",
        "name": "CheckRabi",
        "upstream_id": "",
        "status": "completed",
        "message": "",
        "stack_trace": "",
        "input_parameters": {},
        "output_parameters": {},
        "output_parameter_names": [],
        "note": {},
        "figure_path": [],
        "start_at": start_at,
        "end_at": start_at + timedelta(minutes=1),
        "elapsed_time": 60.0,
        "task_type": "qubit",
        "system_info": {},
        "qid": "0",
        "execution_id": "exec-1",
        "tags": [],
        "chip_id": "chip-1",
        **fields,
    }
    TaskResultHistoryDocument.get_collection().insert_one(row)


def test_get_historical_results_keeps_the_latest_result_per_qid_in_the_window(
    init_db: Any,
) -> None:
    day = datetime(2026, 5, 5, tzinfo=UTC)
    _insert_raw_task_result(task_id="q0-early", qid="0", start_at=day.replace(hour=1))
    _insert_raw_task_result(task_id="q0-late", qid="0", start_at=day.replace(hour=5))
    _insert_raw_task_result(task_id="q1", qid="1", start_at=day.replace(hour=3))
    # Outside the window, or another task: never chosen even when newer.
    _insert_raw_task_result(task_id="q1-next-day", qid="1", start_at=day + timedelta(days=1))
    _insert_raw_task_result(
        task_id="q0-other-task", qid="0", name="CheckT1", start_at=day.replace(hour=9)
    )

    resp = _service(_TaskResultRepo([])).get_historical_results(
        "proj-1",
        "chip-1",
        "CheckRabi",
        "qubit",
        "20260505",
        start_at=day,
        end_at=day + timedelta(days=1),
    )

    assert resp.result["0"].task_id == "q0-late"
    assert resp.result["1"].task_id == "q1"
    # qid "2" exists on the chip but ran nothing in the window.
    assert resp.result["2"].task_id is None


def test_get_historical_results_breaks_end_at_ties_by_task_id(init_db: Any) -> None:
    day = datetime(2026, 5, 5, tzinfo=UTC)
    for task_id in ("tie-b", "tie-a", "tie-c"):
        _insert_raw_task_result(task_id=task_id, qid="0", start_at=day.replace(hour=4))

    resp = _service(_TaskResultRepo([])).get_historical_results(
        "proj-1",
        "chip-1",
        "CheckRabi",
        "qubit",
        "20260505",
        start_at=day,
        end_at=day + timedelta(days=1),
    )

    assert resp.result["0"].task_id == "tie-a"


def test_find_task_result_is_scoped_to_the_project(init_db: Any) -> None:
    _insert_task_result(task_id="task-1")

    assert TaskResultService.find_task_result("proj-1", "task-1") is not None
    assert TaskResultService.find_task_result("proj-other", "task-1") is None


def test_set_excluded_records_who_excluded_it_and_clears_the_reason_on_restore(
    init_db: Any,
) -> None:
    _insert_task_result(task_id="task-1")
    service = _service(_TaskResultRepo([]))

    excluded = service.set_excluded(
        "proj-1", "task-1", excluded=True, reason="drifted", user_id="u-1", username="alice"
    )
    assert excluded is not None
    stored = TaskResultService.find_task_result("proj-1", "task-1")
    assert stored is not None
    assert (stored.excluded, stored.excluded_reason) == (True, "drifted")
    assert (stored.excluded_by_user_id, stored.excluded_by) == ("u-1", "alice")
    assert stored.excluded_at is not None

    restored = service.set_excluded(
        "proj-1", "task-1", excluded=False, reason="ignored", user_id="u-2", username="bob"
    )
    assert restored is not None
    assert (restored.excluded, restored.excluded_reason, restored.excluded_by) == (
        False,
        "",
        "bob",
    )


def test_set_excluded_returns_none_for_a_missing_task_result(init_db: Any) -> None:
    service = _service(_TaskResultRepo([]))

    assert (
        service.set_excluded(
            "proj-1", "missing", excluded=True, reason="", user_id="u-1", username="alice"
        )
        is None
    )


def test_task_history_reports_reanalyzability_from_each_results_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.api.lib.backend_manifest import (
        BackendManifest,
        clear_backend_manifest_cache,
        register_backend_manifest,
    )

    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    clear_backend_manifest_cache()
    register_backend_manifest(BackendManifest(name="tergite_emulator"))
    now = datetime(2026, 5, 5, tzinfo=UTC)
    docs = []
    for task_id, backend in [("qubex", "qubex"), ("tergite", "tergite_emulator"), ("old", None)]:
        doc = _doc(task_id, "0", now)
        doc.name = "CheckResonatorSpectroscopy"
        doc.backend = backend
        docs.append(doc)
    service = _service(_TaskResultRepo(docs))
    monkeypatch.setattr(
        service._chip_repo, "find_by_id", lambda *_: SimpleNamespace(), raising=False
    )

    try:
        history = service.get_history("proj-1", "chip-1", "CheckResonatorSpectroscopy", "0")
    finally:
        clear_backend_manifest_cache()

    assert {task_id: result.reanalyzable for task_id, result in history.data.items()} == {
        "qubex": True,
        "tergite": False,
        "old": True,
    }
