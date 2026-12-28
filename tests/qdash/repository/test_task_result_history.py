"""Tests for task result history repository persistence side effects."""

import statistics
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict
from unittest.mock import MagicMock, patch

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import TaskWarning, Unit
from qdash.repository.metric_pipeline import FINITE_METRIC_VALUE_STAGE
from qdash.repository.task_result_history import (
    MetricAggregateResult,
    MongoTaskResultHistoryRepository,
    MuxTaskRow,
)


class _AggregationScope(TypedDict, total=False):
    """Keyword arguments shared by the metric aggregation methods."""

    chip_id: str
    project_id: str
    entity_type: Literal["qubit", "coupling"]
    cutoff_time: datetime | None
    end_time: datetime | None


def _sample_task() -> QubitTaskModel:
    return QubitTaskModel(
        name="CheckQubitSpectroscopy",
        qid="0",
        status=TaskStatusModel.COMPLETED,
    )


def _sample_execution_model() -> ExecutionModel:
    return ExecutionModel(
        username="test",
        name="test-execution",
        execution_id="test-exec-001",
        chip_id="test-chip",
        calib_data_path="/tmp/calib",
        tags=[],
        note={},
        status=ExecutionStatusModel.RUNNING,
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info=SystemInfoModel(),
    )


def test_task_result_document_preserves_quality_metrics(init_db) -> None:
    """Normalized quality metrics remain attached to authoritative task provenance."""
    task = _sample_task()
    task.quality_metrics = {"r2": 0.95}

    document = TaskResultHistoryDocument.from_datamodel(task, _sample_execution_model())

    assert document.quality_metrics == {"r2": 0.95}


def test_task_result_document_records_the_execution_backend(init_db) -> None:
    """A task result stores the backend its execution ran on; an unknown one never erases it."""
    task = _sample_task()
    execution = _sample_execution_model().model_copy(update={"backend": "qubex_emulator"})

    inserted = TaskResultHistoryDocument.upsert_document(task, execution)
    assert inserted.backend == "qubex_emulator"

    TaskResultHistoryDocument.upsert_document(task, _sample_execution_model())
    stored = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert stored is not None
    assert stored.backend == "qubex_emulator"


def test_task_result_document_without_a_backend_reads_as_none(init_db) -> None:
    """A result recorded before backends were stored names none."""
    document = TaskResultHistoryDocument.from_datamodel(_sample_task(), _sample_execution_model())

    assert document.backend is None


def test_task_result_document_keeps_quality_warnings_on_insert_and_update(init_db) -> None:
    """Task warnings are stored with the result, and an update replaces them."""
    task = _sample_task()
    first = TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")
    task.warnings = [first]

    inserted = TaskResultHistoryDocument.upsert_document(task, _sample_execution_model())
    assert inserted.warnings == [first]
    stored = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert stored is not None
    assert stored.warnings == [first]

    task.warnings = []
    TaskResultHistoryDocument.upsert_document(task, _sample_execution_model())
    updated = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert updated is not None
    assert updated.warnings == []


def test_task_result_document_warnings_default_to_an_empty_list() -> None:
    """A result recorded before warnings existed reads back with no warnings."""
    assert TaskResultHistoryDocument.model_fields["warnings"].default_factory is list


@patch("qdash.repository.task_result_history.TaskResultHistoryDocument")
def test_save_upserts_document(mock_document: MagicMock) -> None:
    """Repository save persists the task result through the document upsert."""
    task = _sample_task()
    execution_model = _sample_execution_model()

    MongoTaskResultHistoryRepository().save(task, execution_model)

    mock_document.upsert_document.assert_called_once_with(
        task=task,
        execution_model=execution_model,
    )


