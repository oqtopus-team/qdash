"""Tests for CooldownService list and detail reads."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from qdash.api.services.cooldown_service import CooldownService
from qdash.dbmodel.cooldown import CooldownDocument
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
