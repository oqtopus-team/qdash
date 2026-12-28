"""Tests for CooldownService list and detail reads."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from qdash.api.schemas.cooldown import CooldownCreateRequest, CooldownUpdateRequest
from qdash.api.services.cooldown_service import CooldownService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.cooldown import CooldownDocument
from qdash.dbmodel.hardware.cryostat import CryostatDocument
from qdash.repository.cooldown import CooldownListRow, MongoCooldownRepository
from qdash.repository.cryostat import MongoCryostatRepository

PROJECT_ID = "proj-1"
WIRING_BLOCKS: list[dict[str, Any]] = [
    {"type": "image", "props": {"url": "data:image/png;base64," + "A" * 1000}}
]


def _service() -> CooldownService:
    return CooldownService(MongoCooldownRepository(), MongoCryostatRepository())


def _store(cooldown_id: str, started_at: datetime) -> None:
    CooldownDocument(
        project_id=PROJECT_ID,
        cooldown_id=cooldown_id,
        cryo_id="cryo-1",
        description=f"run {cooldown_id}",
        started_at=started_at,
        chip_ids=["chip-1"],
        wiring_info="| line | port |",
        wiring_blocks=WIRING_BLOCKS,
    ).insert()


def test_list_leaves_the_wiring_document_out(init_db: Any) -> None:
    _store("2026-001", datetime(2026, 1, 1, tzinfo=UTC))
    _store("2026-002", datetime(2026, 2, 1, tzinfo=UTC))

    listed = _service().list_all(project_id=PROJECT_ID).cooldowns

    assert [c.cooldown_id for c in listed] == ["2026-002", "2026-001"]
    assert listed[0].description == "run 2026-002"
    assert listed[0].chip_ids == ["chip-1"]
    assert all(c.wiring_info == "" and c.wiring_blocks == [] for c in listed)
    assert "wiring_info" not in CooldownListRow.Settings.projection
    assert "wiring_blocks" not in CooldownListRow.Settings.projection


def test_get_returns_the_wiring_document(init_db: Any) -> None:
    _store("2026-001", datetime(2026, 1, 1, tzinfo=UTC))

    detail = _service().get(project_id=PROJECT_ID, cooldown_id="2026-001")

    assert detail.wiring_info == "| line | port |"
    assert detail.wiring_blocks == WIRING_BLOCKS


def _insert_chip(chip_id: str = "chip-1") -> None:
    ChipDocument(
        project_id=PROJECT_ID,
        chip_id=chip_id,
        username="alice",
        size=2,
        system_info=SystemInfoModel(),
    ).insert()


def _chip_cooldown(chip_id: str = "chip-1") -> str | None:
    chip = ChipDocument.find_one({"project_id": PROJECT_ID, "chip_id": chip_id}).run()
    assert chip is not None
    return chip.current_cooldown_id


def _create_active(service: CooldownService) -> None:
    CryostatDocument(project_id=PROJECT_ID, cryo_id="cryo-1", name="Fridge").insert()
    service.create(
        project_id=PROJECT_ID,
        body=CooldownCreateRequest(
            cooldown_id="2026-001",
            cryo_id="cryo-1",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            chip_ids=["chip-1"],
        ),
    )


def test_creating_an_active_cooldown_marks_its_chips_and_ending_it_clears_them(
    init_db: Any,
) -> None:
    _insert_chip()
    service = _service()
    _create_active(service)
    assert _chip_cooldown() == "2026-001"

    service.update(
        project_id=PROJECT_ID,
        cooldown_id="2026-001",
        body=CooldownUpdateRequest(ended_at=datetime(2026, 2, 1, tzinfo=UTC)),
    )

    assert _chip_cooldown() is None


def test_deleting_a_cooldown_clears_its_chips_and_removes_it(init_db: Any) -> None:
    _insert_chip()
    service = _service()
    _create_active(service)

    service.delete(project_id=PROJECT_ID, cooldown_id="2026-001")

    assert _chip_cooldown() is None
    assert CooldownDocument.find_one({"cooldown_id": "2026-001"}).run() is None
