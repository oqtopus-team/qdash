"""Tests for the note repository's lookups, scoped-note queries and summary projections."""

from datetime import UTC, datetime
from typing import Any

from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.metric_note import MetricNoteDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.target_note import TargetNoteDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.note import MetricNoteRecord, MongoNoteRepository, TargetNoteRecord

PROJECT_ID = "proj-1"
CHIP_ID = "chip-1"


def _note(content: str) -> NoteModel:
    return NoteModel(
        content=content, updated_by="alice", updated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )


def _insert_qubit(qid: str, note: NoteModel | None = None) -> None:
    QubitDocument(
        project_id=PROJECT_ID,
        username="alice",
        chip_id=CHIP_ID,
        qid=qid,
        data={},
        note=note or NoteModel(),
        system_info=SystemInfoModel(),
    ).insert()


def _insert_coupling(qid: str) -> None:
    CouplingDocument(
        project_id=PROJECT_ID,
        username="alice",
        chip_id=CHIP_ID,
        qid=qid,
        data={},
        system_info=SystemInfoModel(),
    ).insert()


def _target_note(
    target_id: str,
    *,
    scope_type: str,
    scope_key: str,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
) -> TargetNoteRecord:
    return TargetNoteRecord(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        target_type="qubit",
        target_id=target_id,
        note=_note(target_id),
        scope_type=scope_type,
        scope_key=scope_key,
        scope_started_at=started_at,
        scope_ended_at=ended_at,
        scope_source="test",
    )


def _metric_note(target_id: str, *, scope_key: str) -> MetricNoteRecord:
    return MetricNoteRecord(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        target_type="qubit",
        target_id=target_id,
        metric_key="t1",
        note=_note(target_id),
        scope_type="cooldown",
        scope_key=scope_key,
        scope_source="test",
    )


def test_find_target_picks_the_qubit_or_coupling_collection(init_db: Any) -> None:
    _insert_qubit("0")
    _insert_coupling("0-1")
    repo = MongoNoteRepository()

    qubit = repo.find_target(
        project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="qubit", target_id="0"
    )
    coupling = repo.find_target(
        project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="coupling", target_id="0-1"
    )

    assert isinstance(qubit, QubitDocument)
    assert isinstance(coupling, CouplingDocument)
    assert (
        repo.find_target(
            project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="coupling", target_id="0"
        )
        is None
    )


def test_save_target_writes_back_the_legacy_note(init_db: Any) -> None:
    _insert_qubit("0")
    repo = MongoNoteRepository()
    qubit = repo.find_target(
        project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="qubit", target_id="0"
    )
    assert qubit is not None

    qubit.note = _note("drift")
    repo.save_target(qubit)

    stored = QubitDocument.find_one({"project_id": PROJECT_ID, "qid": "0"}).run()
    assert stored is not None
    assert stored.note.content == "drift"


def test_scoped_note_insert_find_save_and_delete(init_db: Any) -> None:
    repo = MongoNoteRepository()
    target = _target_note("0", scope_type="cooldown", scope_key="cooldown:cd-1")
    metric = _metric_note("0", scope_key="cooldown:cd-1")
    repo.insert_note(target)
    repo.insert_note(metric)

    found_target = repo.find_target_note(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        target_type="qubit",
        target_id="0",
        scope_key="cooldown:cd-1",
    )
    found_metric = repo.find_metric_note(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        target_type="qubit",
        target_id="0",
        metric_key="t1",
        scope_key="cooldown:cd-1",
    )
    assert found_target is not None
    assert found_metric is not None

    found_target.note = _note("edited")
    repo.save_note(found_target)
    repo.delete_note(found_metric)

    stored = TargetNoteDocument.find_one({"target_id": "0"}).run()
    assert stored is not None
    assert stored.note.content == "edited"
    assert MetricNoteDocument.find_all().count() == 0


def test_find_scoped_notes_for_a_cooldown_adds_time_ranges_inside_it(init_db: Any) -> None:
    repo = MongoNoteRepository()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = datetime(2026, 2, 1, tzinfo=UTC)
    repo.insert_note(_target_note("exact", scope_type="cooldown", scope_key="cooldown:cd-1"))
    repo.insert_note(
        _target_note(
            "inside",
            scope_type="time_range",
            scope_key="time_range:inside",
            started_at=datetime(2026, 1, 10, tzinfo=UTC),
            ended_at=datetime(2026, 1, 20, tzinfo=UTC),
        )
    )
    repo.insert_note(
        _target_note(
            "after",
            scope_type="time_range",
            scope_key="time_range:after",
            started_at=datetime(2026, 1, 10, tzinfo=UTC),
            ended_at=datetime(2026, 3, 1, tzinfo=UTC),
        )
    )
    repo.insert_note(_metric_note("exact", scope_key="cooldown:cd-1"))

    targets, metrics = repo.find_scoped_notes(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        scope_type="cooldown",
        scope_key="cooldown:cd-1",
        started_at=start,
        ended_at=end,
    )

    assert sorted(n.target_id for n in targets) == ["exact", "inside"]
    assert [n.target_id for n in metrics] == ["exact"]


