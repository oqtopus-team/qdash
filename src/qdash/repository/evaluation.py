"""MongoDB reads and writes of evaluation runs, their evaluations, and what they were shown.

An evaluation run groups the evaluations of one request (a bulk run, or one ``qcal_evaluate``
call of a chat turn). The figure bytes an evaluation was shown are stored once per project,
addressed by their SHA-256, and a chat turn's admission is stored once per turn. This module
owns every query the evaluation services run against them, so the services never touch the
persistence models.
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING, Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.execution.evaluation import EvaluationDocument
from qdash.dbmodel.execution.evaluation_asset import EvaluationAssetDocument
from qdash.dbmodel.execution.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

# The stored records this repository returns and accepts. Services name them through these
# aliases so they depend on the repository's contract, not on the persistence models.
EvaluationRunRecord: TypeAlias = EvaluationRunDocument
# One evaluation of one task result.
TaskEvaluationRecord: TypeAlias = EvaluationDocument
EvaluationAssetRecord: TypeAlias = EvaluationAssetDocument
# What one chat turn was admitted with.
ChatTurnRecord: TypeAlias = AgentChatTurnDocument

# Runs requested at the same instant are ordered by run ID, so pages never repeat one.
_RUNS_NEWEST_FIRST = [
    ("requested_at", SortDirection.DESCENDING),
    ("run_id", SortDirection.DESCENDING),
]


class MongoEvaluationRepository:
    """Store and read evaluation runs, evaluations, figure assets, and chat turn admissions."""

    # --- runs -----------------------------------------------------------------------------

    def find_run(
        self, run_id: str, *, project_id: str | None = None
    ) -> EvaluationRunDocument | None:
        """The run with this ID, in ``project_id`` when given, else in any project."""
        query: dict[str, Any] = {"run_id": run_id}
        if project_id is not None:
            query["project_id"] = project_id
        run = EvaluationRunDocument.find_one(query).run()
        return run if isinstance(run, EvaluationRunDocument) else None

    def save_run(self, run: EvaluationRunDocument) -> None:
        """Write the run's current fields over the stored run."""
        run.save()

    def insert_run(
        self, run: EvaluationRunDocument, evaluations: Sequence[EvaluationDocument] = ()
    ) -> None:
        """Insert a new run, then its queued evaluations in one batch."""
        run.insert()
        if evaluations:
            EvaluationDocument.insert_many(list(evaluations))

    def insert_run_or_keep(self, run: EvaluationRunDocument) -> None:
        """Insert a run, keeping the run already stored under its ID in the same project.

        Re-raises the duplicate-key error when the ID is held by a run of another project, or
        by none that can be read.
        """
        try:
            run.insert()
        except DuplicateKeyError:
            existing = self.find_run(run.run_id)
            if existing is None or existing.project_id != run.project_id:
                raise

    def list_runs(
        self,
        *,
        project_id: str,
        chip_id: str | None,
        task_name: str | None,
        skip: int,
        limit: int,
    ) -> list[EvaluationRunDocument]:
        """One page of the project's runs, newest first, for one chip or task when given."""
        return (
            EvaluationRunDocument.find(_runs_query(project_id, chip_id, task_name))
            .sort(_RUNS_NEWEST_FIRST)
            .skip(skip)
            .limit(limit)
            .to_list()
        )

    def count_runs(self, *, project_id: str, chip_id: str | None, task_name: str | None) -> int:
        """How many runs ``list_runs`` pages through."""
        return EvaluationRunDocument.find(_runs_query(project_id, chip_id, task_name)).count()

    # --- evaluations ----------------------------------------------------------------------

    def list_runs_by_ids(
        self, *, project_id: str, run_ids: Sequence[str]
    ) -> list[EvaluationRunDocument]:
        """The project's evaluation runs with these IDs, in one query."""
        return EvaluationRunDocument.find(
            {"project_id": project_id, "run_id": {"$in": list(run_ids)}}
        ).run()

    def find_evaluation(
        self, evaluation_id: str, *, project_id: str | None = None
    ) -> EvaluationDocument | None:
        """The evaluation with this ID, in ``project_id`` when given, else in any project."""
        query: dict[str, Any] = {"evaluation_id": evaluation_id}
        if project_id is not None:
            query["project_id"] = project_id
        return EvaluationDocument.find_one(query).run()

    def save_evaluation(self, evaluation: EvaluationDocument) -> None:
        """Write the evaluation's current fields over the stored evaluation."""
        evaluation.save()

    def insert_evaluation(self, evaluation: EvaluationDocument) -> None:
        """Insert a new evaluation."""
        evaluation.insert()

    def insert_evaluation_or_stored(
        self, evaluation: EvaluationDocument
    ) -> EvaluationDocument | None:
        """Insert an evaluation; return the one stored first under its ID instead, if any.

        Returns None when this insert stored it. Re-raises the duplicate-key error when the ID
        is held by no evaluation that can be read.
        """
        try:
            evaluation.insert()
        except DuplicateKeyError:
            stored = self.find_evaluation(evaluation.evaluation_id)
            if stored is None:
                raise
            return stored
        return None

    def list_run_evaluations(
        self, run_ids: Sequence[str], *, statuses: Sequence[str] | None = None
    ) -> list[EvaluationDocument]:
        """The evaluations of the runs, in storage order, in one of ``statuses`` when given."""
        query: dict[str, Any] = (
            {"run_id": run_ids[0]} if len(run_ids) == 1 else {"run_id": {"$in": list(run_ids)}}
        )
        if statuses is not None:
            query["status"] = statuses[0] if len(statuses) == 1 else {"$in": list(statuses)}
        return EvaluationDocument.find(query).to_list()

    def list_by_ids(
        self, evaluation_ids: Sequence[str], *, project_id: str | None = None
    ) -> list[EvaluationDocument]:
        """The evaluations with these IDs, of ``project_id`` only when given."""
        query: dict[str, Any] = {"evaluation_id": {"$in": list(evaluation_ids)}}
        if project_id is not None:
            query["project_id"] = project_id
        return EvaluationDocument.find(query).to_list()

    def list_for_task(self, *, project_id: str, task_id: str) -> list[EvaluationDocument]:
        """Every evaluation of one task result, newest first."""
        return (
            EvaluationDocument.find({"project_id": project_id, "task_id": task_id})
            .sort([("requested_at", SortDirection.DESCENDING)])
            .to_list()
        )

    def cancel_unfinished(self, run_id: str, *, completed_at: datetime) -> None:
        """Record the run's pending and running evaluations cancelled, in one update.

        An evaluation that finishes while this runs keeps its result instead of being
        overwritten from a stale read.
        """
        EvaluationDocument.find(
            {"run_id": run_id, "status": {"$in": ["pending", "running"]}}
        ).update_many(
            {
                "$set": {
                    "status": "cancelled",
                    "error": "cancelled by user",
                    "completed_at": completed_at,
                }
            }
        ).run()

    # --- figure assets --------------------------------------------------------------------

    def find_asset(self, project_id: str, sha256: str) -> EvaluationAssetDocument | None:
        """The stored figure of the project with this SHA-256, if any."""
        asset = EvaluationAssetDocument.find_one({"project_id": project_id, "sha256": sha256}).run()
        return asset if isinstance(asset, EvaluationAssetDocument) else None

    def insert_asset_once(self, asset: EvaluationAssetDocument) -> None:
        """Store a figure unless one with its project and SHA-256 is already stored."""
        if self.find_asset(asset.project_id, asset.sha256) is not None:
            return
        # Another worker may persist the same content-addressed image first.
        with suppress(DuplicateKeyError):
            asset.insert()

    # --- chat turns -----------------------------------------------------------------------

    def find_chat_turn(
        self, *, username: str, session_id: str, request_id: str
    ) -> AgentChatTurnDocument | None:
        """The admission record of one chat turn, if its first request stored one."""
        turn = AgentChatTurnDocument.find_one(
            {"username": username, "session_id": session_id, "request_id": request_id}
        ).run()
        return turn if isinstance(turn, AgentChatTurnDocument) else None

    def insert_chat_turn_or_stored(self, turn: AgentChatTurnDocument) -> AgentChatTurnDocument:
        """Store a turn's admission, or return what its first request stored.

        Re-raises the duplicate-key error when the turn is held by no record that can be read.
        """
        try:
            turn.insert()
        except DuplicateKeyError:
            stored = self.find_chat_turn(
                username=turn.username, session_id=turn.session_id, request_id=turn.request_id
            )
            if stored is None:
                raise
            return stored
        return turn


def _runs_query(project_id: str, chip_id: str | None, task_name: str | None) -> dict[str, Any]:
    query: dict[str, Any] = {"project_id": project_id}
    if chip_id is not None and chip_id != "":
        query["chip_id"] = chip_id
    if task_name is not None and task_name != "":
        query["task_name"] = task_name
    return query


__all__ = [
    "ChatTurnRecord",
    "EvaluationAssetRecord",
    "EvaluationRunRecord",
    "MongoEvaluationRepository",
    "TaskEvaluationRecord",
]