def _insert_task_result_row(**overrides: Any) -> None:
    """Insert a raw task_result_history row (bypassing validation).

    Uses the raw collection so we can seed dirty/legacy values (e.g. a null
    ``upstream_id``) that would fail model validation on insert but exist in
    real historical data.
    """
    row: dict[str, Any] = {
        "project_id": "proj-1",
        "username": "test",
        "task_id": "task-" + str(overrides.get("_seq", 0)),
        "name": "CheckRabi",
        "upstream_id": "up-1",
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
        "system_info": SystemInfoModel().model_dump(),
        "qid": "0",
        "execution_id": "exec-1",
        "tags": [],
        "chip_id": "chip-1",
    }
    row.update({k: v for k, v in overrides.items() if k != "_seq"})
    TaskResultHistoryDocument.get_collection().insert_one(row)


def test_find_latest_by_chip_and_qids_returns_one_latest_per_group(init_db) -> None:
    """Only the most recent task result per (qid, name) is returned."""
    dt = lambda d: datetime(2026, 1, d, tzinfo=UTC)  # noqa: E731

    # Same (qid=0, name=CheckRabi): three runs -> only the latest (day 3) wins.
    _insert_task_result_row(_seq=1, qid="0", name="CheckRabi", end_at=dt(1))
    _insert_task_result_row(_seq=2, qid="0", name="CheckRabi", end_at=dt(3))  # latest
    _insert_task_result_row(_seq=3, qid="0", name="CheckRabi", end_at=dt(2))
    # A different (qid, name) group is kept independently.
    _insert_task_result_row(_seq=4, qid="1", name="CheckT1", end_at=dt(1))

    repo = MongoTaskResultHistoryRepository()
    results = repo.find_latest_by_chip_and_qids(
        project_id="proj-1",
        chip_id="chip-1",
        qids=["0", "1"],
        task_names=["CheckRabi", "CheckT1"],
    )

    by_group = {(r.qid, r.name): r for r in results}
    assert set(by_group) == {("0", "CheckRabi"), ("1", "CheckT1")}
    assert by_group[("0", "CheckRabi")].task_id == "task-2"  # the day-3 run


def test_find_latest_by_chip_and_qids_coerces_null_upstream_id(init_db) -> None:
    """Legacy rows with a null upstream_id parse instead of raising."""
    _insert_task_result_row(_seq=1, upstream_id=None, end_at=None)

    repo = MongoTaskResultHistoryRepository()
    results = repo.find_latest_by_chip_and_qids(
        project_id="proj-1",
        chip_id="chip-1",
        qids=["0"],
        task_names=["CheckRabi"],
    )

    assert len(results) == 1
    assert results[0].upstream_id == ""


def test_find_latest_mux_tasks_selects_like_the_full_read(init_db) -> None:
    """The MUX read keeps the latest result per (qid, name), as the full read does."""
    dt = lambda d: datetime(2026, 1, d, tzinfo=UTC)  # noqa: E731
    _insert_task_result_row(_seq=1, qid="0", name="CheckRabi", end_at=dt(1))
    _insert_task_result_row(_seq=2, qid="0", name="CheckRabi", end_at=dt(3))
    _insert_task_result_row(_seq=3, qid="1", name="CheckT1", end_at=dt(1), message=None)

    repo = MongoTaskResultHistoryRepository()
    scope: dict[str, Any] = {
        "project_id": "proj-1",
        "chip_id": "chip-1",
        "qids": ["0", "1"],
        "task_names": ["CheckRabi", "CheckT1"],
    }
    rows = repo.find_latest_mux_tasks(**scope)
    full = repo.find_latest_by_chip_and_qids(**scope)

    assert all(isinstance(row, MuxTaskRow) for row in rows)
    assert {(r.qid, r.name, r.task_id) for r in rows} == {(r.qid, r.name, r.task_id) for r in full}
    assert {r.task_id: r.message for r in rows}["task-3"] == ""


