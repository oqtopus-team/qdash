"""Tests for task result history repository persistence side effects."""

import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypeAlias, TypedDict
from unittest.mock import MagicMock, patch

import pytest
from typing_extensions import override

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import (
    NativeExportParameterOutcome,
    NativeExportRecord,
    NativeExportStatus,
    QubitTaskModel,
    TaskStatusModel,
)
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import TaskWarning, Unit
from qdash.repository.inmemory import InMemoryTaskResultHistoryRepository
from qdash.repository.metric_pipeline import FINITE_METRIC_VALUE_STAGE
from qdash.repository.task_result_history import (
    MetricAggregateResult,
    MongoTaskResultHistoryRepository,
    MuxTaskRow,
    upsert_task_result,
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

    document = TaskResultHistoryDocument.from_datamodel(
        task, _sample_execution_model(), user_id=None, cooldown_id=""
    )

    assert document.quality_metrics == {"r2": 0.95}


def test_task_result_document_records_the_execution_backend(init_db) -> None:
    """A task result stores the backend its execution ran on; an unknown one never erases it."""
    task = _sample_task()
    execution = _sample_execution_model().model_copy(update={"backend": "qubex_emulator"})

    inserted = upsert_task_result(task, execution)
    assert inserted.backend == "qubex_emulator"

    upsert_task_result(task, _sample_execution_model())
    stored = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert stored is not None
    assert stored.backend == "qubex_emulator"


def test_task_result_document_without_a_backend_reads_as_none(init_db) -> None:
    """A result recorded before backends were stored names none."""
    document = TaskResultHistoryDocument.from_datamodel(
        _sample_task(), _sample_execution_model(), user_id=None, cooldown_id=""
    )

    assert document.backend is None


def test_task_result_document_keeps_quality_warnings_on_insert_and_update(init_db) -> None:
    """Task warnings are stored with the result, and an update replaces them."""
    task = _sample_task()
    first = TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")
    task.warnings = [first]

    inserted = upsert_task_result(task, _sample_execution_model())
    assert inserted.warnings == [first]
    stored = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert stored is not None
    assert stored.warnings == [first]

    task.warnings = []
    upsert_task_result(task, _sample_execution_model())
    updated = TaskResultHistoryDocument.find_one({"task_id": task.task_id}).run()
    assert updated is not None
    assert updated.warnings == []


def test_task_result_document_warnings_default_to_an_empty_list() -> None:
    """A result recorded before warnings existed reads back with no warnings."""
    assert TaskResultHistoryDocument.model_fields["warnings"].default_factory is list


def test_save_inserts_a_task_result_then_updates_the_same_record(init_db: Any) -> None:
    task = _sample_task()
    repo = MongoTaskResultHistoryRepository()

    repo.save(task, _sample_execution_model())
    task.message = "updated"
    repo.save(task, _sample_execution_model())

    rows = TaskResultHistoryDocument.find({"task_id": task.task_id}).to_list()
    assert [row.message for row in rows] == ["updated"]


_RepositoryType: TypeAlias = (
    type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository]
)
_REPOSITORIES: list[_RepositoryType] = [
    MongoTaskResultHistoryRepository,
    InMemoryTaskResultHistoryRepository,
]


def _native_export(status: NativeExportStatus, *, revision: int = 0) -> NativeExportRecord:
    return NativeExportRecord(
        status=status,
        revision=revision,
        backend="qubex",
        chip_id="test-chip",
        qid="0",
        target_type="qubit",
        published_parameters=["qubit_frequency"],
        parameter_versions={
            "qubit_frequency": {
                "value": 5.0,
                "unit": "GHz",
                "calibrated_at": datetime(2026, 1, 2, tzinfo=UTC),
            }
        },
        parameter_outcomes=[
            NativeExportParameterOutcome(parameter_name="qubit_frequency", status=status)
        ],
        updated_at=datetime(2026, 1, 2, tzinfo=UTC),
    )


