from __future__ import annotations

import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel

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
        user_note=NoteModel(),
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


def test_list_task_results_filters_failed_rows_and_paginates(monkeypatch: Any) -> None:
    now = datetime(2026, 5, 5, tzinfo=UTC)
    docs = [
        _doc("failed-q0", "0", now),
        _doc("failed-q1", "1", now - timedelta(minutes=5)),
        _doc("completed-q2", "2", now - timedelta(minutes=10)),
    ]
    docs[0].status = "failed"
    docs[0].message = "RuntimeError: bad calibration"
    docs[0].stack_trace = "Traceback..."
    docs[1].status = "failed"
    docs[1].message = "Timeout waiting for backend"

    class _Finder:
        def __init__(self, rows: list[_TaskResultDoc]) -> None:
            self.rows: list[_TaskResultDoc] = rows
            self.offset = 0
            self.page_limit: int | None = None

        def count(self) -> int:
            return len(self.rows)

        def sort(self, sort: list[tuple[str, Any]]) -> _Finder:
            self.rows = sorted(
                self.rows,
                key=lambda doc: (doc.start_at or datetime.min.replace(tzinfo=UTC), doc.task_id),
                reverse=True,
            )
            return self

        def skip(self, skip: int) -> _Finder:
            self.offset = skip
            return self

        def limit(self, limit: int) -> _Finder:
            self.page_limit = limit
            return self

        def run(self) -> list[_TaskResultDoc]:
            end = None if self.page_limit is None else self.offset + self.page_limit
            return self.rows[self.offset : end]

    class _Aggregate:
        def run(self) -> list[dict[str, Any]]:
            return [{"_id": "completed", "count": 1}, {"_id": "failed", "count": 2}]

    class _Document:
        @staticmethod
        def find(query: dict[str, Any]) -> _Finder:
            filtered = [
                doc
                for doc in docs
                if doc.project_id == query["project_id"]
                and (not query.get("status") or doc.status == query["status"])
                and (not query.get("chip_id") or doc.chip_id == query["chip_id"])
                and (not query.get("message") or "calibration" in doc.message)
                and all(
                    getattr(doc.invocation, field, None) == query[f"invocation.{field}"]
                    for field in ("step_id", "call_id")
                    if f"invocation.{field}" in query
                )
            ]
            return _Finder(filtered)

        @staticmethod
        def aggregate(pipeline: list[dict[str, Any]]) -> _Aggregate:
            return _Aggregate()

    import qdash.dbmodel.task_result_history as task_result_history

    monkeypatch.setattr(task_result_history, "TaskResultHistoryDocument", _Document)

    response = _service(_TaskResultRepo([])).list_task_results(
        project_id="proj-1",
        status="failed",
        chip_id="chip-1",
        message_contains="calibration",
        skip=0,
        limit=10,
    )

    assert response.total == 1
    assert response.status_counts == {"completed": 1, "failed": 2}
    assert response.items[0].task_id == "failed-q0"
    assert response.items[0].status == "failed"
    assert response.items[0].message == "RuntimeError: bad calibration"
    assert response.items[0].has_stack_trace is True
    assert response.items[0].invocation is None


def test_list_task_results_selects_one_call_by_its_identity(monkeypatch: Any) -> None:
    from qdash.datamodel.task_invocation import TaskInvocation

    now = datetime(2026, 5, 5, tzinfo=UTC)
    coarse = _doc("coarse-q0", "0", now)
    fine = _doc("fine-q0", "0", now - timedelta(minutes=1))
    coarse.invocation = TaskInvocation(step_id="ramsey", call_id="ramsey_coarse")
    fine.invocation = TaskInvocation(step_id="ramsey", call_id="ramsey_fine")
    queries: list[dict[str, Any]] = []

    class _Finder:
        def __init__(self, rows: list[_TaskResultDoc]) -> None:
            self.rows = rows

        def count(self) -> int:
            return len(self.rows)

        def sort(self, sort: list[tuple[str, Any]]) -> _Finder:
            return self

        def skip(self, skip: int) -> _Finder:
            return self

        def limit(self, limit: int) -> _Finder:
            return self

        def run(self) -> list[_TaskResultDoc]:
            return self.rows

    class _Aggregate:
        def run(self) -> list[dict[str, Any]]:
            return []

    class _Document:
        @staticmethod
        def find(query: dict[str, Any]) -> _Finder:
            queries.append(query)
            return _Finder(
                [
                    doc
                    for doc in (coarse, fine)
                    if doc.invocation.call_id == query.get("invocation.call_id")
                ]
            )

        @staticmethod
        def aggregate(pipeline: list[dict[str, Any]]) -> _Aggregate:
            return _Aggregate()

    import qdash.dbmodel.task_result_history as task_result_history

    monkeypatch.setattr(task_result_history, "TaskResultHistoryDocument", _Document)

    response = _service(_TaskResultRepo([])).list_task_results(
        project_id="proj-1", step_id="ramsey", call_id="ramsey_fine"
    )

    assert queries[0]["invocation.step_id"] == "ramsey"
    assert queries[0]["invocation.call_id"] == "ramsey_fine"
    assert [item.task_id for item in response.items] == ["fine-q0"]
    assert response.items[0].invocation is not None
    assert response.items[0].invocation.call_id == "ramsey_fine"


def test_create_figures_zip_maps_container_calib_data_path(tmp_path, monkeypatch) -> None:
    local_base = tmp_path / "calib_data"
    figure = local_base / "proj-1" / "figure.json"
    figure.parent.mkdir(parents=True)
    figure.write_text('{"data":[]}', encoding="utf-8")
    monkeypatch.setenv("CALIB_DATA_PATH", str(local_base))

    archive_path, filename = TaskResultService.create_figures_zip(
        ["/app/calib_data/proj-1/figure.json"],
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
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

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


def test_task_result_schemas_expose_warnings(init_db: Any) -> None:
    from qdash.api.services.task_result_service import _document_to_task_result

    doc = _stored_task_result(
        warnings=[
            {"code": "frequency_near_window_edge", "message": "Fit sits at the scan edge"},
            {"code": "amplitude_saturated", "message": "Amplitude hit the upper bound"},
        ]
    )

    result = _document_to_task_result(doc).model_dump(mode="json")
    item = TaskResultService._document_to_list_item(doc).model_dump(mode="json")

    expected = [
        {"code": "frequency_near_window_edge", "message": "Fit sits at the scan edge"},
        {"code": "amplitude_saturated", "message": "Amplitude hit the upper bound"},
    ]
    assert result["warnings"] == expected
    assert item["warnings"] == expected


def test_task_result_schemas_read_legacy_rows_without_warnings_as_empty(init_db: Any) -> None:
    from qdash.api.services.task_result_service import _document_to_task_result

    doc = _stored_task_result()

    assert _document_to_task_result(doc).warnings == []
    assert TaskResultService._document_to_list_item(doc).warnings == []
