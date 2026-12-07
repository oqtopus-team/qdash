"""Evaluations the chat planner makes: turn admission, idempotent storage, final answers."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any, Protocol

from pymongo.errors import DuplicateKeyError

from qdash.api.services.evaluation.assets import store_assets
from qdash.api.services.evaluation.models import ChatCallKey
from qdash.api.services.evaluation.serialization import (
    evaluator_from_record,
    input_from_record,
    output_from_record,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.evaluation import EvaluationPlannerModel
from qdash.dbmodel.agent_chat_turn import AgentChatTurnDocument
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument

if TYPE_CHECKING:
    from qdash.api.services.evaluation.models import EvaluationRecord
    from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

logger = logging.getLogger(__name__)


class ChatEvaluationStore(Protocol):
    """Where a `ChatEvaluationRecorder` stores evaluations and attaches the turn's answer."""

    def record_chat_evaluation(
        self,
        *,
        project_id: str,
        username: str,
        planner_model: str,
        record: EvaluationRecord,
        call_key: ChatCallKey | None = None,
    ) -> tuple[str, str] | None: ...

    def attach_chat_answer(
        self, evaluation_ids: list[str], answer: str, *, project_id: str | None = None
    ) -> None: ...


def same_chat_call(stored: EvaluationDocument, project_id: str, run_id: str) -> tuple[str, str]:
    """The IDs of a chat evaluation already stored for this call, refusing a foreign one."""
    if stored.project_id != project_id or stored.run_id != run_id:
        msg = f"evaluation {stored.evaluation_id} belongs to another chat call"
        raise RuntimeError(msg)
    return stored.run_id, stored.evaluation_id


def find_chat_turn(
    *, username: str, session_id: str, request_id: str
) -> AgentChatTurnDocument | None:
    """The admission record of one chat turn, if its first request stored one."""
    turn = AgentChatTurnDocument.find_one(
        AgentChatTurnDocument.username == username,
        AgentChatTurnDocument.session_id == session_id,
        AgentChatTurnDocument.request_id == request_id,
    ).run()
    return turn if isinstance(turn, AgentChatTurnDocument) else None


def admit_chat_turn(
    *,
    project_id: str,
    username: str,
    session_id: str,
    request_id: str,
    planner_model: str,
    task_id: str | None,
) -> AgentChatTurnDocument:
    """Store what the turn is admitted with, or read what its first request stored."""
    turn = AgentChatTurnDocument(
        username=username,
        session_id=session_id,
        request_id=request_id,
        project_id=project_id,
        planner_model=planner_model,
        task_id=task_id,
    )
    try:
        turn.insert()
    except DuplicateKeyError:
        stored = find_chat_turn(username=username, session_id=session_id, request_id=request_id)
        if stored is None:
            raise
        return stored
    return turn


def record_chat_evaluation(
    task_result_repository: MongoTaskResultHistoryRepository,
    *,
    project_id: str,
    username: str,
    planner_model: str,
    record: EvaluationRecord,
    call_key: ChatCallKey | None,
) -> tuple[str, str] | None:
    """Store one `qcal_evaluate` call as a run of one; see `EvaluationService`."""
    task_id = record.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        return None
    if call_key is not None:
        run_id, evaluation_id = call_key.ids(project_id, username)
        stored = EvaluationDocument.find_one(
            EvaluationDocument.evaluation_id == evaluation_id
        ).run()
        if stored is not None:
            return same_chat_call(stored, project_id, run_id)
    else:
        run_id, evaluation_id = f"evr_{uuid.uuid4().hex}", f"ev_{uuid.uuid4().hex}"
    docs = task_result_repository.find({"project_id": project_id, "task_id": task_id}, limit=1)
    if not docs:
        return None
    doc = docs[0]
    output = output_from_record(record)
    evaluator = evaluator_from_record(record)
    store_assets(project_id, record)
    requested = now()
    run = EvaluationRunDocument(
        run_id=run_id,
        project_id=project_id,
        chip_id=doc.chip_id,
        task_name=doc.name,
        entity_type="coupling" if "-" in (doc.qid or "") else "qubit",
        trigger="chat",
        mode="planner",
        planner_model=planner_model,
        requested_by=username,
        requested_at=requested,
        completed_at=requested,
        status="completed",
        total=1,
        completed_count=1,
        model=output.model,
        evaluator=evaluator,
    )
    evaluation = EvaluationDocument(
        evaluation_id=evaluation_id,
        run_id=run.run_id,
        project_id=project_id,
        chip_id=doc.chip_id,
        task_id=task_id,
        task_name=doc.name,
        qid=doc.qid or "",
        execution_id=doc.execution_id or "",
        status="completed",
        requested_at=requested,
        started_at=requested,
        completed_at=requested,
        input=input_from_record(
            record,
            None,
            reference_requested=True,
            examples_requested=bool(record.get("examples")),
        ),
        output=output,
        evaluator=evaluator,
        planner=EvaluationPlannerModel(model=planner_model),
    )
    if call_key is None:
        run.insert()
        evaluation.insert()
        return run.run_id, evaluation.evaluation_id
    # Another stream of the turn may store the same call at the same time:
    # the unique IDs let exactly one write win, and the first write is kept.
    try:
        run.insert()
    except DuplicateKeyError:
        existing_run = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run_id).run()
        if existing_run is None or existing_run.project_id != project_id:
            raise
    try:
        evaluation.insert()
    except DuplicateKeyError:
        stored = EvaluationDocument.find_one(
            EvaluationDocument.evaluation_id == evaluation_id
        ).run()
        if stored is None:
            raise
        return same_chat_call(stored, project_id, run_id)
    return run_id, evaluation_id


