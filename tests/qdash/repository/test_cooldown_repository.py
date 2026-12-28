"""Tests for the cool-down repository's chip association and removal."""

from datetime import UTC, datetime
from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.repository.cooldown import CooldownRecord, MongoCooldownRepository

PROJECT_ID = "proj-1"


def _insert_chip(chip_id: str = "chip-1", current_cooldown_id: str | None = None) -> None:
    ChipDocument(
        project_id=PROJECT_ID,
        chip_id=chip_id,
        username="alice",
        size=2,
        current_cooldown_id=current_cooldown_id,
        system_info=SystemInfoModel(),
    ).insert()


def _current_cooldown(chip_id: str = "chip-1") -> str | None:
    chip = ChipDocument.find_one({"project_id": PROJECT_ID, "chip_id": chip_id}).run()
    assert chip is not None
    return chip.current_cooldown_id


def test_set_chip_current_cooldown_points_the_chip_at_the_cooldown(init_db: Any) -> None:
    _insert_chip()
    repo = MongoCooldownRepository()

    repo.set_chip_current_cooldown(project_id=PROJECT_ID, chip_id="chip-1", cooldown_id="cd-1")

    assert _current_cooldown() == "cd-1"


def test_set_chip_current_cooldown_ignores_a_missing_chip(init_db: Any) -> None:
    MongoCooldownRepository().set_chip_current_cooldown(
        project_id=PROJECT_ID, chip_id="missing", cooldown_id="cd-1"
    )

    assert ChipDocument.find_all().count() == 0


def test_clear_chip_current_cooldown_only_clears_the_matching_cooldown(init_db: Any) -> None:
    _insert_chip("chip-1", current_cooldown_id="cd-1")
    _insert_chip("chip-2", current_cooldown_id="cd-2")
    repo = MongoCooldownRepository()

    repo.clear_chip_current_cooldown(project_id=PROJECT_ID, chip_id="chip-1", cooldown_id="cd-1")
    repo.clear_chip_current_cooldown(project_id=PROJECT_ID, chip_id="chip-2", cooldown_id="cd-1")

    assert _current_cooldown("chip-1") is None
    assert _current_cooldown("chip-2") == "cd-2"


def test_remove_deletes_the_loaded_cooldown(init_db: Any) -> None:
    repo = MongoCooldownRepository()
    repo.insert(
        CooldownRecord(
            project_id=PROJECT_ID,
            cooldown_id="cd-1",
            cryo_id="cryo-1",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    loaded = repo.get(project_id=PROJECT_ID, cooldown_id="cd-1")
    assert loaded is not None

    repo.remove(loaded)

    assert repo.get(project_id=PROJECT_ID, cooldown_id="cd-1") is None