def test_find_latest_mux_tasks_leaves_unshown_fields_in_mongo(init_db) -> None:
    """Fields a MUX cell does not return are not read, so malformed ones do not matter."""
    _insert_task_result_row(
        _seq=1,
        run_parameters={"blob": "x" * 1000},
        stack_trace="Traceback...",
        system_info="not a system info",
        output_parameters={"qubit_frequency": {"value": 5.0, "unit": "GHz"}},
        note={"progress": {"done": 1}},
    )

    rows = MongoTaskResultHistoryRepository().find_latest_mux_tasks(
        project_id="proj-1", chip_id="chip-1", qids=["0"], task_names=["CheckRabi"]
    )

    assert len(rows) == 1
    assert rows[0].output_parameters["qubit_frequency"]["value"] == 5.0
    assert rows[0].note == {"progress": {"done": 1}}
    assert "run_parameters" not in MuxTaskRow.Settings.projection
    assert "system_info" not in MuxTaskRow.Settings.projection


def test_find_accepts_a_query_time_limit_inside_a_pymongo_timeout(init_db) -> None:
    """``max_time_ms`` and a ``pymongo.timeout`` block leave the results unchanged.

    mongomock ignores both; this only checks that the metric broker's bounded query runs.
    """
    import pymongo

    from qdash.dbmodel.odm import SortDirection

    _insert_task_result_row(_seq=1, start_at=datetime(2026, 1, 2, tzinfo=UTC))
    _insert_task_result_row(_seq=2, start_at=datetime(2026, 1, 1, tzinfo=UTC))

    repo = MongoTaskResultHistoryRepository()
    with pymongo.timeout(1.0):
        results = repo.find(
            {"project_id": "proj-1", "chip_id": "chip-1"},
            sort=[("start_at", SortDirection.ASCENDING)],
            limit=10,
            max_time_ms=1000,
        )

    assert [r.task_id for r in results] == ["task-2", "task-1"]


def test_metric_aggregations_share_the_completed_result_match_stage() -> None:
    cutoff = datetime(2026, 1, 1, tzinfo=UTC)
    end = datetime(2026, 1, 2, tzinfo=UTC)
    pipelines: list[list[dict[str, Any]]] = []

    def record(pipeline: list[dict[str, Any]]) -> MagicMock:
        pipelines.append(pipeline)
        query = MagicMock()
        query.run.return_value = []
        return query

    repo = MongoTaskResultHistoryRepository()
    common: _AggregationScope = {
        "chip_id": "chip-1",
        "project_id": "project-1",
        "entity_type": "qubit",
        "cutoff_time": cutoff,
        "end_time": end,
    }
    with patch.object(TaskResultHistoryDocument, "aggregate", side_effect=record):
        repo.aggregate_latest_metrics(metric_keys={"t1"}, **common)
        repo.aggregate_average_metrics(metric_keys={"t1"}, **common)
        repo.aggregate_best_metrics(metric_modes={"t1": "maximize"}, **common)

    expected = {
        "chip_id": "chip-1",
        "project_id": "project-1",
        "task_type": "qubit",
        "status": "completed",
        "excluded": {"$ne": True},
        "$or": [{"output_parameters.t1": {"$exists": True}}],
        "start_at": {"$gte": cutoff, "$lte": end},
    }
    assert [pipeline[0] for pipeline in pipelines] == [{"$match": expected}] * 3


def test_latest_fh_and_harmonic_metrics_keep_their_own_measurement_and_uncertainty(init_db) -> None:
    _insert_task_result_row(
        _seq=1,
        start_at=datetime(2026, 1, 1, tzinfo=UTC),
        output_parameters={
            "fh_frequency": {"value": 4.5},
            "josephson_energy_second_harmonic": {"value": -0.15, "error": 0},
        },
    )
    _insert_task_result_row(
        _seq=2,
        start_at=datetime(2026, 1, 2, tzinfo=UTC),
        output_parameters={"fh_frequency": {"value": 4.51, "error": 0.001}},
    )

    metrics = MongoTaskResultHistoryRepository().aggregate_latest_metrics(
        chip_id="chip-1",
        project_id="proj-1",
        entity_type="qubit",
        metric_keys={"fh_frequency", "josephson_energy_second_harmonic"},
    )

    fh = metrics["fh_frequency"]["0"]
    assert (fh["value"], fh["task_id"], fh["stddev"]) == (4.51, "task-2", 0.001)
    ej2 = metrics["josephson_energy_second_harmonic"]["0"]
    assert (ej2["value"], ej2["task_id"], ej2["stddev"]) == (-0.15, "task-1", 0.0)


