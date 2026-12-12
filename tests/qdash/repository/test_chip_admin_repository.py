"""Tests for the repository that edits chip metadata and notes and deletes chips."""

from datetime import UTC, datetime
from typing import Any

from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.chip_note import ChipNoteDocument
from qdash.dbmodel.cooldown import CooldownDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.repository.chip_admin import (
    ChipDeletionCounts,
    ChipEntityCounts,
    MongoChipAdminRepository,
)

PROJECT_ID = "project-1"
CHIP_ID = "chip-1"
SCOPE: dict[str, Any] = {
    "scope_type": "cooldown",
    "scope_key": "cooldown:cd-1",
    "cooldown_id": "cd-1",
    "scope_started_at": datetime(2026, 1, 1, tzinfo=UTC),
    "scope_ended_at": None,
    "scope_source": "explicit",
}


def _insert_chip(chip_id: str = CHIP_ID) -> None:
    ChipDocument(
        project_id=PROJECT_ID,
        chip_id=chip_id,
        username="alice",
        size=2,
        system_info=SystemInfoModel(),
    ).insert()


def _insert_entities(chip_id: str = CHIP_ID) -> None:
    for qid in ("0", "1"):
        QubitDocument(
            project_id=PROJECT_ID,
            username="alice",
            qid=qid,
            chip_id=chip_id,
            data={},
            system_info=SystemInfoModel(),
        ).insert()
    CouplingDocument(
        project_id=PROJECT_ID,
        username="alice",
        qid="0-1",
        chip_id=chip_id,
        data={},
        system_info=SystemInfoModel(),
    ).insert()


def _stored_chip() -> ChipDocument:
    doc = ChipDocument.find_one({"project_id": PROJECT_ID, "chip_id": CHIP_ID}).run()
    assert doc is not None
    return doc


def test_update_chip_sets_only_the_given_fields(init_db: Any) -> None:
    _insert_chip()
    repo = MongoChipAdminRepository()
    note = NoteModel(content="cold", updated_by="alice")

    assert repo.update_chip(PROJECT_ID, CHIP_ID, activity_status="inactive")
    assert repo.update_chip(PROJECT_ID, CHIP_ID, note=note)

    stored = _stored_chip()
    assert (stored.activity_status, stored.topology_id, stored.note.content) == (
        "inactive",
        None,
        "cold",
    )
    assert stored.system_info.updated_at is not None
    assert repo.find_global_note(PROJECT_ID, CHIP_ID) == stored.note


def test_missing_chip_reads_as_none_and_is_not_updated(init_db: Any) -> None:
    repo = MongoChipAdminRepository()

    assert repo.find_global_note(PROJECT_ID, CHIP_ID) is None
    assert not repo.update_chip(PROJECT_ID, CHIP_ID, topology_id="linear-2")
    assert ChipDocument.find({}).count() == 0


def test_scoped_note_is_inserted_then_replaced_then_deleted(init_db: Any) -> None:
    repo = MongoChipAdminRepository()
    key = SCOPE["scope_key"]

    repo.save_scoped_note(PROJECT_ID, CHIP_ID, NoteModel(content="first"), **SCOPE)
    inferred: dict[str, Any] = {**SCOPE, "scope_source": "inferred"}
    repo.save_scoped_note(PROJECT_ID, CHIP_ID, NoteModel(content="second"), **inferred)

    rows = ChipNoteDocument.find({"project_id": PROJECT_ID, "chip_id": CHIP_ID}).to_list()
    assert [(row.note.content, row.scope_source) for row in rows] == [("second", "inferred")]
    assert rows[0].system_info.updated_at is not None
    found = repo.find_scoped_note(PROJECT_ID, CHIP_ID, key)
    assert found is not None
    assert found.content == "second"
    assert repo.find_scoped_note(PROJECT_ID, CHIP_ID, "time_range:other") is None

    repo.delete_scoped_note(PROJECT_ID, CHIP_ID, key)
    repo.delete_scoped_note(PROJECT_ID, CHIP_ID, key)

    assert repo.find_scoped_note(PROJECT_ID, CHIP_ID, key) is None


def test_counts_cover_every_row_that_references_the_chip(init_db: Any) -> None:
    _insert_chip()
    _insert_entities()
    _insert_entities("chip-2")
    QubitHistoryDocument(
        project_id=PROJECT_ID,
        username="alice",
        qid="0",
        status="pending",
        chip_id=CHIP_ID,
        data={},
        system_info=SystemInfoModel(),
    ).insert()
    CooldownDocument(
        project_id=PROJECT_ID,
        cooldown_id="cd-1",
        cryo_id="cryo-1",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        chip_ids=[CHIP_ID, "chip-2"],
    ).insert()
    repo = MongoChipAdminRepository()

    assert repo.count_entities(PROJECT_ID, CHIP_ID) == ChipEntityCounts(qubits=2, couplings=1)
    assert repo.count_deletion_impact(PROJECT_ID, CHIP_ID) == ChipDeletionCounts(
        qubits=2,
        couplings=1,
        task_results=0,
        qubit_history_snapshots=1,
        coupling_history_snapshots=0,
        cooldowns_referencing=1,
    )


def test_delete_chip_cascades_to_rows_and_cooldowns_and_keeps_history(init_db: Any) -> None:
    _insert_chip()
    _insert_chip("chip-2")
    _insert_entities()
    _insert_entities("chip-2")
    QubitHistoryDocument(
        project_id=PROJECT_ID,
        username="alice",
        qid="0",
        status="pending",
        chip_id=CHIP_ID,
        data={},
        system_info=SystemInfoModel(),
    ).insert()
    CooldownDocument(
        project_id=PROJECT_ID,
        cooldown_id="cd-1",
        cryo_id="cryo-1",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        chip_ids=[CHIP_ID, "chip-2"],
    ).insert()
    repo = MongoChipAdminRepository()

    repo.delete_chip(PROJECT_ID, CHIP_ID)

    assert ChipDocument.find({"project_id": PROJECT_ID}).to_list()[0].chip_id == "chip-2"
    assert repo.count_entities(PROJECT_ID, CHIP_ID) == ChipEntityCounts(qubits=0, couplings=0)
    assert repo.count_entities(PROJECT_ID, "chip-2") == ChipEntityCounts(qubits=2, couplings=1)
    assert QubitHistoryDocument.find({"chip_id": CHIP_ID}).count() == 1
    cooldown = CooldownDocument.find_one({"cooldown_id": "cd-1"}).run()
    assert cooldown is not None
    assert cooldown.chip_ids == ["chip-2"]
