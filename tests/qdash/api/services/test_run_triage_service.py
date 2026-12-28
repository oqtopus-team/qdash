"""Post-run triage: claimed once, gated before any model call, and bounded by its mode."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.agent.config import AgentConfig
from qdash.api.services.agent.session.service import AgentSessionService
from qdash.api.services.agent.triage import chat as run_triage_chat
from qdash.api.services.agent.triage import run_service as run_triage_service
from qdash.api.services.agent.triage.chat import TriageChatResult
from qdash.api.services.agent.triage.run_service import (
    TRIAGE_STALE_AFTER,
    RunTriageService,
    TriageChat,
    retry_budget,
    triage_summary,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.calibration_session import CalibrationSessionStatus
from qdash.datamodel.run import RunAdmission, RunDispatchStatus, RunFlowEndState, RunKind
from qdash.datamodel.run_triage import (
    RunTriageConfig,
    RunTriageMode,
    RunTriageState,
    RunTriageStatus,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.calibration.agent_session import AgentSessionDocument
from qdash.dbmodel.calibration.calibration_session import CalibrationSessionDocument
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument
from qdash.plugin_sdk import TaskWarning
from tests.qdash.api.routers.test_calibration_sessions import CHIP, lab  # noqa: F401 - fixture
from tests.qdash.api.services.test_run_triage_gate import KEY_ERROR_TRACE, VALIDATION_TRACE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

pytestmark = pytest.mark.usefixtures("lab")

SESSION = "cs-triage"
ANSWER = (
    "Q12 was pinned at the window edge.\n\n"
    "## Triage Summary\n\n"
    "| Qubit | Classification | Evidence | Next step |\n"
    "| --- | --- | --- | --- |\n"
    "| 12 | REANALYZED | spec-12 | Confirm on hardware |\n"
    "| 14 | CODE_BUG | drag-14 | Fix CreateDRAGPIPulse |"
)


class FakePrefect:
    def __init__(self, states: dict[str, str] | None = None) -> None:
        self.states = states or {}

    def __call__(self, flow_run_ids: Sequence[str]) -> Mapping[str, str | None]:
        return {fid: self.states[fid] for fid in flow_run_ids if fid in self.states}


class FakeChat:
    def __init__(
        self,
        answer: str = ANSWER,
        error: Exception | None = None,
        report: dict[str, Any] | None = None,
    ) -> None:
        self.answer = answer
        self.error = error
        # With a report, the runner answers as the runtime does after a submitted report.
        self.report = report
        self.calls: list[TriageChat] = []

    async def __call__(self, chat: TriageChat) -> str | TriageChatResult:
        self.calls.append(chat)
        if self.error is not None:
            raise self.error
        if self.report is not None:
            return TriageChatResult(answer=self.answer, triage_report=self.report)
        return self.answer


@pytest.fixture(autouse=True)
def agent_enabled(monkeypatch):
    enabled = lambda: AgentConfig(enabled=True)  # noqa: E731
    monkeypatch.setattr(run_triage_service, "load_agent_config", enabled)
    monkeypatch.setattr(run_triage_chat, "load_agent_config", enabled)


def _session(created_by: str = "owner") -> None:
    CalibrationSessionDocument(
        calibration_session_id=SESSION,
        project_id="lab-a",
        chip_id=CHIP,
        objective="Bring up lobster",
        created_by=created_by,
        status=CalibrationSessionStatus.OPEN,
    ).insert()


def _run(
    run_id: str = "cpr-1",
    *,
    mode: RunTriageMode = RunTriageMode.TRIAGE_ONLY,
    requested_by: str = "owner",
    flow_run_id: str = "fr-1",
    triage_status: RunTriageStatus = RunTriageStatus.PENDING,
) -> RunDocument:
    run = RunDocument(
        run_id=run_id,
        project_id="lab-a",
        calibration_session_id=SESSION,
        chip_id=CHIP,
        run_kind=RunKind.WORKFLOW,
        run_name="bringup",
        idempotency_key=f"key-{run_id}",
        request_hash="hash",
        requested_by=requested_by,
        status=RunDispatchStatus.DISPATCHED,
        dispatch_token="token",
        admission=RunAdmission.ADMITTED,
        flow_run_id=flow_run_id,
        triage=RunTriageState(
            config=RunTriageConfig(enabled=True, mode=mode),
            status=triage_status,
            triggered_by=requested_by,
        ),
    )
    run.insert()
    return run


def _execution(run_id: str, execution_id: str = "ex-1") -> None:
    ExecutionHistoryDocument(
        project_id="lab-a",
        username="owner",
        name="bringup",
        execution_id=execution_id,
        calib_data_path="/tmp",
        note={"calibration_run_id": run_id},
        status="failed",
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
    outputs: dict[str, Any] | None = None,
    message: str = "",
    stack_trace: str = "",
    execution_id: str = "ex-1",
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
        output_parameters=outputs or {},
        warnings=warnings or [],
        output_parameter_names=list(outputs or {}),
        note={},
        figure_path=[],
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


def _lobster_tasks() -> None:
    """Q12's warned spectroscopy and failed Chevron, Q14's code bug, and clean Q0."""
    _task(
        "spec-12",
        "CheckQubitSpectroscopy",
        "12",
        0,
        warnings=[
            TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)"),
            TaskWarning(
                code="frequency_near_window_edge",
                message=(
                    "coarse_qubit_frequency=6.5 GHz is 0.0 MHz from the window [6.5, 7.2] GHz"
                ),
            ),
        ],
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
    _task(
        "spec-0",
        "CheckQubitSpectroscopy",
        "0",
        0,
        outputs={"coarse_qubit_frequency": {"value": 6.85}, "f01_quality_level": {"value": 4}},
    )


def _triage(run_id: str = "cpr-1") -> RunTriageState:
    run = RunDocument.find_one({"run_id": run_id}).run()
    assert run is not None
    assert run.triage is not None
    return run.triage


async def _sweep(service: RunTriageService) -> int:
    started = await service.sweep()
    await asyncio.gather(*list(run_triage_service._RUNNING))
    return started


def _service(chat: FakeChat, prefect: FakePrefect) -> RunTriageService:
    return RunTriageService(
        chat_runner=chat, agent_sessions=AgentSessionService, read_flow_states=prefect
    )


class TestClaim:
    def test_a_pending_triage_is_claimed_once(self):
        _run()

        first = RunTriageService.claim("cpr-1")
        second = RunTriageService.claim("cpr-1")

        assert first is not None
        assert first.triage is not None
        assert first.triage.status == RunTriageStatus.EVALUATING_GATE
        assert first.triage.started_at is not None
        assert first.triage.attempt_id is not None
        assert second is None

    @pytest.mark.asyncio
    async def test_concurrent_sweeps_start_one_triage(self):
        _session()
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()
        prefect = FakePrefect({"fr-1": "COMPLETED"})

        started = await asyncio.gather(
            _service(chat, prefect).sweep(), _service(chat, prefect).sweep()
        )
        await asyncio.gather(*list(run_triage_service._RUNNING))

        assert sorted(started) == [0, 1]
        assert len(chat.calls) == 1

    @pytest.mark.asyncio
    async def test_a_flow_run_still_running_is_left_pending(self):
        _run()
        chat = FakeChat()

        assert await _sweep(_service(chat, FakePrefect({"fr-1": "RUNNING"}))) == 0

        assert _triage().status == RunTriageStatus.PENDING
        assert chat.calls == []


class TestSkipped:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["CANCELLED", "CRASHED"])
    async def test_a_stopped_run_is_skipped_without_the_gate(self, state):
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": state})))

        triage = _triage()
        assert triage.status == RunTriageStatus.SKIPPED_CLEAN
        assert triage.flagged_count == 0
        assert triage.summary == f"Not triaged: the flow run ended {state.lower()}."
        assert chat.calls == []

    @pytest.mark.asyncio
    async def test_a_clean_run_makes_no_model_call(self):
        _run()
        _execution("cpr-1")
        _task(
            "spec-0",
            "CheckQubitSpectroscopy",
            "0",
            0,
            outputs={"f01_quality_level": {"value": 4}},
        )
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "FAILED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.SKIPPED_CLEAN
        assert triage.completed_at is not None
        assert chat.calls == []
        assert AgentChatSessionDocument.find({}).count() == 0


class TestTriageOnly:
    @pytest.mark.asyncio
    async def test_flagged_run_is_triaged_in_a_chat_without_an_agent_session(self):
        _session()
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.COMPLETED
        assert triage.flagged_qids == ["12", "14"]
        assert triage.flagged_task_ids == ["spec-12", "chevron-12", "drag-14"]
        assert triage.flagged_count == 3
        assert triage.agent_session_id is None
        assert triage.summary is not None
        assert triage.summary.startswith("## Triage Summary")
        assert AgentSessionDocument.find({}).count() == 0

        [call] = chat.calls
        assert call.username == "owner"
        assert call.session_id == triage.chat_session_id
        assert call.access_token == "owner-token"  # noqa: S105 - the lab fixture's token
        assert "spec-12" in call.opening
        assert "`TASK_WARNING (low_quality_level)` CheckQubitSpectroscopy" in call.opening
        assert "f01_quality_level=1 (<= 2)" in call.opening
        assert "KeyError: 'fig'" in call.opening
        assert "read-only" in call.opening
        # The opening names the execution of each flag, which the context tool reads.
        assert "- Executions with flags: `ex-1`" in call.opening
        assert "(task ID `spec-12`, execution `ex-1`)" in call.opening
        assert "qdash_build_execution_triage_context" in call.opening
        # The token is used for the turn only: never in the prompt or on the run.
        assert "owner-token" not in call.opening
        raw = RunDocument.get_collection().find_one({"run_id": "cpr-1"})
        assert "owner-token" not in str(raw)

        chat_doc = AgentChatSessionDocument.find_one(
            {"username": "owner", "session_id": triage.chat_session_id}
        ).run()
        assert chat_doc is not None
        assert chat_doc.title == "Triage: bringup"
        assert chat_doc.context == {"kind": "run_triage", "runId": "cpr-1", "chipId": CHIP}

    @pytest.mark.asyncio
    async def test_a_failed_chat_records_the_error(self):
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat(error=RuntimeError("Agent runtime returned HTTP 502"))

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == "RuntimeError: Agent runtime returned HTTP 502"
        assert triage.chat_session_id is not None
        assert triage.completed_at is not None


class TestAutoRecover:
    @pytest.mark.asyncio
    async def test_agent_session_is_bounded_to_recoverable_qubits(self):
        _session()
        _run(mode=RunTriageMode.AUTO_RECOVER)
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.COMPLETED
        assert triage.agent_session_id is not None
        agent = AgentSessionDocument.find_one({"session_id": triage.agent_session_id}).run()
        assert agent is not None
        # Q14 failed with a code bug, so it is outside the session.
        assert agent.policy.qids == ["12"]
        assert agent.policy.allowed_tasks == ["CheckQubitSpectroscopy", "CheckAdaptiveChevron"]
        assert agent.policy.max_actions == 1
        assert agent.policy.max_rounds_per_target == 1
        assert agent.calibration_session_id == SESSION
        assert agent.created_by == "owner"
        [call] = chat.calls
        assert triage.agent_session_id in call.opening

    @pytest.mark.asyncio
    async def test_only_code_bugs_open_no_agent_session(self):
        _run(mode=RunTriageMode.AUTO_RECOVER)
        _execution("cpr-1")
        _task("drag-14", "CreateDRAGPIPulse", "14", 0, status="failed", stack_trace=KEY_ERROR_TRACE)
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.COMPLETED
        assert triage.agent_session_id is None
        assert AgentSessionDocument.find({}).count() == 0
        assert "no agent session was opened" in chat.calls[0].opening

    @pytest.mark.asyncio
    async def test_the_provided_service_opens_recovery_sessions_through_the_dependency_layer(
        self, monkeypatch
    ):
        from qdash.api import dependencies

        class Refusing:
            def create_session(self, **_: Any) -> Any:
                raise RuntimeError("opened through the provider")

        requested: list[Refusing] = []

        def provider() -> Refusing:
            requested.append(Refusing())
            return requested[-1]

        monkeypatch.setattr(dependencies.agent, "get_agent_session_service", provider)
        _session()
        _run(mode=RunTriageMode.AUTO_RECOVER)
        _execution("cpr-1")
        _lobster_tasks()
        claimed = RunTriageService.claim("cpr-1")
        assert claimed is not None

        await dependencies.get_run_triage_service().execute(claimed, RunFlowEndState.COMPLETED)

        triage = _triage()
        assert len(requested) == 1
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == "RuntimeError: opened through the provider"

    def test_retry_budget_is_per_qubit_and_capped(self):
        config = RunTriageConfig(enabled=True, max_retries_per_qubit=2, max_total_retries=5)
        assert retry_budget(config, 1) == 2
        assert retry_budget(config, 4) == 5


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
        _session()
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        prose = "Q14 fails in CreateDRAGPIPulse; Q12's peak also drifts 3 MHz between runs."
        chat = FakeChat(answer=prose, report=SUBMITTED_REPORT)

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.summary == prose
        assert triage.report is not None
        assert [f.subject.id for f in triage.report.findings] == ["14"]

    @pytest.mark.parametrize("blank", ["", "  \n\t "])
    @pytest.mark.asyncio
    async def test_a_blank_answer_is_rendered_from_the_findings(self, blank):
        _session()
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat(answer=blank, report=SUBMITTED_REPORT)

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.summary is not None
        assert triage.summary.startswith("## Triage Summary")
        assert "| 14 | software | needs_human | high |" in triage.summary
        assert "### Qubit 14" in triage.summary


class TestAuthorization:
    @pytest.mark.asyncio
    async def test_a_disabled_requester_fails_before_any_chat(self):
        UserDocument.get_collection().update_one(
            {"username": "owner"}, {"$set": {"disabled": True}}
        )
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == "User owner no longer exists or is disabled"
        assert chat.calls == []
        assert AgentChatSessionDocument.find({}).count() == 0

    @pytest.mark.asyncio
    async def test_a_requester_without_edit_access_fails(self):
        _run(requested_by="viewer")
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error is not None
        assert "may no longer edit project lab-a" in triage.error
        assert chat.calls == []


@pytest.mark.asyncio
async def test_a_stale_claim_is_recorded_failed():
    _run(triage_status=RunTriageStatus.RUNNING)
    RunDocument.get_collection().update_one(
        {"run_id": "cpr-1"},
        {"$set": {"triage.started_at": now() - TRIAGE_STALE_AFTER - timedelta(minutes=1)}},
    )

    await _sweep(_service(FakeChat(), FakePrefect()))

    triage = _triage()
    assert triage.status == RunTriageStatus.FAILED
    assert triage.error is not None
    assert "did not finish" in triage.error


def test_summary_keeps_the_triage_summary_section():
    assert triage_summary(ANSWER).startswith("## Triage Summary")
    assert triage_summary("No table here.") == "No table here."


@pytest.mark.asyncio
async def test_the_chat_turn_is_persisted_in_the_users_chat(monkeypatch):
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.triage.chat import create_chat_session, run_triage_chat

    sent: list[dict[str, Any]] = []

    async def stream(request, config, *, username, auth, opening_message=None, **_: Any):
        sent.append({"username": username, "opening": opening_message, "headers": auth.headers()})
        yield sse_event("result", {"blocks": [{"type": "text", "content": ANSWER}]})

    monkeypatch.setattr(pi_chat, "stream", stream)
    create_chat_session("owner", "triage-chat-1", _run())

    result = await run_triage_chat(
        TriageChat(
            username="owner",
            project_id="lab-a",
            session_id="triage-chat-1",
            chip_id=CHIP,
            message="Triage the flagged tasks of run bringup",
            opening="# Post-run triage",
            access_token="owner-token",
        )
    )

    assert result.answer == ANSWER
    assert result.usage is None
    [call] = sent
    assert call["opening"] == "# Post-run triage"
    assert call["headers"] == {"X-QDash-Token": "owner-token", "X-QDash-Project-Id": "lab-a"}
    doc = AgentChatSessionDocument.find_one(
        {"username": "owner", "session_id": "triage-chat-1"}
    ).run()
    assert doc is not None
    assert doc.turn is not None
    assert doc.turn.status == "completed"
    assert [m.role for m in doc.messages] == ["user", "assistant"]
    assert doc.messages[0].content == "Triage the flagged tasks of run bringup"


@pytest.mark.asyncio
async def test_the_turns_usage_comes_back_with_its_answer(monkeypatch):
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.triage.chat import create_chat_session, run_triage_chat

    usage = {"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500, "cost_usd": 0.01}

    async def stream(request, config, **_: Any):
        yield sse_event("result", {"blocks": [{"type": "text", "content": ANSWER}], "usage": usage})

    monkeypatch.setattr(pi_chat, "stream", stream)
    create_chat_session("owner", "triage-chat-usage", _run())

    result = await run_triage_chat(
        TriageChat(
            username="owner",
            project_id="lab-a",
            session_id="triage-chat-usage",
            chip_id=CHIP,
            message="Diagnose",
            opening="# Execution diagnosis",
            access_token="owner-token",
        )
    )

    assert result.answer == ANSWER
    assert result.usage == usage
    # The usage is reported, not shown: the saved answer carries none of it.
    doc = AgentChatSessionDocument.find_one(
        {"username": "owner", "session_id": "triage-chat-usage"}
    ).run()
    assert doc is not None
    assert "usage" not in doc.messages[-1].content


@pytest.mark.asyncio
async def test_an_explicit_model_and_thinking_level_run_as_given(monkeypatch):
    from qdash.agent.config import ModelConfig
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.triage import chat as triage_chat_module
    from qdash.api.services.agent.triage.chat import create_chat_session, run_triage_chat

    chosen = ModelConfig(provider="openai", name="gpt-6")
    config = AgentConfig(
        enabled=True, chat_models=[ModelConfig(provider="anthropic", name="claude"), chosen]
    )
    sent: list[tuple[Any, Any]] = []

    async def stream(request, config, **_: Any):
        sent.append((request, config))
        yield sse_event("result", {"blocks": [{"type": "text", "content": ANSWER}]})

    async def availability() -> set[tuple[str, str]]:
        raise AssertionError("an explicit model must not ask the runtime")

    monkeypatch.setattr(triage_chat_module, "load_agent_config", lambda: config)
    monkeypatch.setattr(pi_chat, "available_chat_models", availability)
    monkeypatch.setattr(pi_chat, "stream", stream)
    create_chat_session("owner", "triage-chat-2", _run())

    await run_triage_chat(
        TriageChat(
            username="owner",
            project_id="lab-a",
            session_id="triage-chat-2",
            chip_id=CHIP,
            message="Diagnose",
            opening="# Execution diagnosis",
            access_token="owner-token",
            read_only=True,
            model=chosen,
            thinking="high",
        )
    )

    [(request, chat_config)] = sent
    assert chat_config.model == chosen
    assert request.thinking_level == "high"


def _submit_step(
    agent_session_id: str, task_name: str, qid: str, *, autonomous: bool = True
) -> Any:
    from qdash.api.schemas.agent_session import SubmitAgentActionRequest
    from qdash.datamodel.agent_session import AgentActionType

    agent = AgentSessionDocument.find_one({"session_id": agent_session_id}).run()
    assert agent is not None
    return AgentSessionService().submit_action(
        project_id="lab-a",
        session_id=agent_session_id,
        username="owner",
        body=SubmitAgentActionRequest(
            idempotency_key=f"{task_name}-{qid}-{agent.state_version}",
            expected_state_version=agent.state_version,
            action_type=AgentActionType.RUN_TASK,
            task_name=task_name,
            qids=[qid],
            autonomous=autonomous,
        ),
    )


async def _auto_recover_session(*, extra_qubit: bool = False) -> str:
    """Triage the lobster run with auto_recover; the agent session it opened."""
    _session()
    _run(mode=RunTriageMode.AUTO_RECOVER)
    _execution("cpr-1")
    _lobster_tasks()
    if extra_qubit:
        _task(
            "chevron-13",
            "CheckAdaptiveChevron",
            "13",
            3,
            status="failed",
            message="Chevron RMS 2.0 < 5.0",
            stack_trace=VALIDATION_TRACE,
        )
    await _sweep(_service(FakeChat(), FakePrefect({"fr-1": "COMPLETED"})))
    triage = _triage()
    assert triage.status == RunTriageStatus.COMPLETED
    assert triage.agent_session_id is not None
    return triage.agent_session_id


class TestUnattendedRecovery:
    @pytest.mark.asyncio
    async def test_the_session_admits_an_autonomous_recovery_step(self):
        from qdash.datamodel.agent_session import AgentActionDecision, AgentAutonomy

        agent_session_id = await _auto_recover_session()
        agent = AgentSessionDocument.find_one({"session_id": agent_session_id}).run()
        assert agent is not None
        assert agent.policy.autonomy == AgentAutonomy.AUTO
        assert agent.policy.max_rounds_per_qubit == 1

        step = _submit_step(agent_session_id, "CheckQubitSpectroscopy", "12")

        assert step.decision == AgentActionDecision.AUTHORIZED
        assert step.autonomous is True

    @pytest.mark.asyncio
    async def test_one_qubit_cannot_spend_more_than_its_retries_across_tasks(self):
        from fastapi import HTTPException

        from qdash.datamodel.agent_session import AgentActionDecision

        agent_session_id = await _auto_recover_session(extra_qubit=True)
        agent = AgentSessionDocument.find_one({"session_id": agent_session_id}).run()
        assert agent is not None
        assert agent.policy.qids == ["12", "13"]
        # Two qubits at one retry each: the session budget alone would let Q12 take both.
        assert agent.policy.max_actions == 2

        first = _submit_step(agent_session_id, "CheckQubitSpectroscopy", "12")
        assert first.decision == AgentActionDecision.AUTHORIZED

        with pytest.raises(HTTPException) as refused:
            _submit_step(agent_session_id, "CheckAdaptiveChevron", "12")
        assert refused.value.status_code == 409
        assert "max_rounds_per_qubit" in str(refused.value.detail)
        # The refused step used no budget, so the other qubit keeps its retry.
        other = _submit_step(agent_session_id, "CheckAdaptiveChevron", "13")
        assert other.decision == AgentActionDecision.AUTHORIZED

    @pytest.mark.asyncio
    async def test_a_reviewed_step_over_the_qubit_cap_is_rejected(self):
        from qdash.datamodel.agent_session import AgentActionDecision

        agent_session_id = await _auto_recover_session(extra_qubit=True)
        _submit_step(agent_session_id, "CheckQubitSpectroscopy", "12")

        reviewed = _submit_step(agent_session_id, "CheckAdaptiveChevron", "12", autonomous=False)

        assert reviewed.decision == AgentActionDecision.REJECTED
        assert "max_rounds_per_qubit" in reviewed.reason


class OvertakingChat(FakeChat):
    """A turn during which its attempt goes stale and a person starts a newer one."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__(error=error)
        self.newer: str | None = None

    @override
    async def __call__(self, chat: TriageChat) -> str | TriageChatResult:
        from qdash.api.services.agent.triage.run_service import _claim_manual, fail_stale_triages

        RunDocument.get_collection().update_one(
            {"run_id": "cpr-1"},
            {"$set": {"triage.started_at": now() - TRIAGE_STALE_AFTER - timedelta(minutes=1)}},
        )
        assert fail_stale_triages() == 1
        newer = _claim_manual("cpr-1", RunTriageConfig(enabled=True), "owner")
        assert newer is not None
        assert newer.triage is not None
        self.newer = newer.triage.attempt_id
        return await super().__call__(chat)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RuntimeError("late failure")])