@pytest.mark.parametrize("names", [[], None])
def test_metric_aggregations_match_legacy_rows_without_output_parameter_names(
    init_db, names: list[str] | None
) -> None:
    """Rows whose name list is empty or missing still report the outputs they store."""
    overrides: dict[str, Any] = {
        "_seq": 1,
        "start_at": datetime(2026, 1, 1, tzinfo=UTC),
        "output_parameters": {"t1": {"value": 42.0, "error": 0.5}},
        "output_parameter_names": names,
    }
    _insert_task_result_row(**overrides)
    if names is None:
        TaskResultHistoryDocument.get_collection().update_many(
            {}, {"$unset": {"output_parameter_names": ""}}
        )
    repo = MongoTaskResultHistoryRepository()
    scope: dict[str, Any] = {"chip_id": "chip-1", "project_id": "proj-1", "entity_type": "qubit"}

    latest = repo.aggregate_latest_metrics(metric_keys={"t1"}, **scope)
    best = repo.aggregate_best_metrics(metric_modes={"t1": "maximize"}, **scope)

    assert latest["t1"]["0"]["value"] == 42.0
    assert best["t1"]["0"]["value"] == 42.0


def _seed_mixed_unit_anharmonicity() -> None:
    """Seed qid 0 with anharmonicity stored in GHz, MHz, and kHz across three runs."""
    for seq, (value, error, unit) in enumerate(
        [(-0.21, 0.001, "GHz"), (-230.0, 2.0, "MHz"), (-205_000.0, 1_000.0, "kHz")], start=1
    ):
        _insert_task_result_row(
            _seq=seq,
            execution_id=f"exec-{seq}",
            start_at=datetime(2026, 1, seq, tzinfo=UTC),
            output_parameters={
                "qubit_anharmonicity": {"value": value, "error": error, "unit": unit}
            },
        )


_TARGET_GHZ: dict[str, Unit | None] = {"qubit_anharmonicity": Unit.GHz}
_COMMON: _AggregationScope = {"chip_id": "chip-1", "project_id": "proj-1", "entity_type": "qubit"}


def test_latest_metric_is_converted_to_the_target_unit(init_db) -> None:
    _seed_mixed_unit_anharmonicity()
    repo = MongoTaskResultHistoryRepository()

    converted = repo.aggregate_latest_metrics(
        metric_keys={"qubit_anharmonicity"}, target_units=_TARGET_GHZ, **_COMMON
    )["qubit_anharmonicity"]["0"]
    raw = repo.aggregate_latest_metrics(metric_keys={"qubit_anharmonicity"}, **_COMMON)[
        "qubit_anharmonicity"
    ]["0"]

    assert converted["task_id"] == "task-3"
    assert converted["value"] == pytest.approx(-0.205)
    assert converted["stddev"] == pytest.approx(0.001)
    assert raw["value"] == -205_000.0


@pytest.mark.parametrize(
    ("mode", "expected_value", "expected_task"),
    [("maximize", -0.205, "task-3"), ("minimize", -0.23, "task-2")],
)
def test_best_metric_compares_values_across_stored_units(
    init_db, mode: Literal["maximize", "minimize"], expected_value: float, expected_task: str
) -> None:
    _seed_mixed_unit_anharmonicity()

    best = MongoTaskResultHistoryRepository().aggregate_best_metrics(
        metric_modes={"qubit_anharmonicity": mode},
        target_units=_TARGET_GHZ,
        **_COMMON,
    )["qubit_anharmonicity"]["0"]

    assert best["value"] == pytest.approx(expected_value)
    assert best["task_id"] == expected_task
    assert best["execution_id"] == f"exec-{expected_task[-1]}"