def test_native_export_is_stored_with_the_result_and_updated_alone(init_db: Any) -> None:
    repo = MongoTaskResultHistoryRepository()
    task = _sample_task()
    repo.save(task, _sample_execution_model())
    [before] = TaskResultHistoryDocument.find({"task_id": task.task_id}).to_list()
    assert before.native_export is None

    pending = _native_export(NativeExportStatus.PENDING)
    assert repo.update_native_export(project_id=None, task_id=task.task_id, native_export=pending)
    # A later save of a run that holds no record keeps the stored one recoverable.
    repo.save(task, _sample_execution_model())
    [stored] = repo.list_pending_native_exports(project_id=None)
    assert stored.native_export is not None
    assert stored.native_export.status == NativeExportStatus.PENDING
    assert stored.native_export.updated_at == pending.updated_at
    assert stored.native_export.parameter_outcomes == pending.parameter_outcomes
    assert stored.native_export.parameter_versions["qubit_frequency"]["value"] == 5.0

    task.native_export = _native_export(NativeExportStatus.COMPLETED, revision=1)
    repo.save(task, _sample_execution_model())
    [after] = TaskResultHistoryDocument.find({"task_id": task.task_id}).to_list()
    assert after.native_export is not None
    assert after.native_export.status == NativeExportStatus.COMPLETED
    assert repo.list_pending_native_exports(project_id=None) == []


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_native_export_is_replaced_only_while_it_is_the_expected_one(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    seen = _native_export(NativeExportStatus.PENDING)
    claimed = seen.model_copy(update={"status": NativeExportStatus.UNKNOWN, "attempts": 1})
    retried = claimed.model_copy(update={"attempts": 2})

    def store(record: NativeExportRecord, expected: NativeExportRecord | None) -> bool:
        return repo.update_native_export(
            project_id=None, task_id=task.task_id, native_export=record, expected=expected
        )

    assert store(claimed, seen) is False
    repo.save(task, _sample_execution_model())
    assert store(claimed, seen) is False
    assert store(seen, None) is True
    # Without an expected record, only a result that has none is written.
    assert store(claimed, None) is False

    assert store(claimed, seen) is True
    assert store(claimed, seen) is False
    assert store(retried, claimed) is True
    # The status alone does not identify an attempt.
    assert store(seen, claimed) is False
    [found] = repo.list_pending_native_exports(project_id=None)
    assert found.native_export is not None
    assert found.native_export.attempts == 2


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_claimed_native_export_is_replaced_only_after_the_claim_expired(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    expires_at = datetime(2026, 1, 2, tzinfo=UTC)
    held = _native_export(NativeExportStatus.PENDING, revision=1).model_copy(
        update={"claim_expires_at": expires_at}
    )
    task.native_export = held
    repo.save(task, _sample_execution_model())

    def take_over(at: datetime) -> bool:
        return repo.update_native_export(
            project_id=None,
            task_id=task.task_id,
            native_export=_native_export(NativeExportStatus.COMPLETED, revision=2),
            expected=held,
            unclaimed_at=at,
        )

    assert take_over(expires_at - timedelta(seconds=1)) is False
    assert take_over(expires_at) is True


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_saving_a_task_never_restores_an_earlier_native_export(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    task.native_export = _native_export(NativeExportStatus.PENDING, revision=1)
    repo.save(task, _sample_execution_model())
    advanced = _native_export(NativeExportStatus.UNKNOWN, revision=2)
    repo.update_native_export(
        project_id=None,
        task_id=task.task_id,
        native_export=advanced,
        expected=task.native_export,
    )

    # The revision this task stored last, and one it could not store after losing its claim.
    for revision in (1, 2):
        task.native_export = _native_export(NativeExportStatus.FAILED, revision=revision)
        repo.save(task, _sample_execution_model())
        [found] = repo.list_pending_native_exports(project_id=None)
        assert found.native_export is not None
        assert found.native_export.status == NativeExportStatus.UNKNOWN

    task.native_export = _native_export(NativeExportStatus.PARTIAL, revision=3)
    repo.save(task, _sample_execution_model())
    [found] = repo.list_pending_native_exports(project_id=None)
    assert found.native_export is not None
    assert found.native_export.status == NativeExportStatus.PARTIAL


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_saving_a_task_never_replaces_a_claimed_native_export(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    claim = _native_export(NativeExportStatus.PENDING, revision=1).model_copy(
        update={"claim_expires_at": datetime.now(UTC) + timedelta(minutes=5)}
    )
    task.native_export = claim
    repo.save(task, _sample_execution_model())

    task.native_export = _native_export(NativeExportStatus.FAILED, revision=9)
    repo.save(task, _sample_execution_model())

    exists, stored = repo.find_native_export(project_id=None, task_id=task.task_id)
    assert exists is True
    assert stored is not None
    assert (stored.status, stored.revision) == (NativeExportStatus.PENDING, 1)
    assert repo.find_native_export(project_id=None, task_id="missing") == (False, None)


@pytest.mark.parametrize(("revision", "replaced"), [(0, False), (1, True)])
def test_saving_a_task_replaces_a_record_without_a_revision_only_by_a_later_one(
    init_db: Any, revision: int, replaced: bool
) -> None:
    export = _native_export(NativeExportStatus.PENDING).model_dump()
    del export["revision"], export["claim_expires_at"]
    task = _sample_task()
    execution = _sample_execution_model()
    _insert_task_result_row(project_id=None, task_id=task.task_id, native_export=export)

    task.native_export = _native_export(NativeExportStatus.COMPLETED, revision=revision)
    saved = upsert_task_result(task, execution)

    assert saved.native_export is not None
    assert (saved.native_export.status == NativeExportStatus.COMPLETED) is replaced


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_claims_of_two_workers_are_never_mistaken_for_each_other(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    held = _native_export(NativeExportStatus.PENDING, revision=1).model_copy(
        update={"claim_id": "first"}
    )
    task.native_export = held
    repo.save(task, _sample_execution_model())

    def finish(expected: NativeExportRecord) -> bool:
        return repo.update_native_export(
            project_id=None,
            task_id=task.task_id,
            native_export=_native_export(NativeExportStatus.COMPLETED, revision=2),
            expected=expected,
        )

    # Same revision, status, and attempts, but another worker's claim.
    assert finish(held.model_copy(update={"claim_id": "second"})) is False
    assert finish(held) is True


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_resync_request_adds_a_publication_to_an_active_claim_only(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    expires_at = datetime(2026, 1, 2, tzinfo=UTC)
    held = _native_export(NativeExportStatus.PENDING, revision=1).model_copy(
        update={"claim_id": "first", "claim_expires_at": expires_at}
    )
    task.native_export = held
    repo.save(task, _sample_execution_model())

    def request(claimed_at: datetime) -> bool:
        return repo.mark_native_export_resync_requested(
            project_id=None,
            task_id=task.task_id,
            published_parameters=["qubit_frequency", "t1"],
            claimed_at=claimed_at,
        )

    assert request(expires_at) is False
    assert request(expires_at - timedelta(seconds=1)) is True
    _, stored = repo.find_native_export(project_id=None, task_id=task.task_id)
    assert stored is not None
    assert stored.resync_requested is True
    assert (stored.status, stored.claim_id, stored.revision) == (held.status, "first", 2)
    assert stored.claim_expires_at == expires_at
    assert sorted(stored.published_parameters) == ["qubit_frequency", "t1"]
    assert sorted(stored.resync_parameters) == ["qubit_frequency", "t1"]
    # What the worker recorded is its own; a later request cannot be mistaken for older values.
    assert stored.parameter_versions.keys() == held.parameter_versions.keys()
    assert stored.parameter_versions["qubit_frequency"]["value"] == 5.0
    # The worker's record is stale now, so it cannot hide the request.
    assert (
        repo.update_native_export(
            project_id=None,
            task_id=task.task_id,
            native_export=_native_export(NativeExportStatus.COMPLETED, revision=2),
            expected=held,
        )
        is False
    )


@pytest.mark.parametrize("repo_type", _REPOSITORIES)
def test_task_result_is_inserted_only_when_absent(
    init_db: Any,
    repo_type: _RepositoryType,
) -> None:
    repo = repo_type()
    task = _sample_task()
    task.native_export = _native_export(NativeExportStatus.PENDING, revision=1)

    assert repo.insert_task_result_if_absent(task, _sample_execution_model()) is True
    task.native_export = _native_export(NativeExportStatus.FAILED, revision=9)
    assert repo.insert_task_result_if_absent(task, _sample_execution_model()) is False

    [stored] = repo.list_pending_native_exports(project_id=None)
    assert (stored.task_id, stored.name) == (task.task_id, task.name)
    assert stored.native_export is not None
    assert stored.native_export.revision == 1


def test_native_export_stored_without_a_revision_can_be_claimed(init_db: Any) -> None:
    export = _native_export(NativeExportStatus.PENDING).model_dump()
    del export["revision"], export["claim_expires_at"]
    _insert_task_result_row(_seq=1, native_export=export)
    repo = MongoTaskResultHistoryRepository()
    [loaded] = repo.list_pending_native_exports(project_id="proj-1")
    assert loaded.native_export is not None
    assert loaded.native_export.revision == 0

    claims = [
        repo.update_native_export(
            project_id="proj-1",
            task_id=loaded.task_id,
            native_export=_native_export(NativeExportStatus.PENDING, revision=1),
            expected=loaded.native_export,
            unclaimed_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
        for _ in range(2)
    ]

    assert claims == [True, False]


def test_only_one_thread_claims_an_in_memory_native_export() -> None:
    class SlowToStore(NativeExportRecord):
        """Leaves time for another thread between the comparison and the write."""

        @override
        def model_copy(self, **kwargs: Any) -> "SlowToStore":
            time.sleep(0.05)
            return super().model_copy(**kwargs)

    repo = InMemoryTaskResultHistoryRepository()
    task = _sample_task()
    seen = _native_export(NativeExportStatus.PENDING)
    task.native_export = seen
    repo.save(task, _sample_execution_model())
    barrier = threading.Barrier(2)

    def claim(_worker: int) -> bool:
        record = SlowToStore(status=NativeExportStatus.UNKNOWN, revision=1, attempts=1)
        barrier.wait(timeout=5)
        return repo.update_native_export(
            project_id=None, task_id=task.task_id, native_export=record, expected=seen
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, range(2)))

    assert sorted(claims) == [False, True]


@pytest.mark.parametrize("insert", [False, True], ids=["save", "insert-if-absent"])
def test_in_memory_native_export_is_detached_from_the_saved_task(insert: bool) -> None:
    repo = InMemoryTaskResultHistoryRepository()
    task = _sample_task()
    task.native_export = _native_export(NativeExportStatus.PENDING)
    if insert:
        repo.insert_task_result_if_absent(task, _sample_execution_model())
    else:
        repo.save(task, _sample_execution_model())

    task.native_export.status = NativeExportStatus.COMPLETED
    task.native_export.published_parameters.append("t1")
    task.native_export.parameter_versions["qubit_frequency"]["value"] = 9.0
    task.native_export.parameter_outcomes[0].error = "changed"

    _, stored = repo.find_native_export(project_id=None, task_id=task.task_id)
    assert stored == _native_export(NativeExportStatus.PENDING)


def test_in_memory_task_results_are_returned_as_copies() -> None:
    repo = InMemoryTaskResultHistoryRepository()
    task = _sample_task()
    task.native_export = _native_export(NativeExportStatus.PENDING)
    repo.save(task, _sample_execution_model())
    [loaded] = repo.list_pending_native_exports(project_id=None)

    repo.update_native_export(
        project_id=None,
        task_id=task.task_id,
        native_export=_native_export(NativeExportStatus.UNKNOWN),
        expected=task.native_export,
    )

    assert loaded.native_export is not None
    assert loaded.native_export.status == NativeExportStatus.PENDING


def test_in_memory_native_exports_match_mongodb() -> None:
    repo = InMemoryTaskResultHistoryRepository()
    execution = _sample_execution_model()
    for day in (3, None, 1, 2):
        task = _sample_task()
        task.task_id = f"task-{day}"
        task.start_at = None if day is None else datetime(2026, 1, day, tzinfo=UTC)
        task.native_export = _native_export(NativeExportStatus.PENDING)
        repo.save(task, execution)
        # The task restarts under its ID before it published anything again.
        task.native_export = None
        repo.save(task, execution)

    found = repo.list_pending_native_exports(project_id=None)

    assert [entry.task_id for entry in found] == ["task-None", "task-1", "task-2", "task-3"]


def test_native_export_update_reports_a_missing_result(init_db: Any) -> None:
    updated = MongoTaskResultHistoryRepository().update_native_export(
        project_id="proj-1",
        task_id="missing",
        native_export=_native_export(NativeExportStatus.PENDING),
    )

    assert updated is False


def test_pending_native_exports_are_filtered_and_oldest_first(init_db: Any) -> None:
    def insert(seq: int, export_status: str | None, **fields: Any) -> None:
        if export_status is not None:
            fields["native_export"] = {"status": export_status}
        _insert_task_result_row(
            _seq=seq, start_at=datetime(2026, 1, 10 - seq, tzinfo=UTC), **fields
        )

    insert(1, "failed")
    insert(2, "pending", status="failed")
    insert(3, "completed")
    insert(4, "partial", chip_id="chip-2")
    insert(5, "unknown", execution_id="exec-other")
    insert(6, "pending", project_id="proj-2")
    insert(7, None)
    repo = MongoTaskResultHistoryRepository()

    def found(**filters: Any) -> list[str]:
        results = repo.list_pending_native_exports(project_id="proj-1", **filters)
        return [result.task_id for result in results]

    assert found() == ["task-5", "task-4", "task-2", "task-1"]
    assert found(chip_id="chip-2") == ["task-4"]
    assert found(execution_id="exec-other") == ["task-5"]
    assert found(statuses=[NativeExportStatus.COMPLETED]) == ["task-3"]
    historical = repo.find_by_task_id(project_id="proj-1", task_id="task-7")
    assert historical is not None
    assert historical.native_export is None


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