async def test_a_stale_attempt_never_overwrites_a_newer_one(error):
    _run()
    _execution("cpr-1")
    _lobster_tasks()
    chat = OvertakingChat(error=error)

    await _sweep(_service(chat, FakePrefect({"fr-1": "COMPLETED"})))

    triage = _triage()
    assert chat.newer is not None
    assert triage.attempt_id == chat.newer
    assert triage.status == RunTriageStatus.EVALUATING_GATE
    assert triage.summary is None
    assert triage.error is None


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [RunFlowEndState.CANCELLED, RunFlowEndState.CRASHED])
async def test_a_claimed_triage_of_a_stopped_run_is_skipped(end):
    from qdash.api.services.agent.triage.run_service import _claim_manual

    _run(triage_status=RunTriageStatus.COMPLETED)
    _execution("cpr-1")
    _lobster_tasks()
    claimed = _claim_manual("cpr-1", RunTriageConfig(enabled=True), "owner")
    assert claimed is not None
    chat = FakeChat()

    await _service(chat, FakePrefect()).execute(claimed, end)

    triage = _triage()
    assert triage.status == RunTriageStatus.SKIPPED_CLEAN
    assert triage.summary == f"Not triaged: the flow run ended {end.value}."
    assert chat.calls == []


@pytest.mark.asyncio
async def test_the_turns_tool_trace_and_triage_context_come_back_with_its_answer(monkeypatch):
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.runtime_presentation import evaluation_for_chat
    from qdash.api.services.agent.triage.chat import create_chat_session, run_triage_chat

    context = {"execution": {"execution_id": "ex-1"}, "flagged_qids": ["46"], "qubits": []}
    record = {
        "task_id": "map-46",
        "task_name": "CheckResonatorQubitMapping",
        "evaluation": {
            "model": "vllm/ising",
            "diagnosis": {
                "calibration_diagnosis": {"status": "NO_SIGNAL"},
                "experimental_conclusion": {"classification": "anomalous"},
                "success": False,
            },
        },
    }

    async def stream(request, config, *, recorder=None, **_: Any):
        triage = "qdash_build_execution_triage_context"
        yield sse_event("tool_start", {"id": "c1", "tool": triage, "args": {"executionId": "ex-1"}})
        yield sse_event(
            "tool_end",
            {"id": "c1", "tool": triage, "is_error": False, "triage_context": context},
        )
        yield sse_event(
            "tool_start",
            {"id": "c2", "tool": "qcal_evaluate", "args": {"apiToken": "secret-value"}},
        )
        # The runtime hands the record to the recorder before the chat sees the summary.
        assert recorder is not None
        # As the adapters do: what the recorder returns is merged into the shown evaluation.
        shown = evaluation_for_chat(
            {"prompt": "p", "model": "vllm/ising"}, record, recorder, call="entry:5"
        )
        yield sse_event(
            "tool_end",
            {"id": "c2", "tool": "qcal_evaluate", "is_error": False, "evaluation": shown},
        )
        yield sse_event("result", {"blocks": [{"type": "text", "content": ANSWER}]})

    monkeypatch.setattr(pi_chat, "stream", stream)
    create_chat_session("owner", "triage-chat-trace", _run())

    result = await run_triage_chat(
        TriageChat(
            username="owner",
            project_id="lab-a",
            session_id="triage-chat-trace",
            chip_id=CHIP,
            message="Diagnose",
            opening="# Execution diagnosis",
            access_token="owner-token",
        )
    )

    assert result.triage_context == context
    assert [step.tool for step in result.tool_trace] == [
        "qdash_build_execution_triage_context",
        "qcal_evaluate",
    ]
    assert result.tool_trace[0].args == {"executionId": "ex-1"}
    assert result.tool_trace[1].args == {"apiToken": "[redacted]"}
    assert result.tool_call_count == 2
    evaluation = result.tool_trace[1].evaluation
    assert evaluation is not None
    assert (evaluation.model, evaluation.task_id, evaluation.status, evaluation.outcome) == (
        "vllm/ising",
        "map-46",
        "NO_SIGNAL",
        "anomalous",
    )
    assert evaluation.success is False
    assert all(step.duration_ms is not None for step in result.tool_trace)