def _bucket_doc(values: list[float], unit: str | None) -> dict[str, Any]:
    """Mimic one MongoDB ``$group`` output row of the average pipeline."""
    return {
        "_id": {"qid": "0", "metric": "qubit_anharmonicity", "unit": unit},
        "count": len(values),
        "value": statistics.mean(values),
        "stddev": statistics.stdev(values) if len(values) > 1 else None,
    }


def _average_with_buckets(
    buckets: list[dict[str, Any]], target_units: dict[str, Unit | None] | None
) -> tuple[MetricAggregateResult, list[dict[str, Any]]]:
    pipelines: list[list[dict[str, Any]]] = []

    def aggregate(pipeline: list[dict[str, Any]]) -> MagicMock:
        pipelines.append(pipeline)
        query = MagicMock()
        query.run.return_value = buckets
        return query

    # mongomock does not implement $stdDevSamp, so stub the per-unit group output.
    with patch.object(TaskResultHistoryDocument, "aggregate", side_effect=aggregate):
        result = MongoTaskResultHistoryRepository().aggregate_average_metrics(
            metric_keys={"qubit_anharmonicity"}, target_units=target_units, **_COMMON
        )
    return result["qubit_anharmonicity"]["0"], pipelines[0]


def test_average_metric_groups_by_stored_unit_and_pools_exactly() -> None:
    ghz, mhz, khz = [-0.21, -0.22], [-230.0, -240.0, -235.0], [-205_000.0]
    pooled = ghz + [v / 1000 for v in mhz] + [v / 1_000_000 for v in khz]

    average, pipeline = _average_with_buckets(
        [_bucket_doc(ghz, "GHz"), _bucket_doc(mhz, "MHz"), _bucket_doc(khz, "kHz")],
        _TARGET_GHZ,
    )

    group = next(stage["$group"] for stage in pipeline if "$group" in stage)
    assert group["_id"] == {"qid": "$qid", "metric": "$metrics.k", "unit": "$metrics.v.unit"}
    assert group["count"] == {"$sum": 1}
    assert average["value"] == pytest.approx(statistics.mean(pooled), rel=1e-12)
    assert average["stddev"] == pytest.approx(statistics.stdev(pooled), rel=1e-9)
    assert average["task_id"] is None


def test_average_metric_of_one_value_has_no_stddev() -> None:
    average, _ = _average_with_buckets([_bucket_doc([-230.0], "MHz")], _TARGET_GHZ)

    assert average["value"] == pytest.approx(-0.23)
    assert average["stddev"] is None


def test_average_metric_without_target_units_keeps_stored_values() -> None:
    average, _ = _average_with_buckets([_bucket_doc([-230.0, -240.0], "MHz")], None)

    assert average["value"] == pytest.approx(-235.0)
    assert average["stddev"] == pytest.approx(statistics.stdev([-230.0, -240.0]))


def test_average_metric_rejects_array_values_before_counting() -> None:
    _, pipeline = _average_with_buckets([_bucket_doc([-0.21], "GHz")], _TARGET_GHZ)

    group_index = next(i for i, stage in enumerate(pipeline) if "$group" in stage)
    numeric_filters = [
        stage["$match"]
        for stage in pipeline[:group_index]
        if "$match" in stage and "$expr" in stage["$match"]
    ]
    # `$type: "number"` would match arrays holding numbers and inflate `$sum: 1`.
    assert numeric_filters == [FINITE_METRIC_VALUE_STAGE["$match"]]
    assert {"$isNumber": "$metrics.v.value"} in numeric_filters[0]["$expr"]["$and"]
    assert not any("metrics.v.value" in stage.get("$match", {}) for stage in pipeline[:group_index])


