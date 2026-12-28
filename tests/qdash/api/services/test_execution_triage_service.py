"""Execution diagnosis: gated before any model call, read-only, and one active per scope."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from qdash.agent.config import AgentConfig, ModelConfig
from qdash.api.schemas.execution_triage import ChatModelSelection
from qdash.api.services.agent.triage import execution_service as execution_triage_service
from qdash.api.services.agent.triage import run_service as run_triage_service
from qdash.api.services.agent.triage.chat import TriageChatResult
from qdash.api.services.agent.triage.execution_service import CLEAN_SUMMARY, ExecutionTriageService
from qdash.api.services.agent.triage.run_service import TRIAGE_STALE_AFTER, TriageChat
from qdash.api.services.triage_tool_trace import MAX_TOOL_STEPS, MAX_TRIAGE_CONTEXT_BYTES
from qdash.common.utils.datetime import now
from qdash.datamodel.execution_triage import (
    ExecutionTriageEvaluationSummary,
    ExecutionTriageToolStep,
)
from qdash.datamodel.run_triage import RunTriageStatus
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.calibration.agent_session import AgentSessionDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.dbmodel.execution.execution_triage import ExecutionTriageDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument
from qdash.plugin_sdk import TaskWarning
from qdash.repository.execution_triage import MongoExecutionTriageRepository
from tests.qdash.api.routers.test_calibration_sessions import CHIP, lab  # noqa: F401 - fixture
from tests.qdash.api.services.test_run_triage_gate import KEY_ERROR_TRACE, VALIDATION_TRACE
from tests.qdash.api.services.test_triage_tool_trace import AUTH_HEADER, curl_command

pytestmark = pytest.mark.usefixtures("lab")

ANSWER = (
    "Q12 was pinned at the window edge.\n\n"
    "## Triage Summary\n\n"
    "| Qubit | Classification | Evidence | Next step |\n"
    "| --- | --- | --- | --- |\n"
    "| 12 | REANALYZED | spec-12 | Confirm on hardware |"
)


class FakeChat:
    """A chat runner that answers at once, or waits for ``release`` when it is given."""

    def __init__(
        self,
        answer: str = ANSWER,
        error: Exception | None = None,
        release: asyncio.Event | None = None,
        usage: dict[str, Any] | None = None,
        result: TriageChatResult | None = None,
    ) -> None:
        self.answer = answer
        # A full result, returned as given, such as one carrying a tool trace.
        self.result = result
        self.error = error
        self.release = release
        # With usage, the runner answers as the runtime does; without, with the bare answer.
        self.usage = usage
        self.calls: list[TriageChat] = []

    async def __call__(self, chat: TriageChat) -> str | TriageChatResult:
        self.calls.append(chat)
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        if self.usage is not None:
            return TriageChatResult(answer=self.answer, usage=self.usage)
        return self.answer


@pytest.fixture(autouse=True)
def agent_enabled(monkeypatch):
    monkeypatch.setattr(
        execution_triage_service, "load_agent_config", lambda: AgentConfig(enabled=True)
    )


def _execution(execution_id: str = "ex-1", status: str = "failed") -> None:
    ExecutionHistoryDocument(
        project_id="lab-a",
        username="owner",
        name="bringup",
        execution_id=execution_id,
        calib_data_path="/tmp",
        note={},
        status=status,
        tags=[],
        chip_id=CHIP,
        start_at=now(),
        message="",
        system_info=SystemInfoModel(),
    ).insert()


def _task(
    task_id: str,
    name: str,
    qid: str,
    minute: int,
    *,
    status: str = "completed",
    warnings: list[TaskWarning] | None = None,
    stack_trace: str = "",
    message: str = "",
    execution_id: str = "ex-1",
    figure_path: list[str] | None = None,
) -> None:
    start = now() + timedelta(minutes=minute)
    TaskResultHistoryDocument(
        project_id="lab-a",
        username="owner",
        task_id=task_id,
        name=name,
        upstream_id="",
        status=status,
        message=message,
        stack_trace=stack_trace,
        input_parameters={},
        output_parameters={},
        warnings=warnings or [],
        output_parameter_names=[],
        note={},
        figure_path=figure_path or [],
        start_at=start,
        end_at=start + timedelta(seconds=30),
        elapsed_time=30.0,
        task_type="qubit",
        system_info=SystemInfoModel(),
        qid=qid,
        execution_id=execution_id,
        tags=[],
        chip_id=CHIP,
    ).insert()


def _flagged_tasks() -> None:
    """Q12's warned spectroscopy and failed Chevron, Q14's code bug, and clean Q0."""
    _task(
        "spec-12",
        "CheckQubitSpectroscopy",
        "12",
        0,
        warnings=[TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")],
    )
    _task(
        "chevron-12",
        "CheckAdaptiveChevron",
        "12",
        2,
        status="failed",
        message="Chevron RMS 3.1 < 5.0",
        stack_trace=VALIDATION_TRACE,
    )
    _task("drag-14", "CreateDRAGPIPulse", "14", 1, status="failed", stack_trace=KEY_ERROR_TRACE)
    _task("spec-0", "CheckQubitSpectroscopy", "0", 0)


def _stored(evaluation_id: str) -> ExecutionTriageDocument:
    doc = ExecutionTriageDocument.find_one({"evaluation_id": evaluation_id}).run()
    assert doc is not None
    return doc


async def _settle() -> None:
    await asyncio.gather(*list(run_triage_service._RUNNING))


async def _trigger(service: ExecutionTriageService, **scope: Any):
    return await service.trigger(project_id="lab-a", execution_id="ex-1", username="owner", **scope)


class TestGate:
    @pytest.mark.asyncio
    async def test_a_clean_execution_makes_no_model_call(self):
        _execution(status="completed")
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0)
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert response.status == RunTriageStatus.SKIPPED_CLEAN
        assert response.summary == CLEAN_SUMMARY
        assert response.completed_at is not None
        assert response.flagged_qids == []
        assert chat.calls == []
        assert AgentChatSessionDocument.find({}).count() == 0
        assert _stored(response.evaluation_id).active_key is None

    @pytest.mark.asyncio
    async def test_an_execution_still_running_is_refused(self):
        _execution(status="running")
        _flagged_tasks()

        with pytest.raises(HTTPException) as refused:
            await _trigger(ExecutionTriageService(chat_runner=FakeChat()))

        assert refused.value.status_code == 409
        assert "has not ended" in str(refused.value.detail)
        assert ExecutionTriageDocument.find({}).count() == 0

    @pytest.mark.asyncio
    async def test_a_missing_execution_or_scope_is_not_found(self):
        _execution()
        _flagged_tasks()
        service = ExecutionTriageService(chat_runner=FakeChat())

        with pytest.raises(HTTPException) as no_execution:
            await service.trigger(project_id="lab-a", execution_id="ex-9", username="owner")
        with pytest.raises(HTTPException) as no_task:
            await _trigger(service, task_id="missing")
        with pytest.raises(HTTPException) as other_project:
            await service.trigger(project_id="lab-b", execution_id="ex-1", username="owner")

        assert no_execution.value.status_code == 404
        assert no_task.value.status_code == 404
        assert other_project.value.status_code == 404

    @pytest.mark.asyncio
    async def test_a_disabled_agent_is_refused(self, monkeypatch):
        monkeypatch.setattr(
            execution_triage_service, "load_agent_config", lambda: AgentConfig(enabled=False)
        )
        _execution()
        _flagged_tasks()

        with pytest.raises(HTTPException) as refused:
            await _trigger(ExecutionTriageService(chat_runner=FakeChat()))

        assert refused.value.status_code == 400


class TestReadOnlyDiagnosis:
    @pytest.mark.asyncio
    async def test_a_flagged_execution_is_diagnosed_in_a_read_only_chat(self):
        _execution()
        _flagged_tasks()
        ExecutionLockDocument.get_collection().delete_many({})
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert response.status == RunTriageStatus.PENDING
        assert response.execution_name == "bringup"
        assert response.chip_id == CHIP
        assert response.triggered_by == "owner"
        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.COMPLETED
        assert doc.flagged_qids == ["12", "14"]
        assert doc.flagged_task_ids == ["spec-12", "chevron-12", "drag-14"]
        assert doc.flagged_count == 3
        assert doc.summary is not None
        assert doc.summary.startswith("## Triage Summary")
        assert doc.completed_at is not None
        assert doc.active_key is None

        [call] = chat.calls
        assert call.read_only is True
        assert call.username == "owner"
        assert call.session_id == doc.chat_session_id
        assert call.access_token == "owner-token"  # noqa: S105 - the lab fixture's token
        assert call.message == "Diagnose the flagged tasks of execution bringup"
        assert "# Execution diagnosis" in call.opening
        assert "`TASK_WARNING (low_quality_level)` CheckQubitSpectroscopy" in call.opening
        assert "KeyError: 'fig'" in call.opening
        assert "read-only" in call.opening
        assert "owner-token" not in call.opening
        raw = ExecutionTriageDocument.get_collection().find_one(
            {"evaluation_id": response.evaluation_id}
        )
        assert "owner-token" not in str(raw)
        # Read-only: no bounded agent session and no execution lock.
        assert AgentSessionDocument.find({}).count() == 0
        assert ExecutionLockDocument.find({"locked": True}).count() == 0

        chat_doc = AgentChatSessionDocument.find_one(
            {"username": "owner", "session_id": doc.chat_session_id}
        ).run()
        assert chat_doc is not None
        assert chat_doc.title == "Diagnosis: bringup"
        assert chat_doc.context == {
            "kind": "execution_triage",
            "executionId": "ex-1",
            "chipId": CHIP,
            "evaluationId": response.evaluation_id,
        }

    @pytest.mark.asyncio
    async def test_a_qubit_scoped_diagnosis_reads_only_that_qubit(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat), qid="14")
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.qid == "14"
        assert doc.task_id is None
        assert doc.flagged_qids == ["14"]
        assert doc.flagged_task_ids == ["drag-14"]
        [call] = chat.calls
        assert "Scope: qubit `14` only" in call.opening
        assert "spec-12" not in call.opening

    @pytest.mark.asyncio
    async def test_a_task_scoped_diagnosis_of_a_clean_result_is_skipped(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(
            ExecutionTriageService(chat_runner=chat), qid="0", task_id="spec-0"
        )

        assert response.status == RunTriageStatus.SKIPPED_CLEAN
        assert response.qid == "0"
        assert response.task_id == "spec-0"
        assert chat.calls == []

    @pytest.mark.asyncio
    async def test_a_failed_chat_records_the_error_and_releases_the_scope(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat(error=RuntimeError("Agent runtime returned HTTP 502"))

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.FAILED
        assert doc.error == "RuntimeError: Agent runtime returned HTTP 502"
        assert doc.chat_session_id is not None
        assert doc.active_key is None

    @pytest.mark.asyncio
    async def test_a_user_who_may_not_edit_is_refused_before_any_record(self):
        _execution()
        _flagged_tasks()

        with pytest.raises(HTTPException) as refused:
            await ExecutionTriageService(chat_runner=FakeChat()).trigger(
                project_id="lab-a", execution_id="ex-1", username="viewer"
            )

        assert refused.value.status_code == 403
        assert ExecutionTriageDocument.find({}).count() == 0


class TestProvenanceAndMetrics:
    @pytest.mark.asyncio
    async def test_provenance_is_on_by_default_and_recorded(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert response.include_provenance is True
        assert _stored(response.evaluation_id).include_provenance is True
        [call] = chat.calls
        assert "- Provenance: on" in call.opening
        assert "includeProvenance: false" not in call.opening

    @pytest.mark.asyncio
    async def test_a_diagnosis_without_provenance_is_recorded_and_prompted(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(
            ExecutionTriageService(chat_runner=chat), include_provenance=False
        )
        await _settle()

        assert response.include_provenance is False
        assert _stored(response.evaluation_id).include_provenance is False
        [call] = chat.calls
        assert "- Provenance: off" in call.opening
        assert "`includeProvenance: false`" in call.opening

    @pytest.mark.asyncio
    async def test_a_skipped_diagnosis_records_no_provenance_choice(self):
        _execution(status="completed")
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0)

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat()), include_provenance=False
        )

        assert response.status == RunTriageStatus.SKIPPED_CLEAN
        assert response.include_provenance is None
        assert response.duration_ms is None
        assert response.usage is None

    @pytest.mark.asyncio
    async def test_a_completed_diagnosis_records_its_duration_and_usage(self):
        _execution()
        _flagged_tasks()
        usage = {
            "input_tokens": 12000,
            "output_tokens": 2400,
            "cache_read_tokens": 4000,
            "total_tokens": 18400,
            "cost_usd": 0.0815,
        }
        chat = FakeChat(usage=usage)

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.COMPLETED
        assert doc.duration_ms is not None
        assert doc.duration_ms >= 0
        assert doc.usage is not None
        assert doc.usage.model_dump() == {**usage, "cache_write_tokens": None}
        read = ExecutionTriageService().get("lab-a", response.evaluation_id)
        assert read.usage == doc.usage
        assert read.duration_ms == doc.duration_ms

    @pytest.mark.asyncio
    async def test_a_bare_answer_or_malformed_usage_records_no_usage(self):
        _execution()
        _flagged_tasks()

        bare = await _trigger(ExecutionTriageService(chat_runner=FakeChat()))
        await _settle()
        assert _stored(bare.evaluation_id).usage is None
        assert _stored(bare.evaluation_id).duration_ms is not None

        malformed = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(usage={"input_tokens": "many"})),
            qid="12",
        )
        await _settle()
        doc = _stored(malformed.evaluation_id)
        assert doc.status == RunTriageStatus.COMPLETED
        assert doc.usage is None

    @pytest.mark.asyncio
    async def test_a_failed_chat_records_how_long_it_ran(self):
        _execution()
        _flagged_tasks()
        chat = FakeChat(error=RuntimeError("Agent runtime returned HTTP 502"))

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.FAILED
        assert doc.duration_ms is not None
        assert doc.usage is None


TRIAGE_CONTEXT = {
    "execution": {"execution_id": "ex-1", "chip_id": CHIP},
    "flagged_qids": ["12", "14"],
    "qubits": [{"qid": "12", "provenance": {"status": "ok", "missing_parameters": ["t1"]}}],
}


def _traced_result(context: dict[str, Any] | None = TRIAGE_CONTEXT) -> TriageChatResult:
    return TriageChatResult(
        answer=ANSWER,
        usage={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40},
        tool_trace=[
            ExecutionTriageToolStep(
                tool="qdash_build_execution_triage_context",
                label="Build execution triage context",
                args={"executionId": "ex-1"},
                duration_ms=1200,
            ),
            ExecutionTriageToolStep(
                tool="qcal_evaluate",
                duration_ms=9000,
                figures=["/fig/spec-12.png"],
                evaluation=ExecutionTriageEvaluationSummary(
                    model="vllm/ising", task_id="spec-12", status="SUCCESS", success=True
                ),
            ),
        ],
        triage_context=context,
    )


class TestEvidenceBundle:
    @pytest.mark.asyncio
    async def test_a_completed_diagnosis_keeps_its_triage_context_and_tool_trace(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(result=_traced_result()))
        )
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.triage_context == TRIAGE_CONTEXT
        assert [step.tool for step in doc.tool_trace] == [
            "qdash_build_execution_triage_context",
            "qcal_evaluate",
        ]
        assert doc.tool_call_count == 2
        assert doc.has_evidence_bundle is True

        bundle = ExecutionTriageService().bundle("lab-a", response.evaluation_id)
        assert bundle.bundle_version == 1
        assert bundle.triage_context == TRIAGE_CONTEXT
        assert bundle.tool_trace == doc.tool_trace
        assert bundle.tool_trace[1].evaluation is not None
        assert bundle.tool_trace[1].evaluation.status == "SUCCESS"
        # The bundle carries the diagnosis itself, so it stands alone for post-analysis.
        assert (bundle.model, bundle.include_provenance, bundle.flagged_qids) == (
            doc.model,
            True,
            ["12", "14"],
        )
        assert bundle.summary == doc.summary
        assert bundle.usage is not None
        assert bundle.usage.input_tokens == 30

        read = ExecutionTriageService().get("lab-a", response.evaluation_id)
        assert (read.tool_call_count, read.has_evidence_bundle) == (2, True)
        assert "triage_context" not in read.model_dump()

    @pytest.mark.asyncio
    async def test_lists_read_diagnoses_without_their_bundle(self):
        _execution()
        _flagged_tasks()
        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(result=_traced_result()))
        )
        await _settle()

        page = MongoExecutionTriageRepository().list_page("lab-a")
        [item] = page.items
        assert not isinstance(item, ExecutionTriageDocument)
        assert item.evaluation_id == response.evaluation_id
        assert (item.tool_call_count, item.has_evidence_bundle) == (2, True)
        listed = ExecutionTriageService().list_page("lab-a").evaluations[0]
        assert listed.has_evidence_bundle is True
        assert "tool_trace" not in listed.model_dump()
        of_execution = ExecutionTriageService().for_execution("lab-a", "ex-1")
        assert of_execution.latest is not None
        assert of_execution.latest.tool_call_count == 2

    @pytest.mark.asyncio
    async def test_an_oversized_triage_context_is_not_stored(self):
        _execution()
        _flagged_tasks()
        huge = {"qubits": ["x" * (MAX_TRIAGE_CONTEXT_BYTES + 1)]}

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(result=_traced_result(huge)))
        )
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.triage_context is None
        assert len(doc.tool_trace) == 2
        assert doc.has_evidence_bundle is True

    @pytest.mark.asyncio
    async def test_a_bare_answer_records_no_bundle(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat()))
        await _settle()

        bundle = ExecutionTriageService().bundle("lab-a", response.evaluation_id)
        assert bundle.status == RunTriageStatus.COMPLETED
        assert (bundle.triage_context, bundle.tool_trace) == (None, [])
        assert (bundle.tool_call_count, bundle.has_evidence_bundle) == (None, False)

    @pytest.mark.asyncio
    async def test_an_alternate_runners_evidence_is_sanitized_before_it_is_stored(self):
        _execution()
        _flagged_tasks()
        leaky = TriageChatResult(
            answer=ANSWER,
            tool_trace=[
                ExecutionTriageToolStep(
                    tool="bash",
                    args={
                        "command": curl_command(f"{AUTH_HEADER}: Bearer owner-token", url="$QDASH")
                    },
                )
            ]
            * (MAX_TOOL_STEPS + 10),
            triage_context={
                "qubits": [{"auth": {"api_key": "k-1"}, "note": "used owner-token"}],
            },
            tool_call_count=MAX_TOOL_STEPS + 15,
        )

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat(result=leaky)))
        await _settle()

        doc = _stored(response.evaluation_id)
        stored = json.dumps(
            {
                "context": doc.triage_context,
                "trace": [step.model_dump() for step in doc.tool_trace],
            }
        )
        assert "owner-token" not in stored
        assert "k-1" not in stored
        assert len(doc.tool_trace) == MAX_TOOL_STEPS
        # The count is the turn's true number of calls, not the kept steps.
        assert doc.tool_call_count == MAX_TOOL_STEPS + 15

    @pytest.mark.asyncio
    async def test_a_multibyte_triage_context_over_the_byte_bound_is_not_stored(self):
        _execution()
        _flagged_tasks()
        # Fewer characters than the bound, more bytes than it.
        multibyte = {"note": "あ" * 70_000}

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(result=_traced_result(multibyte)))
        )
        await _settle()

        assert _stored(response.evaluation_id).triage_context is None

    def test_another_projects_bundle_is_not_found(self):
        with pytest.raises(HTTPException) as refused:
            ExecutionTriageService().bundle("lab-b", "etr_missing")
        assert refused.value.status_code == 404


class TestOneActivePerScope:
    @pytest.mark.asyncio
    async def test_a_second_diagnosis_of_the_same_scope_is_refused_while_active(self):
        _execution()
        _flagged_tasks()
        release = asyncio.Event()
        chat = FakeChat(release=release)
        service = ExecutionTriageService(chat_runner=chat)

        first = await _trigger(service)
        with pytest.raises(HTTPException) as refused:
            await _trigger(service)
        # Another scope of the same execution is not held by the first.
        scoped = await _trigger(service, qid="12")
        release.set()
        await _settle()

        assert refused.value.status_code == 409
        assert "already running" in str(refused.value.detail)
        assert first.evaluation_id in str(refused.value.detail)
        assert _stored(scoped.evaluation_id).status == RunTriageStatus.COMPLETED
        assert len(chat.calls) == 2

        again = await _trigger(service)
        await _settle()
        assert _stored(again.evaluation_id).status == RunTriageStatus.COMPLETED
        assert ExecutionTriageDocument.find({"qid": None, "task_id": None}).count() == 2

    @pytest.mark.asyncio
    async def test_a_stale_diagnosis_is_failed_and_frees_its_scope(self):
        _execution()
        _flagged_tasks()
        release = asyncio.Event()
        service = ExecutionTriageService(chat_runner=FakeChat(release=release))
        stuck = await _trigger(service)
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": stuck.evaluation_id},
            {"$set": {"requested_at": now() - TRIAGE_STALE_AFTER - timedelta(minutes=1)}},
        )

        listed = service.for_execution("lab-a", "ex-1")
        release.set()
        await _settle()

        assert listed.latest is not None
        assert listed.latest.status == RunTriageStatus.FAILED
        assert listed.latest.error is not None
        assert "did not finish" in listed.latest.error
        assert _stored(stuck.evaluation_id).active_key is None


def _settled(
    evaluation_id: str, minutes_ago: int, qid: str | None = None, task_id: str | None = None
) -> None:
    ExecutionTriageDocument(
        evaluation_id=evaluation_id,
        project_id="lab-a",
        execution_id="ex-1",
        chip_id=CHIP,
        status=RunTriageStatus.COMPLETED,
        triggered_by="owner",
        requested_at=now() - timedelta(minutes=minutes_ago),
        qid=qid,
        task_id=task_id,
    ).insert()


class TestReads:
    def test_latest_is_found_behind_many_newer_scoped_diagnoses(self):
        _execution()
        _settled("etr_whole", 600)
        for index in range(execution_triage_service.EXECUTION_TRIAGES_SHOWN + 5):
            _settled(f"etr_task_{index:03d}", index, qid="12", task_id=f"spec-{index}")

        result = ExecutionTriageService().for_execution("lab-a", "ex-1")

        assert len(result.evaluations) == execution_triage_service.EXECUTION_TRIAGES_SHOWN
        assert "etr_whole" not in [item.evaluation_id for item in result.evaluations]
        assert result.latest is not None
        assert result.latest.evaluation_id == "etr_whole"

    @pytest.mark.asyncio
    async def test_the_project_list_fails_stale_diagnoses_before_listing(self):
        _execution()
        _flagged_tasks()
        release = asyncio.Event()
        service = ExecutionTriageService(chat_runner=FakeChat(release=release))
        stuck = await _trigger(service)
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": stuck.evaluation_id},
            {"$set": {"requested_at": now() - timedelta(hours=7)}},
        )

        page = service.list_page("lab-a", triage_status=RunTriageStatus.FAILED)
        active = service.list_page("lab-a", triage_status=RunTriageStatus.PENDING)
        release.set()
        await _settle()

        [listed] = page.evaluations
        assert listed.evaluation_id == stuck.evaluation_id
        assert listed.error is not None
        assert "did not finish" in listed.error
        assert active.total == 0
        assert _stored(stuck.evaluation_id).active_key is None

    @pytest.mark.asyncio
    async def test_latest_is_the_newest_whole_execution_diagnosis(self):
        _execution()
        _flagged_tasks()
        service = ExecutionTriageService(chat_runner=FakeChat())
        whole = await _trigger(service)
        await _settle()
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": whole.evaluation_id},
            {"$set": {"requested_at": now() - timedelta(minutes=1)}},
        )
        scoped = await _trigger(service, qid="14")
        await _settle()

        result = service.for_execution("lab-a", "ex-1")

        assert result.latest is not None
        assert result.latest.evaluation_id == whole.evaluation_id
        assert [item.evaluation_id for item in result.evaluations] == [
            scoped.evaluation_id,
            whole.evaluation_id,
        ]
        with pytest.raises(HTTPException) as missing:
            service.for_execution("lab-a", "ex-9")
        assert missing.value.status_code == 404

    @pytest.mark.asyncio
    async def test_the_project_list_filters_and_pages_newest_first(self):
        _execution()
        _flagged_tasks()
        _execution("ex-2", status="completed")
        _task("ok-0", "CheckRabi", "0", 0, execution_id="ex-2")
        service = ExecutionTriageService(chat_runner=FakeChat())
        flagged = await _trigger(service)
        await _settle()
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": flagged.evaluation_id},
            {"$set": {"requested_at": now() - timedelta(minutes=1)}},
        )
        clean = await service.trigger(project_id="lab-a", execution_id="ex-2", username="owner")

        everything = service.list_page("lab-a")
        first_page = service.list_page("lab-a", limit=1)
        skipped = service.list_page("lab-a", triage_status=RunTriageStatus.SKIPPED_CLEAN)
        of_execution = service.list_page("lab-a", execution_id="ex-1")
        other_chip = service.list_page("lab-a", chip_id="16Qv1")
        other_project = service.list_page("lab-b")

        assert [item.evaluation_id for item in everything.evaluations] == [
            clean.evaluation_id,
            flagged.evaluation_id,
        ]
        assert everything.total == 2
        assert everything.has_more is False
        assert first_page.has_more is True
        assert [item.evaluation_id for item in skipped.evaluations] == [clean.evaluation_id]
        assert [item.evaluation_id for item in of_execution.evaluations] == [flagged.evaluation_id]
        assert other_chip.total == 0
        assert other_project.total == 0


CLAUDE = ModelConfig(provider="anthropic", name="claude-opus-5-5", reasoning_effort="high")
GPT = ModelConfig(provider="openai", name="gpt-6", reasoning_effort="medium")


def _with_chat_models(monkeypatch, *models: ModelConfig) -> None:
    config = AgentConfig(enabled=True, chat_models=list(models))
    monkeypatch.setattr(execution_triage_service, "load_agent_config", lambda: config)


def _runtime_has(monkeypatch, available: set[tuple[str, str]] | Exception) -> list[int]:
    """Make the runtime report ``available`` (or raise it); the list counts the calls."""
    from qdash.api.services.agent import pi_chat

    calls: list[int] = []

    async def available_chat_models() -> set[tuple[str, str]]:
        calls.append(1)
        if isinstance(available, Exception):
            raise available
        return available

    monkeypatch.setattr(pi_chat, "available_chat_models", available_chat_models)
    return calls


class TestModelSelection:
    @pytest.mark.asyncio
    async def test_an_explicit_model_and_thinking_are_recorded_and_run(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE, GPT)
        asked = _runtime_has(monkeypatch, set())
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(
            ExecutionTriageService(chat_runner=chat),
            chat_model=ChatModelSelection(provider="openai", name="gpt-6"),
            thinking="low",
        )
        await _settle()

        assert response.model == "openai/gpt-6"
        assert response.thinking == "low"
        doc = _stored(response.evaluation_id)
        assert doc.model == "openai/gpt-6"
        assert doc.thinking == "low"
        [call] = chat.calls
        assert call.model == GPT
        assert call.thinking == "low"
        # An explicit choice is never switched, so the runtime is not asked.
        assert asked == []

    @pytest.mark.asyncio
    async def test_an_unconfigured_model_is_refused_before_any_record(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE)
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        with pytest.raises(HTTPException) as refused:
            await _trigger(
                ExecutionTriageService(chat_runner=chat),
                chat_model=ChatModelSelection(provider="openai", name="gpt-6"),
            )

        assert refused.value.status_code == 400
        assert "openai/gpt-6" in str(refused.value.detail)
        assert ExecutionTriageDocument.find({}).count() == 0
        assert chat.calls == []

    @pytest.mark.asyncio
    async def test_without_a_model_the_first_available_one_runs(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE, GPT)
        _runtime_has(monkeypatch, {("openai", "gpt-6")})
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert _stored(response.evaluation_id).model == "openai/gpt-6"
        assert _stored(response.evaluation_id).thinking is None
        [call] = chat.calls
        assert call.model == GPT
        assert call.thinking is None

    @pytest.mark.asyncio
    async def test_without_any_available_model_it_is_unavailable(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE, GPT)
        _runtime_has(monkeypatch, set())
        _execution()
        _flagged_tasks()

        with pytest.raises(HTTPException) as refused:
            await _trigger(ExecutionTriageService(chat_runner=FakeChat()))

        assert refused.value.status_code == 503
        assert "No chat model is available" in str(refused.value.detail)
        assert ExecutionTriageDocument.find({}).count() == 0

    @pytest.mark.asyncio
    async def test_an_unreachable_runtime_falls_back_to_the_first_model(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE, GPT)
        _runtime_has(monkeypatch, ConnectionError("runtime down"))
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert _stored(response.evaluation_id).model == "anthropic/claude-opus-5-5"
        assert chat.calls[0].model == CLAUDE

    @pytest.mark.asyncio
    async def test_a_skipped_diagnosis_records_no_model(self, monkeypatch):
        _with_chat_models(monkeypatch, CLAUDE)
        _execution(status="completed")
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0)

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat()),
            chat_model=ChatModelSelection(provider="anthropic", name="claude-opus-5-5"),
            thinking="high",
        )

        assert response.status == RunTriageStatus.SKIPPED_CLEAN
        assert response.model is None
        assert response.thinking is None


GEMINI_EVAL = ModelConfig(provider="google", name="gemini-4-pro")
BEDROCK_EVAL = ModelConfig(provider="bedrock", name="anthropic.claude-sonnet-5-5")


def _with_evaluation_models(monkeypatch, *models: ModelConfig) -> None:
    """Configure CLAUDE as the chat model and ``models`` as the evaluation models."""
    from qdash.api.services.agent.evaluation import models as evaluation_models

    config = AgentConfig(enabled=True, chat_models=[CLAUDE], evaluation_models=list(models))
    monkeypatch.setattr(execution_triage_service, "load_agent_config", lambda: config)
    monkeypatch.setattr(evaluation_models, "load_agent_config", lambda: config)


def _runtime_has_evaluators(
    monkeypatch, available: set[tuple[str, str]] | Exception | None
) -> list[int]:
    """Make the runtime report ``available`` evaluators (or raise it); counts the calls."""
    from qdash.api.services.agent import pi_chat

    calls: list[int] = []

    async def available_evaluation_models() -> set[tuple[str, str]] | None:
        calls.append(1)
        if isinstance(available, Exception):
            raise available
        return available

    monkeypatch.setattr(pi_chat, "available_evaluation_models", available_evaluation_models)
    return calls


class TestEvaluationModelSelection:
    @pytest.mark.asyncio
    async def test_an_explicit_evaluation_model_is_recorded_and_prompted(self, monkeypatch):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL, BEDROCK_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        asked = _runtime_has_evaluators(monkeypatch, set())
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(
            ExecutionTriageService(chat_runner=chat),
            evaluation_model=ChatModelSelection(
                provider="bedrock", name="anthropic.claude-sonnet-5-5"
            ),
        )
        await _settle()

        assert response.evaluation_model == "bedrock/anthropic.claude-sonnet-5-5"
        assert _stored(response.evaluation_id).evaluation_model == (
            "bedrock/anthropic.claude-sonnet-5-5"
        )
        [call] = chat.calls
        # The runtime names Bedrock models by its own provider id.
        assert (
            'Pass model: "amazon-bedrock/anthropic.claude-sonnet-5-5" to qcal_evaluate.'
            in call.opening
        )
        # An explicit choice is never switched, so the runtime is not asked.
        assert asked == []

    @pytest.mark.asyncio
    async def test_an_unconfigured_evaluation_model_is_refused_before_any_record(self, monkeypatch):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        with pytest.raises(HTTPException) as refused:
            await _trigger(
                ExecutionTriageService(chat_runner=chat),
                evaluation_model=ChatModelSelection(provider="openai", name="gpt-6"),
            )

        assert refused.value.status_code == 400
        assert "openai/gpt-6" in str(refused.value.detail)
        assert ExecutionTriageDocument.find({}).count() == 0
        assert chat.calls == []

    @pytest.mark.asyncio
    async def test_without_one_the_first_available_evaluation_model_is_used(self, monkeypatch):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL, BEDROCK_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        _runtime_has_evaluators(monkeypatch, {("bedrock", "anthropic.claude-sonnet-5-5")})
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert _stored(response.evaluation_id).evaluation_model == (
            "bedrock/anthropic.claude-sonnet-5-5"
        )
        assert "amazon-bedrock/anthropic.claude-sonnet-5-5" in chat.calls[0].opening

    @pytest.mark.asyncio
    async def test_no_available_evaluation_model_still_diagnoses(self, monkeypatch):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        _runtime_has_evaluators(monkeypatch, set())
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert response.status == RunTriageStatus.PENDING
        assert _stored(response.evaluation_id).evaluation_model is None
        assert _stored(response.evaluation_id).status == RunTriageStatus.COMPLETED
        assert "Pass model:" not in chat.calls[0].opening

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unknown", [None, ConnectionError("runtime down")])
    async def test_unknown_availability_falls_back_to_the_first_evaluation_model(
        self, monkeypatch, unknown
    ):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL, BEDROCK_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        _runtime_has_evaluators(monkeypatch, unknown)
        _execution()
        _flagged_tasks()
        chat = FakeChat()

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        assert _stored(response.evaluation_id).evaluation_model == "google/gemini-4-pro"
        assert 'Pass model: "google/gemini-4-pro" to qcal_evaluate.' in chat.calls[0].opening

    @pytest.mark.asyncio
    async def test_no_configured_evaluation_model_asks_nothing(self, monkeypatch):
        _with_evaluation_models(monkeypatch)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        asked = _runtime_has_evaluators(monkeypatch, {("google", "gemini-4-pro")})
        _execution()
        _flagged_tasks()

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat()))
        await _settle()

        assert _stored(response.evaluation_id).evaluation_model is None
        assert asked == []

    @pytest.mark.asyncio
    async def test_a_skipped_diagnosis_records_no_evaluation_model(self, monkeypatch):
        _with_evaluation_models(monkeypatch, GEMINI_EVAL)
        _runtime_has(monkeypatch, {("anthropic", "claude-opus-5-5")})
        _execution(status="completed")
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0)

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat()),
            evaluation_model=ChatModelSelection(provider="google", name="gemini-4-pro"),
        )

        assert response.status == RunTriageStatus.SKIPPED_CLEAN
        assert response.evaluation_model is None


REPORT = (
    "Let me gather the execution tree first.\n\n"
    "## Triage Summary\n\n"
    "| Qubit | Classification | Evidence | Next step |\n"
    "| --- | --- | --- | --- |\n"
    "| 12 | NEEDS_HUMAN | chevron-12 | Check the control line |\n"
    "| 14 | CODE_BUG | drag-14 | Fix the figure key |\n\n"
    "## Detailed Findings\n\n"
    "### Qubit 12\n\n"
    "- **What failed and why**: chevron-12 failed after the borderline spec-12; its MUX "
    "sibling spec-0 responds normally.\n"
    "- **What the figures show**: only a vertical bare resonator, no punch-out.\n\n"
    "### Qubit 14\n\n"
    "- **What failed and why**: drag-14 raised KeyError: 'fig'. Not spec-12x or xspec-12.\n"
)


class TestReport:
    def test_the_report_keeps_the_summary_and_its_detailed_findings(self):
        from qdash.api.services.execution_triage_report import execution_triage_summary

        report = execution_triage_summary(REPORT)

        assert report.startswith("## Triage Summary")
        assert "## Detailed Findings" in report
        assert "### Qubit 14" in report
        assert "only a vertical bare resonator" in report
        assert "Let me gather" not in report

    def test_findings_before_the_summary_are_kept_too(self):
        from qdash.api.services.execution_triage_report import execution_triage_summary

        answer = "notes\n## Detailed Findings\n\nwhy\n\n## Triage Summary\n\n| table |"
        assert execution_triage_summary(answer) == (
            "## Detailed Findings\n\nwhy\n\n## Triage Summary\n\n| table |"
        )
        assert execution_triage_summary("No headings at all.") == "No headings at all."

    def test_a_long_report_is_clipped_far_later_than_a_run_triage(self):
        from qdash.api.services.execution_triage_report import (
            REPORT_LIMIT,
            execution_triage_summary,
        )

        long_report = "## Triage Summary\n\n" + "x" * (REPORT_LIMIT + 100)
        clipped = execution_triage_summary(long_report)

        assert REPORT_LIMIT == 16_000
        assert clipped.endswith("[... clipped]")
        assert len(clipped) < REPORT_LIMIT + 20

    @pytest.mark.parametrize(
        ("answer", "expected"),
        [
            ("[spec](\u200c/task-results/spec-12)", "[spec](/task-results/spec-12)"),
            ("![fig](\ufeff/fig/a.png\u200b)", "![fig](/fig/a.png)"),
            ("[doc](<\u2060/a b>)", "[doc](</a b>)"),
            ("[web](https://qdash.example/\u202ex)", "[web](https://qdash.example/x)"),
            ("[ref]: \u00ad/task-results/a", "[ref]: /task-results/a"),
            ("[nested](/a(\u200cb))", "[nested](/a(b))"),
            ('[x]( \u200c/x "title\u200c")', '[x]( /x "title\u200c")'),
            ("[x](/a(b(c\u200c)))", "[x](/a(b(c)))"),
            ('[x]: </a b\u200c> "title\u200c"', '[x]: </a b> "title\u200c"'),
            ("[x]:\n  \u200c/a", "[x]:\n  /a"),
            ("[x]: /a\n[y]: \u200c/b", "[x]: /a\n[y]: /b"),
            ("[x](\n\u200c/a\n'title\u200c')", "[x](\n/a\n'title\u200c')"),
            ("\\\\[x](\u200c/a)", "\\\\[x](/a)"),
            ("[a `]` b](\u200c/a)", "[a `]` b](/a)"),
            ("para\n    [x](\u200c/a)", "para\n    [x](/a)"),
            ("    ```\n[x](\u200c/a)", "    ```\n[x](/a)"),
            ("```\ncode\n```\n    [x](\u200c/a)", "```\ncode\n```\n    [x](\u200c/a)"),
            (
                "- ```\n  [code](\u200c/a)\n  ```\n\n[real](\u200c/b)",
                "- ```\n  [code](\u200c/a)\n  ```\n\n[real](/b)",
            ),
            (
                "> ```\n> [code](\u200c/a)\n\n[real](\u200c/b)",
                "> ```\n> [code](\u200c/a)\n\n[real](/b)",
            ),
            (
                "1. ~~~\n   [code](\u200c/a)\n\n   [code](\u200c/b)\n[real](\u200c/c)",
                "1. ~~~\n   [code](\u200c/a)\n\n   [code](\u200c/b)\n[real](/c)",
            ),
            ("```\n[code](\u200c/a)\n> ```\n[code](\u200c/b)", None),
            (
                "- item\n\n  ```\n  [code](\u200c/a)\n\n[real](\u200c/b)",
                "- item\n\n  ```\n  [code](\u200c/a)\n\n[real](/b)",
            ),
            (
                "- > ```\n  > [code](\u200c/a)\n  > ```\n\n[real](\u200c/b)",
                "- > ```\n  > [code](\u200c/a)\n  > ```\n\n[real](/b)",
            ),
            (
                "> - ```\n>   [code](\u200c/a)\n> [real](\u200c/b)",
                "> - ```\n>   [code](\u200c/a)\n> [real](/b)",
            ),
            ("- item\nlazy\n\n  ```\n  [code](\u200c/a)\n  ```", None),
            (
                "- a\n- ```\n  [code](\u200c/a)\n- [real](\u200c/b)",
                "- a\n- ```\n  [code](\u200c/a)\n- [real](/b)",
            ),
            ("* * *\n    [code](\u200c/a)", None),
            ("-     ```\n[real](\u200c/a)", "-     ```\n[real](/a)"),
            ('[ref]: /a\n  "title [literal](\u200c/b)"', None),
            ("[ref]: /a\n  'title'\n[real](\u200c/b)", "[ref]: /a\n  'title'\n[real](/b)"),
            ("[ref]: \u200c/a\n(title)", "[ref]: /a\n(title)"),
        ],
    )
    def test_link_destinations_lose_invisible_format_characters(self, answer, expected):
        from qdash.api.services.markdown_link_destinations import sanitize_link_destinations

        # None marks Markdown whose invisible characters all sit in code or titles.
        assert sanitize_link_destinations(answer) == (answer if expected is None else expected)

    def test_code_and_prose_keep_invisible_format_characters(self):
        from qdash.api.services.markdown_link_destinations import sanitize_link_destinations

        untouched = [
            "Q12\u200c is pinned at the window edge.",
            "Use `[spec](\u200c/task-results/a)` or ``[x](\u200c/b)``.",
            "```markdown\n[spec](\u200c/task-results/a)\n```",
            "~~~\n[spec](\u200c/task-results/a)\n~~~",
            '[spec](/task-results/a "Q12\u200c")',
            "    [x](\u200c/a)",
            "para\n\n    [x](\u200c/a)\n\n    [y](\u200c/b)",
            "# Heading\n    [x](\u200c/a)",
            "    ```\n    [x](\u200c/a)",
            "\t~~~\n\t[x](\u200c/a)",
            "\\[x](\u200c/a)",
            "\\\\\\[x](\u200c/a)",
            "[x]\\(\u200c/a)",
            "[x] (\u200c/a)",
            "[x](\u200c/a b c)",
            "[x]: \u200c/a trailing",
            "text\n[x]: \u200c/a",
            "`` [x](\u200c/a) ``",
            "> ```\n> [x](\u200c/a)\n> ```",
        ]
        for markdown in untouched:
            assert sanitize_link_destinations(markdown) == markdown

        mixed = "```\n[a](\u200c/x)\n```\n\n[b](\u200c/y) `[c](\u200c/z)`"
        assert sanitize_link_destinations(mixed) == (
            "```\n[a](\u200c/x)\n```\n\n[b](/y) `[c](\u200c/z)`"
        )

    @pytest.mark.asyncio
    async def test_the_stored_report_and_bundle_keep_clean_link_destinations(self):
        _execution()
        _flagged_tasks()
        answer = (
            "## Triage Summary\n\n"
            "The [mapping](\u200c/task-results/spec-12) failed after its "
            "[upstream resonator](\u200c/task-results/chevron-12) scan.\n\n"
            "```text\n[raw](\u200c/task-results/drag-14)\n```"
        )

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat(answer=answer)))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.summary == (
            "## Triage Summary\n\n"
            "The [mapping](/task-results/spec-12) failed after its "
            "[upstream resonator](/task-results/chevron-12) scan.\n\n"
            "```text\n[raw](\u200c/task-results/drag-14)\n```"
        )
        bundle = ExecutionTriageService().bundle("lab-a", response.evaluation_id)
        assert bundle.summary == doc.summary

    @pytest.mark.asyncio
    async def test_the_completed_diagnosis_cites_tasks_with_their_figures(self):
        _execution()
        _task(
            "spec-12",
            "CheckQubitSpectroscopy",
            "12",
            0,
            warnings=[TaskWarning(code="low_quality_level", message="f01_quality_level=1")],
            figure_path=["/fig/spec-12.png"],
        )
        _task(
            "chevron-12",
            "CheckAdaptiveChevron",
            "12",
            2,
            status="failed",
            stack_trace=VALIDATION_TRACE,
            figure_path=["/fig/chevron-12.png", "/fig/chevron-12-b.png"],
        )
        _task("drag-14", "CreateDRAGPIPulse", "14", 1, status="failed", stack_trace=KEY_ERROR_TRACE)
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0, figure_path=["/fig/spec-0.png"])
        _task("other-ex", "CheckRabi", "12", 3, execution_id="ex-2")

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat(answer=REPORT)))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.summary is not None
        assert doc.summary.startswith("## Triage Summary")
        assert "## Detailed Findings" in doc.summary
        # Cited in the order the report first names them, then flagged ones it did not cite.
        assert [task.task_id for task in doc.evidence_tasks] == [
            "chevron-12",
            "drag-14",
            "spec-12",
            "spec-0",
        ]
        chevron = doc.evidence_tasks[0]
        assert chevron.task_name == "CheckAdaptiveChevron"
        assert chevron.qid == "12"
        assert chevron.status == "failed"
        assert chevron.figure_path == ["/fig/chevron-12.png", "/fig/chevron-12-b.png"]
        assert doc.evidence_tasks[3].figure_path == ["/fig/spec-0.png"]

    @pytest.mark.asyncio
    async def test_flagged_tasks_are_evidence_even_when_the_report_cites_none(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(
            ExecutionTriageService(chat_runner=FakeChat(answer="## Triage Summary\n\nnone"))
        )
        await _settle()

        assert [task.task_id for task in _stored(response.evaluation_id).evidence_tasks] == [
            "spec-12",
            "chevron-12",
            "drag-14",
        ]

    def test_evidence_is_capped(self):
        from qdash.api.services.execution_triage_report import MAX_EVIDENCE_TASKS, evidence_tasks

        _execution()
        for index in range(MAX_EVIDENCE_TASKS + 3):
            _task(f"t-{index}", "CheckRabi", str(index), index)
        doc = ExecutionTriageDocument(
            evaluation_id="etr_cap",
            project_id="lab-a",
            execution_id="ex-1",
            chip_id=CHIP,
            triggered_by="owner",
            requested_at=now(),
        )

        cited = " ".join(f"t-{index}" for index in reversed(range(MAX_EVIDENCE_TASKS + 3)))
        tasks = evidence_tasks(doc, cited)

        assert len(tasks) == MAX_EVIDENCE_TASKS
        assert tasks[0].task_id == f"t-{MAX_EVIDENCE_TASKS + 2}"


# One submitted finding, as qdash_submit_triage_report forwards it.
SUBMITTED_REPORT = {
    "schema_version": 1,
    "findings": [
        {
            "subject": {"kind": "qubit", "id": "14"},
            "cause": "software",
            "status": "needs_human",
            "confidence": "high",
            "primary_task_id": "drag-14",
            "summary": "CreateDRAGPIPulse raised KeyError: 'fig'.",
            "evidence": "Traceback in the task result.",
            "next_step": "Fix the figure key.",
        }
    ],
}


class TestSummaryWithFindings:
    @pytest.mark.asyncio
    async def test_plain_prose_without_the_summary_heading_is_kept_as_written(self):
        _execution()
        _flagged_tasks()
        prose = (
            "Qubit 14 fails in CreateDRAGPIPulse with KeyError: 'fig'.\n\n"
            "Also worth noting: the Q12 spectroscopy peak drifts 3 MHz between runs."
        )
        chat = FakeChat(result=TriageChatResult(answer=prose, triage_report=SUBMITTED_REPORT))

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.summary == prose
        assert doc.report is not None
        assert [f.subject.id for f in doc.report.findings] == ["14"]

    @pytest.mark.parametrize("blank", ["", "  \n\t "])
    @pytest.mark.asyncio
    async def test_a_blank_answer_is_rendered_from_the_findings(self, blank):
        _execution()
        _flagged_tasks()
        chat = FakeChat(result=TriageChatResult(answer=blank, triage_report=SUBMITTED_REPORT))

        response = await _trigger(ExecutionTriageService(chat_runner=chat))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.summary is not None
        assert doc.summary.startswith("## Triage Summary")
        assert "| 14 | software | needs_human | high |" in doc.summary
        assert "### Qubit 14" in doc.summary

    @pytest.mark.asyncio
    async def test_a_blank_answer_without_findings_stays_blank(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(ExecutionTriageService(chat_runner=FakeChat(answer="")))
        await _settle()

        assert _stored(response.evaluation_id).summary == ""


class TestGetOne:
    @pytest.mark.asyncio
    async def test_one_diagnosis_is_found_in_its_project_only(self):
        _execution()
        _flagged_tasks()
        service = ExecutionTriageService(chat_runner=FakeChat())
        started = await _trigger(service)
        await _settle()

        found = service.get("lab-a", started.evaluation_id)

        assert found.evaluation_id == started.evaluation_id
        assert found.status == RunTriageStatus.COMPLETED
        for project_id, evaluation_id in (("lab-b", started.evaluation_id), ("lab-a", "etr_x")):
            with pytest.raises(HTTPException) as missing:
                service.get(project_id, evaluation_id)
            assert missing.value.status_code == 404

    @pytest.mark.asyncio
    async def test_a_stale_diagnosis_is_failed_when_read(self):
        _execution()
        _flagged_tasks()
        release = asyncio.Event()
        service = ExecutionTriageService(chat_runner=FakeChat(release=release))
        started = await _trigger(service)
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": started.evaluation_id},
            {"$set": {"requested_at": now() - TRIAGE_STALE_AFTER - timedelta(minutes=1)}},
        )

        found = service.get("lab-a", started.evaluation_id)
        release.set()
        await _settle()

        assert found.status == RunTriageStatus.FAILED
        assert found.error is not None
