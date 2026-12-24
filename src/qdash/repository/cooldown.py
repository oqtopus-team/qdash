"""MongoDB repository for CooldownDocument."""

from datetime import datetime
from typing import ClassVar, TypeAlias

from pydantic import BaseModel, Field

from qdash.datamodel.note import NoteModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.cooldown import CooldownDocument
from qdash.dbmodel.lookups import invalidate_cooldown_lookup
from qdash.dbmodel.odm import SortDirection

# The stored cool-down this repository returns and accepts. Services name it through this
# alias so they depend on the repository's contract, not on the persistence model.
CooldownRecord: TypeAlias = CooldownDocument


class CooldownListRow(BaseModel):
    """Projection of a cool-down to the fields a list shows.

    The wiring document (``wiring_info`` and ``wiring_blocks``, with inline images) can reach
    megabytes; it is read only when one cool-down is fetched.
    """

    cooldown_id: str
    cryo_id: str
    description: str = ""
    started_at: datetime
    ended_at: datetime | None = None
    chip_ids: list[str] = Field(default_factory=list)
    note: NoteModel = Field(default_factory=NoteModel)

    class Settings:
        """Read only the list fields."""

        projection: ClassVar[dict[str, int]] = {
            "_id": 0,
            "cooldown_id": 1,
            "cryo_id": 1,
            "description": 1,
            "started_at": 1,
            "ended_at": 1,
            "chip_ids": 1,
            "note": 1,
        }


class MongoCooldownRepository:
    """CRUD + lookup helpers for CooldownDocument."""

    def list_all(
        self,
        *,
        project_id: str,
        cryo_id: str | None = None,
        chip_id: str | None = None,
    ) -> list[CooldownListRow]:
        """The project's cool-downs, newest start first, without their wiring documents."""
        query: dict[str, object] = {"project_id": project_id}
        if cryo_id is not None and cryo_id != "":
            query["cryo_id"] = cryo_id
        if chip_id is not None and chip_id != "":
            query["chip_ids"] = chip_id
        return (
            CooldownDocument.find(query)
            .sort([("started_at", SortDirection.DESCENDING)])
            .project(CooldownListRow)
            .run()
        )

    def get(self, *, project_id: str, cooldown_id: str) -> CooldownDocument | None:
        return CooldownDocument.find_one(
            {"project_id": project_id, "cooldown_id": cooldown_id}
        ).run()

    def find_with_chip(
        self, *, project_id: str, cooldown_id: str, chip_id: str
    ) -> CooldownDocument | None:
        """The cool-down ``cooldown_id`` when it includes ``chip_id``, or None."""
        return CooldownDocument.find_one(
            {"project_id": project_id, "cooldown_id": cooldown_id, "chip_ids": chip_id}
        ).run()

    def list_for_chip(self, *, project_id: str, chip_id: str) -> list[CooldownDocument]:
        """Every cool-down that includes ``chip_id``, in storage order."""
        return list(CooldownDocument.find({"project_id": project_id, "chip_ids": chip_id}).run())

    def find_current_for_chip(self, *, project_id: str, chip_id: str) -> CooldownDocument | None:
        """The cool-down the chip's ``current_cooldown_id`` points at, if it includes the chip."""
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if chip is None:
            return None
        cooldown_id = chip.current_cooldown_id
        if not isinstance(cooldown_id, str) or not cooldown_id:
            return None
        return self.find_with_chip(project_id=project_id, cooldown_id=cooldown_id, chip_id=chip_id)

    def find_active_for_chip(self, *, project_id: str, chip_id: str) -> CooldownDocument | None:
        """Return the chip's currently-active cool-down (ended_at is None)."""
        return CooldownDocument.find_one(
            {
                "project_id": project_id,
                "chip_ids": chip_id,
                "ended_at": None,
            }
        ).run()

    def find_for_timestamp(
        self, *, project_id: str, chip_id: str, when: datetime
    ) -> CooldownDocument | None:
        """Find which cool-down the chip was in at the given timestamp."""
        return CooldownDocument.find_one(
            {
                "project_id": project_id,
                "chip_ids": chip_id,
                "started_at": {"$lte": when},
                "$or": [{"ended_at": None}, {"ended_at": {"$gte": when}}],
            }
        ).run()

    def insert(self, doc: CooldownDocument) -> CooldownDocument:
        doc.insert()
        return doc

    def save(self, doc: CooldownDocument) -> CooldownDocument:
        doc.system_info.update_time()
        doc.save()
        return doc

    def delete(self, *, project_id: str, cooldown_id: str) -> bool:
        existing = self.get(project_id=project_id, cooldown_id=cooldown_id)
        if existing is None:
            return False
        existing.delete()
        return True

    def remove(self, doc: CooldownDocument) -> None:
        """Delete a cool-down already loaded with :meth:`get`."""
        doc.delete()

    def set_chip_current_cooldown(
        self, *, project_id: str, chip_id: str, cooldown_id: str | None
    ) -> None:
        """Point the chip's ``current_cooldown_id`` at ``cooldown_id``; a missing chip is a no-op."""
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if chip is None:
            return
        chip.current_cooldown_id = cooldown_id
        chip.system_info.update_time()
        chip.save()
        invalidate_cooldown_lookup(project_id=project_id, chip_id=chip_id)

    def clear_chip_current_cooldown(
        self, *, project_id: str, chip_id: str, cooldown_id: str
    ) -> None:
        """Clear the chip's ``current_cooldown_id`` only while it points to ``cooldown_id``."""
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if chip is None or chip.current_cooldown_id != cooldown_id:
            return
        chip.current_cooldown_id = None
        chip.system_info.update_time()
        chip.save()
        invalidate_cooldown_lookup(project_id=project_id, chip_id=chip_id)