def _seed_anharmonicity(*samples: tuple[Any, str | None]) -> None:
    """Seed qid 0 with one run per ``(value, unit)`` sample, oldest first."""
    for seq, (value, unit) in enumerate(samples, start=1):
        metric: dict[str, Any] = {"value": value}
        if unit is not None:
            metric["unit"] = unit
        _insert_task_result_row(
            _seq=seq,
            execution_id=f"exec-{seq}",
            start_at=datetime(2026, 1, seq, tzinfo=UTC),
            output_parameters={"qubit_anharmonicity": metric},
        )


def test_latest_metric_in_an_incompatible_unit_is_omitted(init_db) -> None:
    _seed_anharmonicity((-0.21, "GHz"), (-0.1, "s"))
    repo = MongoTaskResultHistoryRepository()

    converted = repo.aggregate_latest_metrics(
        metric_keys={"qubit_anharmonicity"}, target_units=_TARGET_GHZ, **_COMMON
    )
    raw = repo.aggregate_latest_metrics(metric_keys={"qubit_anharmonicity"}, **_COMMON)

    assert converted["qubit_anharmonicity"] == {}
    assert raw["qubit_anharmonicity"]["0"]["value"] == -0.1


@pytest.mark.parametrize("unit", [None, "", "  "])
def test_latest_unlabeled_metric_is_skipped_for_a_target_unit(init_db, unit: str | None) -> None:
    _seed_anharmonicity((-0.22, unit))
    repo = MongoTaskResultHistoryRepository()

    converted = repo.aggregate_latest_metrics(
        metric_keys={"qubit_anharmonicity"}, target_units=_TARGET_GHZ, **_COMMON
    )
    raw = repo.aggregate_latest_metrics(metric_keys={"qubit_anharmonicity"}, **_COMMON)

    # The scale of an unlabeled value is unknown, so it is never read as the target unit.
    assert converted["qubit_anharmonicity"] == {}
    assert raw["qubit_anharmonicity"]["0"]["value"] == pytest.approx(-0.22)


@pytest.mark.parametrize(
    ("mode", "expected_value", "expected_task"),
    [("maximize", -0.21, "task-1"), ("minimize", -0.22, "task-4")],
)
def test_best_metric_skips_incompatible_and_unlabeled_units(
    init_db, mode: Literal["maximize", "minimize"], expected_value: float, expected_task: str
) -> None:
    # 5 s would win "maximize" and the unlabeled -9.0 "minimize" if they were read as GHz.
    _seed_anharmonicity((-0.21, "GHz"), (5.0, "s"), (-9.0, None), (-220.0, "MHz"))

    best = MongoTaskResultHistoryRepository().aggregate_best_metrics(
        metric_modes={"qubit_anharmonicity": mode}, target_units=_TARGET_GHZ, **_COMMON
    )["qubit_anharmonicity"]["0"]

    assert best["value"] == pytest.approx(expected_value)
    assert best["task_id"] == expected_task


def test_best_metric_ignores_array_values(init_db) -> None:
    _seed_anharmonicity((-0.21, "GHz"), ([999.0], "GHz"))

    best = MongoTaskResultHistoryRepository().aggregate_best_metrics(
        metric_modes={"qubit_anharmonicity": "maximize"}, target_units=_TARGET_GHZ, **_COMMON
    )["qubit_anharmonicity"]["0"]

    assert (best["value"], best["task_id"]) == (pytest.approx(-0.21), "task-1")


def test_best_metric_filters_scalar_numbers_before_sorting_and_grouping() -> None:
    pipelines: list[list[dict[str, Any]]] = []

    def record(pipeline: list[dict[str, Any]]) -> MagicMock:
        pipelines.append(pipeline)
        query = MagicMock()
        query.run.return_value = []
        return query

    with patch.object(TaskResultHistoryDocument, "aggregate", side_effect=record):
        MongoTaskResultHistoryRepository().aggregate_best_metrics(
            metric_modes={"qubit_anharmonicity": "maximize"}, **_COMMON
        )

    stages = [next(iter(stage)) for stage in pipelines[0]]
    numeric = pipelines[0].index(FINITE_METRIC_VALUE_STAGE)
    assert numeric < stages.index("$sort") < stages.index("$group")


