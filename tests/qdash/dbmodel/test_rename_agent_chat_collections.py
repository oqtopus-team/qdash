"""The startup migration that renames the Copilot-named agent chat collections.

Runs on mongomock, or on the MongoDB at ``QDASH_MIGRATION_TEST_MONGO_URI`` when it is set, in a
database of its own that is dropped afterwards. The merge and race handling it shares with the
run collections is covered by ``test_rename_calibration_run_collections.py``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import mongomock
import pytest
from bson import ObjectId
from pymongo import ASCENDING, IndexModel, MongoClient
from pymongo.errors import DuplicateKeyError, OperationFailure

from qdash.dbmodel.migration import (
    RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID,
    MigrationError,
    migrate_rename_agent_chat_collections,
    renames,
    run_pending_database_migrations,
)
from qdash.dbmodel.odm import init_odm
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument
from qdash.repository.agent_chat_store import MongoAgentChatStoreRepository, store_key

if TYPE_CHECKING:
    from collections.abc import Generator

    from pymongo.database import Database

OLD_SESSIONS = "copilot_chat_session"
OLD_TURNS = "copilot_chat_turn"
OLD_TEARDOWNS = "copilot_store_teardown"
OLD_GENERATIONS = "copilot_store_generation"
RENAMED = {
    OLD_SESSIONS: "agent_chat_session",
    OLD_TURNS: "agent_chat_turn",
    OLD_TEARDOWNS: "agent_chat_store_teardown",
    OLD_GENERATIONS: "agent_chat_store_generation",
}
OLD_INDEX = "copilot_chat_turn_unique_idx"
NEW_INDEX = "agent_chat_turn_unique_idx"
TURN_KEY = [("username", ASCENDING), ("session_id", ASCENDING), ("request_id", ASCENDING)]
SESSION_KEY = [("username", ASCENDING), ("session_id", ASCENDING)]
CHAT_MODELS = [AgentChatSessionDocument, AgentChatTurnDocument]


@pytest.fixture
def db(init_db: Any, monkeypatch: pytest.MonkeyPatch) -> Generator[Database[Any], None, None]:
    """A database of its own; ``init_db`` binds the models again for the tests that follow."""
    uri = os.getenv("QDASH_MIGRATION_TEST_MONGO_URI", "")
    client: Any = MongoClient(uri) if uri else mongomock.MongoClient()
    if not uri:
        _reject_index_name_conflicts(monkeypatch)
    name = f"qdash_rename_agent_chat_{uuid4().hex[:12]}"
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()
        init_odm(init_db, CHAT_MODELS)


def _reject_index_name_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a second name for indexed fields as MongoDB does; mongomock allows it."""
    create_indexes = mongomock.Collection.create_indexes

    def strict(self: Any, indexes: list[IndexModel], session: Any = None) -> list[str]:
        held = {tuple(info["key"]): name for name, info in self.index_information().items()}
        for index in indexes:
            name = index.document["name"]
            other = held.get(tuple(index.document["key"].items()), name)
            if other != name:
                raise OperationFailure(f"Index already exists with a different name: {other}", 85)
        return create_indexes(self, indexes, session)

    monkeypatch.setattr(mongomock.Collection, "create_indexes", strict)


def _session(session_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "_id": f"id-{session_id}",
        "username": "alice",
        "session_id": session_id,
        "title": f"Chat {session_id}",
        **fields,
    }


def _turn(request_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "_id": f"id-{request_id}",
        "username": "alice",
        "session_id": "s1",
        "request_id": request_id,
        "project_id": "p",
        "planner_model": "openai/model",
        **fields,
    }


def _generation(store: str, generation: str = "g1") -> dict[str, Any]:
    return {"_id": store_key("alice", store), "username": "alice", "generation": generation}


def _old_database(db: Database[Any]) -> None:
    db[OLD_SESSIONS].create_index(SESSION_KEY, unique=True, name="username_session_unique_idx")
    db[OLD_SESSIONS].insert_many([_session("s1"), _session("s2")])
    db[OLD_TURNS].create_index(TURN_KEY, unique=True, name=OLD_INDEX)
    db[OLD_TURNS].insert_many([_turn("r1"), _turn("r2")])
    db[OLD_TEARDOWNS].insert_one({"_id": store_key("alice", "s2"), "operation_id": "op"})
    db[OLD_GENERATIONS].insert_one(_generation("s1"))


