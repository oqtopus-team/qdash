"""``save_finished`` ends a stored execution once, however many saves race to end it."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.repository.execution import MongoExecutionRepository
from qdash.repository.inmemory import InMemoryExecutionRepository

PROJECT_ID = "proj-1"


def _execution(status: str, message: str = "") -> ExecutionModel:
    return ExecutionModel(
        project_id=PROJECT_ID,
        username="tester",
        name="daily",
        execution_id="exec-1",
        calib_data_path="/tmp/calib",
        note={},
        status=status,
        tags=[],
        chip_id="chip-1",
        message=message,
        system_info=SystemInfoModel(),
    )


def _stored() -> ExecutionHistoryDocument:
    document = ExecutionHistoryDocument.find_one(
        {"project_id": PROJECT_ID, "execution_id": "exec-1"}
    ).run()
    assert document is not None
    return document


def test_the_first_save_ends_an_open_execution_and_later_ones_do_not(init_db: Any) -> None:
    repository = MongoExecutionRepository()
    repository.save(_execution("running"))

    assert repository.save_finished(_execution("completed")) is True
    assert repository.save_finished(_execution("failed", "late failure")) is False
    # The later save is still written, as save() writes it.
    assert (_stored().status, _stored().message) == ("failed", "late failure")


def test_an_execution_the_finalizer_ended_is_not_ended_again(init_db: Any) -> None:
    repository = MongoExecutionRepository()
    repository.save(_execution("running"))
    ExecutionHistoryDocument.find({"execution_id": "exec-1"}).update_many(
        {"$set": {"status": "cancelled"}}
    ).run()

    assert repository.save_finished(_execution("failed")) is False


def test_an_unsaved_execution_is_ended_by_its_first_save(init_db: Any) -> None:
    repository = MongoExecutionRepository()

    assert repository.save_finished(_execution("failed", "stopped by a plugin")) is True
    assert _stored().status == "failed"


def test_concurrent_saves_of_an_absent_execution_end_it_once(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_checked = threading.Barrier(2, timeout=5)
    winner_done = threading.Event()
    first_check = threading.local()
    end_if_open = MongoExecutionRepository._end_if_open

    def check_then_race(self: MongoExecutionRepository, execution: ExecutionModel) -> bool:
        ended = end_if_open(self, execution)
        if not getattr(first_check, "done", False):
            first_check.done = True
            # Both saves have now found no open execution; one inserts before the other.
            if both_checked.wait() == 1:
                assert winner_done.wait(5)
        return ended

    monkeypatch.setattr(MongoExecutionRepository, "_end_if_open", check_then_race)
    results: dict[str, bool] = {}

    def save(status: str) -> None:
        results[status] = MongoExecutionRepository().save_finished(_execution(status))
        if len(results) == 1:
            winner_done.set()

    threads = [threading.Thread(target=save, args=(status,)) for status in ("completed", "failed")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert sorted(results.values()) == [False, True]
    assert len(ExecutionHistoryDocument.find({"execution_id": "exec-1"}).run()) == 1


@pytest.mark.parametrize(
    ("stored", "ended"), [(None, True), ("scheduled", True), ("completed", False)]
)
def test_the_in_memory_repository_reports_the_same_transition(
    stored: str | None, ended: bool
) -> None:
    repository = InMemoryExecutionRepository()
    if stored is not None:
        repository.save(_execution(stored))

    assert repository.save_finished(_execution("failed")) is ended
    found = repository.find_by_id("exec-1")
    assert found is not None
    assert found.status == "failed"
