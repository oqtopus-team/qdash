"""MongoDB repository for the cool-down wiring event audit log."""

from __future__ import annotations

from typing import TypeAlias

from qdash.dbmodel.hardware.cooldown_wiring_event import CooldownWiringEventDocument
from qdash.dbmodel.odm import SortDirection
from qdash.repository.lookups import user_id_for_username

# The stored wiring checkpoint this repository returns. Services name it through this alias
# so they depend on the repository's contract, not on the persistence model.
CooldownWiringEventRecord: TypeAlias = CooldownWiringEventDocument


class MongoCooldownWiringEventRepository:
    """Append + query helpers for CooldownWiringEventDocument."""

    def append(
        self,
        *,
        project_id: str,
        cooldown_id: str,
        actor: str,
        action: str,
        comment: str,
        wiring_info_snapshot: str,
        block_count: int,
        image_count: int,
        extra: dict[str, str] | None = None,
    ) -> CooldownWiringEventDocument:
        doc = CooldownWiringEventDocument(
            project_id=project_id,
            cooldown_id=cooldown_id,
            actor_user_id=user_id_for_username(actor),
            actor=actor,
            action=action,
            comment=comment,
            wiring_info_snapshot=wiring_info_snapshot,
            block_count=block_count,
            image_count=image_count,
            extra=extra or {},
        )
        doc.insert()
        return doc

    def list_by_cooldown(
        self,
        *,
        project_id: str,
        cooldown_id: str,
        limit: int = 100,
        skip: int = 0,
    ) -> list[CooldownWiringEventDocument]:
        return list(
            CooldownWiringEventDocument.find({"project_id": project_id, "cooldown_id": cooldown_id})
            .sort([("created_at", SortDirection.DESCENDING)])
            .skip(skip)
            .limit(limit)
            .run()
        )
