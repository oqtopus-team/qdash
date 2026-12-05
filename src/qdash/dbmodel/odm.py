"""The single import point for the document mapper.

Every module imports ODM primitives from here rather than from the backing library, so the
backend can be replaced in one place. Ruff rule TID251 bans direct ``bunnet`` imports
elsewhere. ``tests/qdash/dbmodel/test_odm_contracts.py`` pins the persistence behaviour the
rest of the code relies on.
"""

from collections.abc import Sequence
from typing import Any

from bunnet import Document, SortDirection, init_bunnet
from bunnet.exceptions import DocumentNotFound
from pymongo.database import Database

__all__ = ["Document", "DocumentNotFound", "SortDirection", "init_odm"]


def init_odm(
    database: Database[Any],
    document_models: Sequence[type[Document]] | list[Any],
) -> None:
    """Bind ``document_models`` to collections of ``database`` and create their indexes."""
    init_bunnet(database=database, document_models=list(document_models))
