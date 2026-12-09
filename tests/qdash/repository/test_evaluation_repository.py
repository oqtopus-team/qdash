"""Tests for MongoEvaluationRepository: run pages, idempotent chat writes, and assets."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.repository.evaluation import (
    ChatTurnRecord,
    EvaluationAssetRecord,
    EvaluationRunRecord,
    MongoEvaluationRepository,
    TaskEvaluationRecord,
)

BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _run(
    run_id: str, *, project_id: str = "proj-1", minutes: int = 0, **fields: Any
) -> EvaluationRunRecord:
    return EvaluationRunRecord(
        run_id=run_id,
        project_id=project_id,
        chip_id=fields.pop("chip_id", "chip-1"),
        task_name=fields.pop("task_name", "CheckRabi"),
        entity_type="qubit",
        requested_by="alice",
        requested_at=BASE + timedelta(minutes=minutes),
        **fields,
    )


def _evaluation(
    evaluation_id: str, run_id: str, *, project_id: str = "proj-1", status: str = "pending"
) -> TaskEvaluationRecord:
    return TaskEvaluationRecord(
        evaluation_id=evaluation_id,
        run_id=run_id,
        project_id=project_id,
        chip_id="chip-1",
        task_id=f"task-{evaluation_id}",
        task_name="CheckRabi",
        qid="0",
        status=status,
    )


def test_runs_page_newest_first_with_ties_by_id_and_filters(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_run(_run("evr_a", minutes=1))
    repo.insert_run(_run("evr_b", minutes=1))
    repo.insert_run(_run("evr_c", minutes=0, task_name="CheckT1"))
    repo.insert_run(_run("evr_d", minutes=2, chip_id="chip-2"))
    repo.insert_run(_run("evr_x", project_id="proj-2", minutes=5))

    page = repo.list_runs(project_id="proj-1", chip_id=None, task_name=None, skip=0, limit=3)
    assert [run.run_id for run in page] == ["evr_d", "evr_b", "evr_a"]
    rest = repo.list_runs(project_id="proj-1", chip_id="", task_name="", skip=3, limit=3)
    assert [run.run_id for run in rest] == ["evr_c"]
    assert repo.count_runs(project_id="proj-1", chip_id=None, task_name=None) == 4
    assert repo.count_runs(project_id="proj-1", chip_id="chip-1", task_name="CheckRabi") == 2


def test_find_run_is_scoped_to_the_project_when_given(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_run(_run("evr_a", project_id="proj-2"))

    assert repo.find_run("evr_a") is not None
    assert repo.find_run("evr_a", project_id="proj-1") is None
    assert repo.find_run("evr_missing") is None


def test_insert_run_stores_its_evaluations(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_run(_run("evr_a"), [_evaluation("ev_1", "evr_a"), _evaluation("ev_2", "evr_a")])

    stored = repo.list_run_evaluations(["evr_a"])
    assert sorted(doc.evaluation_id for doc in stored) == ["ev_1", "ev_2"]


def test_insert_run_or_keep_keeps_the_same_projects_run_and_refuses_another(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_run(_run("evr_a", task_name="CheckT1"))

    repo.insert_run_or_keep(_run("evr_a", task_name="CheckRabi"))
    kept = repo.find_run("evr_a")
    assert kept is not None
    assert kept.task_name == "CheckT1"

    with pytest.raises(DuplicateKeyError):
        repo.insert_run_or_keep(_run("evr_a", project_id="proj-2"))


def test_insert_evaluation_or_stored_returns_the_first_write(init_db: Any) -> None:
    repo = MongoEvaluationRepository()

    assert repo.insert_evaluation_or_stored(_evaluation("ev_1", "evr_a")) is None
    stored = repo.insert_evaluation_or_stored(_evaluation("ev_1", "evr_b"))

    assert stored is not None
    assert stored.run_id == "evr_a"


def test_list_run_evaluations_filters_runs_and_statuses(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    for evaluation in (
        _evaluation("ev_1", "evr_a", status="pending"),
        _evaluation("ev_2", "evr_a", status="running"),
        _evaluation("ev_3", "evr_a", status="completed"),
        _evaluation("ev_4", "evr_b", status="pending"),
    ):
        repo.insert_evaluation(evaluation)

    def ids(docs: list[TaskEvaluationRecord]) -> list[str]:
        return sorted(doc.evaluation_id for doc in docs)

    assert ids(repo.list_run_evaluations(["evr_a"], statuses=["pending"])) == ["ev_1"]
    assert ids(repo.list_run_evaluations(["evr_a"], statuses=["pending", "running"])) == [
        "ev_1",
        "ev_2",
    ]
    assert ids(repo.list_run_evaluations(["evr_a", "evr_b"])) == ["ev_1", "ev_2", "ev_3", "ev_4"]


def test_list_by_ids_and_find_evaluation_respect_the_project(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_evaluation(_evaluation("ev_1", "evr_a"))
    repo.insert_evaluation(_evaluation("ev_2", "evr_b", project_id="proj-2"))

    assert [
        doc.evaluation_id for doc in repo.list_by_ids(["ev_1", "ev_2"], project_id="proj-1")
    ] == ["ev_1"]
    assert len(repo.list_by_ids(["ev_1", "ev_2"])) == 2
    assert repo.find_evaluation("ev_2", project_id="proj-1") is None
    assert repo.find_evaluation("ev_2") is not None


def test_cancel_unfinished_leaves_finished_evaluations_alone(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_evaluation(_evaluation("ev_1", "evr_a", status="pending"))
    repo.insert_evaluation(_evaluation("ev_2", "evr_a", status="running"))
    repo.insert_evaluation(_evaluation("ev_3", "evr_a", status="completed"))

    repo.cancel_unfinished("evr_a", completed_at=BASE)

    statuses = {doc.evaluation_id: doc.status for doc in repo.list_run_evaluations(["evr_a"])}
    assert statuses == {"ev_1": "cancelled", "ev_2": "cancelled", "ev_3": "completed"}


def test_list_for_task_is_newest_first(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    for index, evaluation_id in enumerate(("ev_old", "ev_new")):
        evaluation = _evaluation(evaluation_id, "evr_a")
        evaluation.task_id = "task-1"
        evaluation.requested_at = BASE + timedelta(minutes=index)
        repo.insert_evaluation(evaluation)

    docs = repo.list_for_task(project_id="proj-1", task_id="task-1")

    assert [doc.evaluation_id for doc in docs] == ["ev_new", "ev_old"]


def test_insert_asset_once_keeps_the_first_bytes(init_db: Any) -> None:
    repo = MongoEvaluationRepository()

    def asset(data: str) -> EvaluationAssetRecord:
        return EvaluationAssetRecord(
            project_id="proj-1", sha256="abc", mime_type="image/png", bytes=3, base64_data=data
        )

    repo.insert_asset_once(asset("first"))
    repo.insert_asset_once(asset("second"))

    stored = repo.find_asset("proj-1", "abc")
    assert stored is not None
    assert stored.base64_data == "first"
    assert repo.find_asset("proj-2", "abc") is None


def test_insert_chat_turn_or_stored_returns_the_first_admission(init_db: Any) -> None:
    repo = MongoEvaluationRepository()

    def turn(planner_model: str) -> ChatTurnRecord:
        return ChatTurnRecord(
            username="alice",
            session_id="s-1",
            request_id="r-1",
            project_id="proj-1",
            planner_model=planner_model,
        )

    first = repo.insert_chat_turn_or_stored(turn("openai/a"))
    again = repo.insert_chat_turn_or_stored(turn("openai/b"))

    assert first.planner_model == "openai/a"
    assert again.planner_model == "openai/a"
    assert repo.find_chat_turn(username="alice", session_id="s-1", request_id="r-2") is None


def test_list_runs_by_ids_stays_in_the_project(init_db: Any) -> None:
    repo = MongoEvaluationRepository()
    repo.insert_run(_run("evr_a"))
    repo.insert_run(_run("evr_b"))
    repo.insert_run(_run("evr_x", project_id="proj-2"))

    runs = repo.list_runs_by_ids(project_id="proj-1", run_ids=["evr_a", "evr_x"])

    assert [run.run_id for run in runs] == ["evr_a"]