def attach_chat_answer(
    evaluation_ids: list[str], answer: str, *, project_id: str | None = None
) -> None:
    """Keep the planner's final answer with the evaluations it made in the turn."""
    if not evaluation_ids or not answer:
        return
    query: dict[str, Any] = {"evaluation_id": {"$in": evaluation_ids}}
    if project_id is not None:
        query["project_id"] = project_id
    for doc in EvaluationDocument.find(query).to_list():
        if doc.planner is None or doc.planner.answer == answer:
            continue
        doc.planner = doc.planner.model_copy(update={"answer": answer})
        doc.save()


class ChatEvaluationRecorder:
    """Records the evaluations the planner makes during one chat turn.

    `record` is called from the SSE translation on every `qcal_evaluate`
    result; `finish` once the turn's answer is known. Failures are logged and
    never interrupt the chat; an evaluation that was not stored is reported
    without IDs.

    With the turn's `session_id` and `request_id`, the original stream of a
    turn and every reattached stream that replays it store each call once, so
    a call whose result reached only a reattached stream is still recorded and
    the answer is attached by whichever stream sees the turn finish.
    """

    def __init__(
        self,
        service: ChatEvaluationStore,
        *,
        project_id: str,
        username: str,
        session_id: str | None,
        planner_model: str,
        task_id: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self._service = service
        self._project_id = project_id
        self._username = username
        self._session_id = session_id
        self._request_id = request_id
        self._planner_model = planner_model
        self._task_id = task_id
        self.evaluation_ids: list[str] = []

    def record(self, record: EvaluationRecord, call: str | None = None) -> dict[str, str] | None:
        """Store one evaluation; returns its run and evaluation ids, or None when not stored.

        `call` names the tool call within the turn; see `ChatCallKey`. A recorder of
        a known turn (with `session_id` and `request_id`) stores nothing without it.
        """
        if not record.get("task_id") and self._task_id is not None and self._task_id != "":
            # The opening figures of a task chat are the task's own.
            record = {**record, "task_id": self._task_id}
        key = None
        session_id, request_id = self._session_id, self._request_id
        if session_id is not None and request_id is not None and session_id and request_id:
            if call is None:
                # The call cannot be named the same way by every stream of the turn, so
                # storing it could file it twice: it is not stored.
                logger.warning(
                    "a chat evaluation without a result entry was not recorded (session %s)",
                    self._session_id,
                )
                return None
            key = ChatCallKey(session_id=session_id, request_id=request_id, call=call)
        try:
            ids = self._service.record_chat_evaluation(
                project_id=self._project_id,
                username=self._username,
                planner_model=self._planner_model,
                record=record,
                call_key=key,
            )
        except Exception:
            logger.exception("recording a chat evaluation failed (session %s)", self._session_id)
            return None
        if ids is None:
            return None
        run_id, evaluation_id = ids
        if evaluation_id not in self.evaluation_ids:
            self.evaluation_ids.append(evaluation_id)
        return {"run_id": run_id, "evaluation_id": evaluation_id}

    def finish(self, answer: str) -> None:
        """Attach the planner's answer to the evaluations of this turn."""
        try:
            self._service.attach_chat_answer(
                self.evaluation_ids, answer, project_id=self._project_id
            )
        except Exception:
            logger.exception("attaching the chat answer failed (session %s)", self._session_id)