def _contents(db: Database[Any]) -> dict[str, list[dict[str, Any]]]:
    names = [*RENAMED, *RENAMED.values()]
    return {name: list(db[name].find({}).sort("_id", ASCENDING)) for name in names}


def test_the_models_use_the_new_names() -> None:
    assert AgentChatSessionDocument.Settings.name == RENAMED[OLD_SESSIONS]
    assert AgentChatTurnDocument.Settings.name == RENAMED[OLD_TURNS]
    assert [index.document["name"] for index in AgentChatTurnDocument.Settings.indexes] == [
        NEW_INDEX
    ]


def test_a_new_database_needs_nothing(db: Database[Any]) -> None:
    stats = migrate_rename_agent_chat_collections(db, dry_run=False)

    assert (stats["matched"], stats["moved"], stats["index_replaced"]) == (0, 0, False)
    assert db.list_collection_names() == []


def test_a_dry_run_reports_and_changes_nothing(db: Database[Any]) -> None:
    _old_database(db)
    before = _contents(db)

    stats = migrate_rename_agent_chat_collections(db)

    assert (stats["matched"], stats["moved"], stats["index_replaced"]) == (6, 0, False)
    assert stats["collections"][OLD_TURNS] == {
        "renamed_to": "agent_chat_turn",
        "matched": 2,
        "moved": 0,
        "renamed": False,
        "conflicts": 0,
    }
    assert _contents(db) == before
    assert OLD_INDEX in db[OLD_TURNS].index_information()
    assert not set(RENAMED.values()) & set(db.list_collection_names())


def test_the_startup_runner_renames_all_four_once(db: Database[Any]) -> None:
    _old_database(db)
    before = _contents(db)

    first = run_pending_database_migrations(db, dry_run=False)
    stats = first[RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID]["stats"]

    assert (stats["matched"], stats["moved"], stats["index_replaced"]) == (6, 6, True)
    after = _contents(db)
    for old_name, new_name in RENAMED.items():
        assert after[new_name] == before[old_name]
        assert old_name not in db.list_collection_names()

    again = run_pending_database_migrations(db, dry_run=False)
    assert again[RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID]["already_completed"] is True
    assert _contents(db) == after


def test_init_odm_and_the_repository_accept_a_migrated_database(db: Database[Any]) -> None:
    _old_database(db)
    db[OLD_SESSIONS].insert_one(_session("s3", _id=ObjectId()))

    migrate_rename_agent_chat_collections(db, dry_run=False)
    init_odm(db, CHAT_MODELS)

    indexes = db["agent_chat_turn"].index_information()
    assert set(indexes) == {"_id_", NEW_INDEX}
    assert indexes[NEW_INDEX]["unique"] is True
    with pytest.raises(DuplicateKeyError):
        db["agent_chat_turn"].insert_one(_turn("r1", _id="another"))
    chat = AgentChatSessionDocument.find_one({"username": "alice", "session_id": "s3"}).run()
    assert chat is not None
    assert chat.title == "Chat s3"
    # The store keeps its generation; a new one would disown its transcript.
    assert MongoAgentChatStoreRepository().store_generation("alice", "s1") == "g1"


def test_init_odm_fails_while_the_old_index_name_is_kept(db: Database[Any]) -> None:
    """Why the migration replaces the index: a bare rename leaves a database that cannot start."""
    _old_database(db)
    db[OLD_TURNS].rename("agent_chat_turn")

    with pytest.raises(OperationFailure, match="different name"):
        init_odm(db, CHAT_MODELS)


@pytest.mark.parametrize("dropped", [False, True], ids=["renamed", "index dropped"])
def test_a_rerun_finishes_a_run_interrupted_at_the_index(db: Database[Any], dropped: bool) -> None:
    _old_database(db)
    db[OLD_TURNS].rename("agent_chat_turn")
    if dropped:
        db["agent_chat_turn"].drop_index(OLD_INDEX)

    stats = migrate_rename_agent_chat_collections(db, dry_run=False)
    repeated = migrate_rename_agent_chat_collections(db, dry_run=False)
    init_odm(db, CHAT_MODELS)

    assert stats["index_replaced"] is not dropped
    assert (repeated["matched"], repeated["moved"], repeated["index_replaced"]) == (0, 0, False)
    assert set(db["agent_chat_turn"].index_information()) == {"_id_", NEW_INDEX}
    assert len(_contents(db)["agent_chat_turn"]) == 2


