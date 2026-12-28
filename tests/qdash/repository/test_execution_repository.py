"""Tests for MongoExecutionRepository on the shared ODM connection."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.repository import execution as execution_module
from qdash.repository.execution import MongoExecutionRepository, OptimisticLockError

if TYPE_CHECKING:
    from pymongo.database import Database

PROJECT_ID = "proj-1"
FLOW_RUN_ID = "flow-run-1"


@pytest.fixture
def repository(init_db: Database[Any]) -> MongoExecutionRepository:
    return MongoExecutionRepository()


def _collection() -> Any:
    return ExecutionHistoryDocument.get_collection()


def _insert_execution(
    *,
    execution_id: str = "exec-1",
    project_id: str | None = PROJECT_ID,
    flow_run_id: str | None = FLOW_RUN_ID,
    status: str = "scheduled",
    claimed: bool = False,
    note: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert a plain-dict execution fixture directly into the collection."""
    stored_note: dict[str, Any] = dict(note or {})
    if flow_run_id is not None:
        stored_note["flow_run_id"] = flow_run_id
    if claimed:
        stored_note["claimed_at"] = "already-claimed"
    doc = {
        "project_id": project_id,
        "execution_id": execution_id,
        "status": status,
        "note": stored_note,
        "username": "alice",
        "name": "run",
        "calib_data_path": "",
        "tags": [],
        "chip_id": "chip-1",
        "message": "",
        "system_info": {},
    }
    _collection().insert_one(doc)
    return doc


def _model(project_id: str = PROJECT_ID) -> ExecutionModel:
    return ExecutionModel(
        project_id=project_id,
        username="alice",
        name="run",
        execution_id="exec-1",
        calib_data_path="",
        note={},
        status=ExecutionStatusModel.RUNNING,
        tags=[],
        chip_id="chip-1",
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info={},
    )


def test_claims_matching_scheduled_execution(repository: MongoExecutionRepository) -> None:
    """A matching scheduled, unclaimed execution is claimed and stamped with claimed_at."""
    _insert_execution()

    claimed_id = repository.claim_scheduled_execution(
        project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID
    )

    assert claimed_id == "exec-1"
    stored = _collection().find_one({"execution_id": "exec-1"})
    assert stored is not None
    assert stored["note"]["claimed_at"] is not None


@pytest.mark.parametrize(
    "insert_kwargs",
    [
        pytest.param({"flow_run_id": "other-flow-run"}, id="different-flow-run-id"),
        pytest.param({"claimed": True}, id="already-claimed"),
        pytest.param({"status": "running"}, id="not-scheduled"),
        pytest.param({"project_id": "other-project"}, id="different-project"),
    ],
)
def test_returns_none_when_nothing_matches(
    repository: MongoExecutionRepository, insert_kwargs: dict[str, Any]
) -> None:
    """No matching row means claim_scheduled_execution returns None without raising."""
    _insert_execution(**insert_kwargs)

    claimed_id = repository.claim_scheduled_execution(
        project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID
    )

    assert claimed_id is None


def test_returns_none_when_mongo_call_raises(repository: MongoExecutionRepository) -> None:
    """A mongo failure is swallowed and reported as None instead of being raised."""
    with patch.object(MongoExecutionRepository, "_collection", side_effect=RuntimeError("boom")):
        claimed_id = repository.claim_scheduled_execution(
            project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID
        )

    assert claimed_id is None


def test_operations_reuse_the_shared_connection(repository: MongoExecutionRepository) -> None:
    """No call opens a MongoClient of its own; all of them use the ODM collection."""
    _insert_execution()

    with patch("pymongo.MongoClient", side_effect=AssertionError("opened a client")):
        assert (
            repository.claim_scheduled_execution(project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID)
            == "exec-1"
        )
        updated = repository.update_with_optimistic_lock(
            "exec-1",
            lambda model: setattr(model, "message", "updated"),
            initial_model=_model(),
        )

    assert updated.message == "updated"
    assert not hasattr(execution_module, "MongoClient")


def test_persistent_contention_gives_up_after_bounded_retries(
    repository: MongoExecutionRepository,
) -> None:
    """A version check that never matches stops after max_retries instead of spinning."""
    _insert_execution()
    calls: list[int] = []

    def bump_version(model: ExecutionModel) -> None:
        # A concurrent writer bumps the version between every read and write.
        calls.append(1)
        _collection().update_one({"execution_id": "exec-1"}, {"$inc": {"_version": 1}})

    _collection().update_one({"execution_id": "exec-1"}, {"$set": {"_version": 1}})
    with (
        patch.object(execution_module.time, "sleep") as sleep,
        pytest.raises(OptimisticLockError, match="gave up after 4 attempts"),
    ):
        repository.update_with_optimistic_lock(
            "exec-1", bump_version, initial_model=_model(), max_retries=3
        )

    assert len(calls) == 4
    assert sleep.call_count == 3
    assert all(call.args[0] <= 0.2 for call in sleep.call_args_list)


def test_updates_are_scoped_to_the_project(repository: MongoExecutionRepository) -> None:
    """An execution ID reused in another project is neither read nor written."""
    _insert_execution(project_id="other-project", note={"owner": "other"})
    _insert_execution(project_id=PROJECT_ID, note={"owner": "mine"})

    repository.update_with_optimistic_lock(
        "exec-1",
        lambda model: model.note.update({"seen": model.note["owner"]}),
        initial_model=_model(),
    )

    other = _collection().find_one({"project_id": "other-project"})
    mine = _collection().find_one({"project_id": PROJECT_ID})
    assert other is not None
    assert mine is not None
    assert "seen" not in other["note"]
    assert mine["note"]["seen"] == "mine"


def test_a_scoped_upsert_inserts_into_the_scoped_project(
    repository: MongoExecutionRepository,
) -> None:
    initial = _model()
    initial.project_id = None

    repository.update_with_optimistic_lock(
        "exec-1",
        lambda model: setattr(model, "message", "first"),
        initial_model=initial,
        project_id=PROJECT_ID,
    )
    updated = repository.update_with_optimistic_lock(
        "exec-1",
        lambda model: setattr(model, "message", model.message + "+second"),
        project_id=PROJECT_ID,
    )

    assert updated.message == "first+second"
    [stored] = list(_collection().find({"execution_id": "exec-1"}))
    assert stored["project_id"] == PROJECT_ID


def test_a_scoped_update_rejects_an_initial_model_from_another_project(
    repository: MongoExecutionRepository,
) -> None:
    with pytest.raises(ValueError, match="initial model belongs to 'other-project'"):
        repository.update_with_optimistic_lock(
            "exec-1",
            lambda model: None,
            initial_model=_model(project_id="other-project"),
            project_id=PROJECT_ID,
        )

    assert _collection().count_documents({"execution_id": "exec-1"}) == 0


def test_find_by_id_is_scoped_to_the_project_when_given(
    repository: MongoExecutionRepository,
) -> None:
    _insert_execution(project_id="other-project")

    assert repository.find_by_id("exec-1", project_id=PROJECT_ID) is None
    found = repository.find_by_id("exec-1")
    assert found is not None
    assert found.project_id == "other-project"