def test_average_metric_skips_incompatible_and_unlabeled_unit_buckets() -> None:
    average, _ = _average_with_buckets(
        [
            _bucket_doc([-0.21], "GHz"),
            _bucket_doc([-5.0, -6.0], "s"),
            _bucket_doc([-230.0], "MHz"),
            _bucket_doc([-300.0], None),
        ],
        _TARGET_GHZ,
    )

    assert average["value"] == pytest.approx(-0.22)
    assert average["stddev"] == pytest.approx(statistics.stdev([-0.21, -0.23]))


def test_average_metric_without_target_units_keeps_every_bucket() -> None:
    average, _ = _average_with_buckets([_bucket_doc([-0.2], "GHz"), _bucket_doc([-0.4], "s")], None)

    assert average["value"] == pytest.approx(-0.3)


def test_list_by_task_ids_stays_in_the_project(init_db) -> None:
    _insert_task_result_row(_seq=1)
    _insert_task_result_row(_seq=2)
    _insert_task_result_row(_seq=3, project_id="proj-2")

    docs = MongoTaskResultHistoryRepository().list_by_task_ids(
        project_id="proj-1", task_ids=["task-1", "task-3"]
    )

    assert [doc.task_id for doc in docs] == ["task-1"]


def test_update_raw_data_path_sets_paths_without_touching_the_result(init_db) -> None:
    """Raw data paths are stored before postprocess while the task is still running."""
    task = _sample_task()
    task.status = TaskStatusModel.RUNNING
    execution = _sample_execution_model()
    repository = MongoTaskResultHistoryRepository()
    repository.save(task, execution)

    repository.update_raw_data_path(
        project_id=execution.project_id,
        task_id=task.task_id,
        raw_data_path=["/calib/raw_data/CheckQubitSpectroscopy_0_raw_0.nc"],
    )

    stored = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert stored is not None
    assert stored.raw_data_path == ["/calib/raw_data/CheckQubitSpectroscopy_0_raw_0.nc"]
    assert stored.status == TaskStatusModel.RUNNING


def test_update_progress_sets_every_listed_task_in_one_write(init_db) -> None:
    """A batch's shared progress lands on each of its tasks, scoped to the project."""
    collection = init_db[TaskResultHistoryDocument.Settings.name]
    collection.insert_many(
        [
            {"project_id": "p1", "task_id": "t0", "note": {"keep": 1}},
            {"project_id": "p1", "task_id": "t1", "note": {}},
            {"project_id": "p1", "task_id": "t2", "note": {}},
            {"project_id": "p2", "task_id": "t0", "note": {}},
        ]
    )
    progress: dict[str, object] = {"current": 2, "total": 5}

    with patch.object(collection, "update_one") as update_one:
        MongoTaskResultHistoryRepository().update_progress(
            project_id="p1", task_ids=["t0", "t1"], progress=progress
        )

    update_one.assert_not_called()
    notes = {(row["project_id"], row["task_id"]): row["note"] for row in collection.find()}
    assert notes == {
        ("p1", "t0"): {"keep": 1, "progress": progress},
        ("p1", "t1"): {"progress": progress},
        ("p1", "t2"): {},
        ("p2", "t0"): {},
    }


def test_update_progress_with_no_tasks_writes_nothing(init_db) -> None:
    collection = init_db[TaskResultHistoryDocument.Settings.name]

    with patch.object(collection, "update_many") as update_many:
        MongoTaskResultHistoryRepository().update_progress(
            project_id="p1", task_ids=[], progress={"current": 1}
        )

    update_many.assert_not_called()