def test_find_scoped_notes_for_a_time_range_matches_overlapping_windows(init_db: Any) -> None:
    repo = MongoNoteRepository()
    repo.insert_note(
        _target_note(
            "overlap",
            scope_type="time_range",
            scope_key="time_range:a",
            started_at=datetime(2026, 1, 5, tzinfo=UTC),
            ended_at=datetime(2026, 1, 15, tzinfo=UTC),
        )
    )
    repo.insert_note(
        _target_note(
            "open",
            scope_type="time_range",
            scope_key="time_range:b",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    repo.insert_note(
        _target_note(
            "before",
            scope_type="time_range",
            scope_key="time_range:c",
            started_at=datetime(2025, 12, 1, tzinfo=UTC),
            ended_at=datetime(2025, 12, 31, tzinfo=UTC),
        )
    )
    repo.insert_note(
        _target_note(
            "later",
            scope_type="time_range",
            scope_key="time_range:d",
            started_at=datetime(2026, 3, 1, tzinfo=UTC),
            ended_at=datetime(2026, 3, 2, tzinfo=UTC),
        )
    )

    targets, metrics = repo.find_scoped_notes(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        scope_type="time_range",
        scope_key="time_range:requested",
        started_at=datetime(2026, 1, 10, tzinfo=UTC),
        ended_at=datetime(2026, 2, 1, tzinfo=UTC),
    )

    assert sorted(n.target_id for n in targets) == ["open", "overlap"]
    assert metrics == []


def test_find_scoped_notes_for_global_reads_only_the_exact_key(init_db: Any) -> None:
    repo = MongoNoteRepository()
    repo.insert_note(_target_note("g", scope_type="global", scope_key="global"))
    repo.insert_note(
        _target_note(
            "range",
            scope_type="time_range",
            scope_key="time_range:x",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )

    targets, _ = repo.find_scoped_notes(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        scope_type="global",
        scope_key="global",
        started_at=None,
        ended_at=None,
    )

    assert [n.target_id for n in targets] == ["g"]


def test_list_target_note_fields_projects_the_note_fields(init_db: Any) -> None:
    _insert_qubit("0", note=_note("qubit note"))
    _insert_qubit("1")
    _insert_coupling("0-1")
    repo = MongoNoteRepository()

    qubits = repo.list_target_note_fields(
        project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="qubit"
    )
    couplings = repo.list_target_note_fields(
        project_id=PROJECT_ID, chip_id=CHIP_ID, target_type="coupling"
    )

    assert {q.qid: q.note.content for q in qubits} == {"0": "qubit note", "1": ""}
    assert [c.qid for c in couplings] == ["0-1"]


def _insert_task_result(task_id: str, note: NoteModel) -> None:
    TaskResultHistoryDocument(
        project_id=PROJECT_ID,
        username="alice",
        task_id=task_id,
        name="CheckQubitSpectroscopy",
        upstream_id="",
        status="completed",
        message="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=[],
        note={},
        user_note=note,
        figure_path=[],
        json_figure_path=[],
        raw_data_path=[],
        start_at=datetime(2026, 1, 1, tzinfo=UTC),
        end_at=datetime(2026, 1, 1, tzinfo=UTC),
        elapsed_time=1.0,
        task_type="qubit",
        system_info=SystemInfoModel(),
        qid="0",
        execution_id="exec-1",
        tags=[],
        chip_id=CHIP_ID,
    ).insert()


def test_list_task_note_fields_reads_only_dated_user_notes(init_db: Any) -> None:
    _insert_task_result("noted", _note("check"))
    _insert_task_result("unnoted", NoteModel())

    rows = MongoNoteRepository().list_task_note_fields(project_id=PROJECT_ID, chip_id=CHIP_ID)

    assert [(r.task_id, r.qid, r.user_note.content) for r in rows] == [("noted", "0", "check")]