def test_empty_new_collections_are_replaced(db: Database[Any]) -> None:
    """A worker that started first created them with their indexes and no records."""
    _old_database(db)
    init_odm(db, CHAT_MODELS)

    stats = migrate_rename_agent_chat_collections(db, dry_run=False)
    init_odm(db, CHAT_MODELS)

    assert all(entry["renamed"] for entry in stats["collections"].values())
    assert set(db["agent_chat_turn"].index_information()) == {"_id_", NEW_INDEX}
    assert [turn["request_id"] for turn in _contents(db)["agent_chat_turn"]] == ["r1", "r2"]


def test_an_empty_old_collection_leaves_the_new_records(db: Database[Any]) -> None:
    db[OLD_TURNS].create_index(TURN_KEY, unique=True, name=OLD_INDEX)
    db["agent_chat_turn"].create_index(TURN_KEY, unique=True, name=NEW_INDEX)
    db["agent_chat_turn"].insert_one(_turn("r1"))

    migrate_rename_agent_chat_collections(db, dry_run=False)

    assert OLD_TURNS not in db.list_collection_names()
    assert _contents(db)["agent_chat_turn"] == [_turn("r1")]


def test_records_only_the_old_collections_hold_are_added(db: Database[Any]) -> None:
    _old_database(db)
    init_odm(db, CHAT_MODELS)
    db["agent_chat_session"].insert_many([_session("s1"), _session("s3")])
    db["agent_chat_turn"].insert_one(_turn("r3"))
    db["agent_chat_store_generation"].insert_many([_generation("s1"), _generation("s3")])

    stats = migrate_rename_agent_chat_collections(db, dry_run=False)

    entry = stats["collections"][OLD_SESSIONS]
    assert (entry["matched"], entry["moved"], entry["renamed"]) == (2, 1, False)
    after = _contents(db)
    assert [chat["session_id"] for chat in after["agent_chat_session"]] == ["s1", "s2", "s3"]
    assert [turn["request_id"] for turn in after["agent_chat_turn"]] == ["r1", "r2", "r3"]
    assert after["agent_chat_store_generation"] == [_generation("s1"), _generation("s3")]
    assert not set(RENAMED) & set(db.list_collection_names())


@pytest.mark.parametrize(
    ("old_name", "held"),
    [
        pytest.param(OLD_SESSIONS, _session("s1", title="Other"), id="the same chat changed"),
        pytest.param(OLD_SESSIONS, _session("s1", _id="other"), id="another copy of the chat"),
        pytest.param(OLD_TURNS, _turn("r1", _id="other"), id="another copy of the turn"),
        pytest.param(OLD_GENERATIONS, _generation("s1", "g2"), id="another generation"),
    ],
)
def test_a_conflict_stops_the_startup_before_anything_changes(
    db: Database[Any], old_name: str, held: dict[str, Any]
) -> None:
    _old_database(db)
    db[RENAMED[old_name]].insert_one(held)
    before = _contents(db)

    dry_run = migrate_rename_agent_chat_collections(db)
    assert dry_run["collections"][old_name]["conflicts"] == 1
    with pytest.raises(MigrationError, match=f"1 record.*{old_name}/"):
        run_pending_database_migrations(db, dry_run=False)

    assert _contents(db) == before
    assert OLD_INDEX in db[OLD_TURNS].index_information()

    # Once one copy is kept, the next start completes.
    db[RENAMED[old_name]].delete_one({"_id": held["_id"]})
    result = run_pending_database_migrations(db, dry_run=False)
    assert result[RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID]["stats"]["moved"] == 6


def test_the_index_constants_name_what_the_document_declares() -> None:
    [index] = AgentChatTurnDocument.Settings.indexes
    assert index.document["name"] == renames._AGENT_CHAT_TURN_INDEX
    assert AgentChatTurnDocument.Settings.name == renames._AGENT_CHAT_TURN_COLLECTION
