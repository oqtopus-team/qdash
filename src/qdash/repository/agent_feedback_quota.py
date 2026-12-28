"""Atomic sliding-window rate limit of agent feedback."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.workspace.agent_feedback_quota import AgentFeedbackQuotaDocument


class MongoAgentFeedbackQuotaRepository:
    """Reservations of each user's agent feedback in a project."""

    def reserve(
        self,
        project_id: str,
        user_id: str,
        *,
        limits: Sequence[tuple[int, timedelta]],
        at: datetime,
    ) -> str | None:
        """Count one report at *at* toward every ``(count, window)`` limit, or none; its ID.

        ``None`` when a limit is reached. The check and the write are one update of one
        document, which MongoDB applies atomically: entries are kept newest first, so a window
        has room while its limit-th newest entry is missing or has left the window. Of two
        concurrent reports the second is checked against the first.
        """
        reservation = uuid4().hex
        has_room = [
            {
                "$or": [
                    {f"entries.{count - 1}": {"$exists": False}},
                    {f"entries.{count - 1}.at": {"$lte": at - window}},
                ]
            }
            for count, window in limits
        ]
        update = {
            "$push": {
                "entries": {
                    "$each": [{"id": reservation, "at": at}],
                    "$position": 0,
                    "$slice": max(count for count, _ in limits),
                }
            },
            "$set": {"expires_at": at + max(window for _, window in limits)},
        }
        # Without room, the upsert tries to insert a second document for the user and the unique
        # index refuses it. So does the first report of a user when another one inserts the
        # document meanwhile, which the second attempt then updates.
        for _ in range(2):
            try:
                AgentFeedbackQuotaDocument.get_collection().update_one(
                    {"project_id": project_id, "user_id": user_id, "$and": has_room},
                    update,
                    upsert=True,
                )
            except DuplicateKeyError:
                continue
            return reservation
        return None

    def release(self, project_id: str, user_id: str, reservation: str) -> None:
        """Give back a reservation whose report was not stored."""
        AgentFeedbackQuotaDocument.get_collection().update_one(
            {"project_id": project_id, "user_id": user_id},
            {"$pull": {"entries": {"id": reservation}}},
        )
