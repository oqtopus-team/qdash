"""Storage of append-only audit decisions, shared by agent and calibration session audits.

A decision collection has unique indexes on (scope, idempotency key) and (scope, quota slot),
so the quota check and the record are one insert. The ledger logic lives in
``qdash.api.services.audit_timeline.DecisionLedger``; it names its document class and calls
these reads and the insert, never the collection itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.odm import Document, SortDirection

if TYPE_CHECKING:
    from collections.abc import Mapping

DecisionT = TypeVar("DecisionT", bound=Document)


def find_by_key(document: type[DecisionT], scope: Mapping[str, str], key: str) -> DecisionT | None:
    """The decision of the scope recorded with this idempotency key, or None."""
    return document.find_one({**scope, "idempotency_key": key}).run()


def next_quota_slot(document: type[Document], scope: Mapping[str, str]) -> int:
    """One past the highest quota slot of the scope; a removed record leaves its slot."""
    last: list[Any] = list(
        document.find(dict(scope)).sort([("quota_slot", SortDirection.DESCENDING)]).limit(1).run()
    )
    return int(last[0].quota_slot) + 1 if last else 0


def insert_unique(decision: Document) -> bool:
    """Insert a decision; False when a unique index refused it (key or slot taken)."""
    try:
        decision.insert()
    except DuplicateKeyError:
        return False
    return True


__all__ = ["find_by_key", "insert_unique", "next_quota_slot"]
