"""Post-run triage safety: attempt ownership, recovery-session cleanup, fair sweeps, and limits."""

from __future__ import annotations

import asyncio
import threading
from datetime import timedelta
from typing import Any

import pytest

from qdash.api.services.agent.session.service import AgentSessionService
from qdash.api.services.agent.triage import run_service as run_triage_service
from qdash.api.services.agent.triage.run_service import (
    STOPPED_WITH_API,
    RunTriageService,
    _claim_manual,
    _claimed_run,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentActionDecision,
    AgentSessionPolicy,
    AgentSessionStatus,
)
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageMode, RunTriageStatus
from qdash.dbmodel.calibration.agent_session import AgentSessionDocument
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument
from qdash.plugin_sdk import TaskWarning
from tests.qdash.api.services.test_run_triage_gate import KEY_ERROR_TRACE, VALIDATION_TRACE
from tests.qdash.api.services.test_run_triage_service import (
    FakeChat,
    FakePrefect,
    _execution,
    _lobster_tasks,
    _run,
    _service,
    _session,
    _submit_step,
    _sweep,
    _task,
    _triage,
    agent_enabled,  # noqa: F401 - fixture
    lab,  # noqa: F401 - fixture
)

pytestmark = pytest.mark.usefixtures("lab", "agent_enabled")

COMPLETED = FakePrefect({"fr-1": "COMPLETED"})


def _overtake(run_id: str = "cpr-1") -> None:
    """A newer attempt claims the run, as after this one went stale."""
    RunDocument.get_collection().update_one(
        {"run_id": run_id}, {"$set": {"triage.attempt_id": "newer-attempt"}}
    )


def _agent_sessions() -> list[AgentSessionDocument]:
    return AgentSessionDocument.find({}).to_list()


def _auto_recover_run() -> None:
    _session()
    _run(mode=RunTriageMode.AUTO_RECOVER)
    _execution("cpr-1")
    _lobster_tasks()


class TestClaimOwnership:
    def test_a_claim_returns_its_own_write_without_reading_the_run_again(self, monkeypatch):
        _run()

        def reread(_run_id: str) -> RunDocument:
            raise AssertionError("a claim must not adopt a later read of the run")

        monkeypatch.setattr(run_triage_service, "_load", reread)
        claimed = RunTriageService.claim("cpr-1")

        assert claimed is not None
        assert claimed.triage is not None
        assert claimed.triage.attempt_id == _triage().attempt_id

    def test_a_manual_claim_returns_its_own_write(self, monkeypatch):
        _run(triage_status=RunTriageStatus.COMPLETED)
        monkeypatch.setattr(run_triage_service, "_load", lambda _run_id: None)

        claimed = _claim_manual("cpr-1", RunTriageConfig(enabled=True), "owner")

        assert claimed is not None
        assert claimed.triage is not None
        assert claimed.triage.attempt_id == _triage().attempt_id

    def test_a_document_of_another_attempt_is_never_adopted(self):
        raw = RunDocument.get_collection().find_one({"run_id": _run().run_id})
        assert raw is not None

        assert _claimed_run(RunDocument.model_validate(raw), "not-this-attempt") is None


class TestNothingProvisionedForALostAttempt:
    @pytest.mark.asyncio
    async def test_an_overtaken_attempt_opens_no_session_and_no_chat(self, monkeypatch):
        _auto_recover_run()
        chat = FakeChat()
        service = _service(chat, COMPLETED)
        evaluate = service.evaluate

        def evaluate_then_lose(run: RunDocument) -> Any:
            gate = evaluate(run)
            _overtake()
            return gate

        monkeypatch.setattr(service, "evaluate", evaluate_then_lose)

        await _sweep(service)

        triage = _triage()
        assert triage.attempt_id == "newer-attempt"
        assert triage.status == RunTriageStatus.EVALUATING_GATE
        assert triage.flagged_count == 0
        assert _agent_sessions() == []
        assert AgentChatSessionDocument.find({}).count() == 0
        assert chat.calls == []


class TestRecoverySessionCleanup:
    @pytest.mark.asyncio
    async def test_a_failed_chat_creation_stops_the_new_recovery_session(self, monkeypatch):
        _auto_recover_run()

        def refuse(*_args: Any) -> None:
            raise RuntimeError("chat store unavailable")

        monkeypatch.setattr(run_triage_service, "create_chat_session", refuse)
        chat = FakeChat()

        await _sweep(_service(chat, COMPLETED))

        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == "RuntimeError: chat store unavailable"
        [agent] = _agent_sessions()
        # Recorded on the run before the chat was created, then stopped unused.
        assert triage.agent_session_id == agent.session_id
        assert agent.status == AgentSessionStatus.CANCELLED
        assert chat.calls == []

    @pytest.mark.asyncio
    async def test_losing_the_run_after_opening_the_session_stops_it(self, monkeypatch):
        _auto_recover_run()
        service = _service(FakeChat(), COMPLETED)
        open_session = service._open_agent_session

        def open_then_lose(*args: Any) -> str:
            session_id = open_session(*args)
            _overtake()
            return session_id

        monkeypatch.setattr(service, "_open_agent_session", open_then_lose)

        await _sweep(service)

        [agent] = _agent_sessions()
        assert agent.status == AgentSessionStatus.CANCELLED
        triage = _triage()
        assert triage.attempt_id == "newer-attempt"
        assert triage.agent_session_id is None
        assert AgentChatSessionDocument.find({}).count() == 0

    @pytest.mark.asyncio
    async def test_losing_the_run_before_it_starts_running_stops_the_session(self, monkeypatch):
        _auto_recover_run()
        create = run_triage_service.create_chat_session

        def create_then_lose(*args: Any) -> None:
            create(*args)
            _overtake()

        monkeypatch.setattr(run_triage_service, "create_chat_session", create_then_lose)
        chat = FakeChat()

        await _sweep(_service(chat, COMPLETED))

        [agent] = _agent_sessions()
        assert agent.status == AgentSessionStatus.CANCELLED
        assert _triage().status == RunTriageStatus.EVALUATING_GATE
        assert chat.calls == []


class TestCancelledWhileOpeningTheSession:
    @pytest.mark.asyncio
    async def test_a_session_created_after_cancellation_is_stopped(self, monkeypatch):
        _auto_recover_run()
        entered = threading.Event()
        release = threading.Event()
        service = _service(FakeChat(), COMPLETED)
        open_session = service._open_agent_session

        def slow_open(*args: Any) -> str:
            entered.set()
            assert release.wait(timeout=5)
            return open_session(*args)

        monkeypatch.setattr(service, "_open_agent_session", slow_open)
        await service.sweep()
        [triage_task] = list(run_triage_service._RUNNING)
        assert await asyncio.to_thread(entered.wait, 5)

        triage_task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await triage_task

        [agent] = _agent_sessions()
        assert agent.status == AgentSessionStatus.CANCELLED
        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == STOPPED_WITH_API
        assert AgentChatSessionDocument.find({}).count() == 0


class TestTasksPerQubit:
    @pytest.mark.asyncio
    async def test_each_qubit_may_retry_only_its_own_flagged_tasks(self):
        _session()
        _run(mode=RunTriageMode.AUTO_RECOVER)
        _execution("cpr-1")
        _task(
            "spec-12",
            "CheckQubitSpectroscopy",
            "12",
            0,
            warnings=[TaskWarning(code="low_quality_level", message="f01_quality_level=1")],
        )
        _task(
            "spec-14",
            "CheckQubitSpectroscopy",
            "14",
            1,
            status="failed",
            stack_trace=KEY_ERROR_TRACE,
        )
        _task(
            "chevron-14",
            "CheckAdaptiveChevron",
            "14",
            2,
            status="failed",
            message="Chevron RMS 3.1 < 5.0",
            stack_trace=VALIDATION_TRACE,
        )

        await _sweep(_service(FakeChat(), COMPLETED))

        agent_session_id = _triage().agent_session_id
        assert agent_session_id is not None
        agent = AgentSessionDocument.find_one({"session_id": agent_session_id}).run()
        assert agent is not None
        assert agent.policy.allowed_tasks_by_qubit == {
            "12": ["CheckQubitSpectroscopy"],
            "14": ["CheckAdaptiveChevron"],
        }
        # Spectroscopy is a session task (Q12 needs it) but only a code bug on Q14.
        refused = _submit_step(agent_session_id, "CheckQubitSpectroscopy", "14", autonomous=False)
        assert refused.decision == AgentActionDecision.REJECTED
        assert "not allowed on 14" in refused.reason
        allowed = _submit_step(agent_session_id, "CheckAdaptiveChevron", "14")
        assert allowed.decision == AgentActionDecision.AUTHORIZED

    def test_per_qubit_tasks_stay_inside_the_session_scope(self):
        with pytest.raises(ValueError, match="must be session qids"):
            AgentSessionPolicy(
                qids=["12"], allowed_tasks=["CheckRabi"], allowed_tasks_by_qubit={"14": []}
            )
        with pytest.raises(ValueError, match="must be allowed tasks"):
            AgentSessionPolicy(
                qids=["12"],
                allowed_tasks=["CheckRabi"],
                allowed_tasks_by_qubit={"12": ["CheckT1"]},
            )


class TestFairSweeps:
    @pytest.mark.asyncio
    async def test_runs_beyond_one_batch_are_reached_by_later_sweeps(self):
        start = now()
        for index in range(3):
            run = _run(f"cpr-{index}", flow_run_id=f"fr-{index}")
            RunDocument.get_collection().update_one(
                {"run_id": run.run_id},
                {"$set": {"requested_at": start + timedelta(minutes=index)}},
            )
        # The two oldest still run; only the newest ended.
        prefect = FakePrefect({"fr-0": "RUNNING", "fr-1": "RUNNING", "fr-2": "CANCELLED"})
        service = RunTriageService(
            agent_sessions=AgentSessionService,
            chat_runner=FakeChat(),
            read_flow_states=prefect,
            sweep_batch=2,
        )

        await _sweep(service)
        assert _triage("cpr-2").status == RunTriageStatus.PENDING

        await _sweep(service)
        assert _triage("cpr-2").status == RunTriageStatus.SKIPPED_CLEAN

        # The page after the newest wraps around to the oldest again.
        prefect.states["fr-0"] = "CANCELLED"
        await _sweep(service)
        assert _triage("cpr-0").status == RunTriageStatus.SKIPPED_CLEAN


class TestCancelledHandoff:
    @pytest.mark.asyncio
    async def test_a_claim_landing_after_cancellation_is_failed_not_orphaned(self, monkeypatch):
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        entered = threading.Event()
        release = threading.Event()
        claim = RunTriageService.claim

        def slow_claim(run_id: str) -> RunDocument | None:
            entered.set()
            assert release.wait(timeout=5)
            return claim(run_id)

        monkeypatch.setattr(RunTriageService, "claim", staticmethod(slow_claim))
        chat = FakeChat()
        sweep = asyncio.ensure_future(_service(chat, COMPLETED).sweep())
        assert await asyncio.to_thread(entered.wait, 5)

        sweep.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await sweep

        triage = _triage()
        assert triage.status == RunTriageStatus.FAILED
        assert triage.error == STOPPED_WITH_API
        assert chat.calls == []
        assert not run_triage_service._RUNNING


class TestReadOnlyTurns:
    @pytest.mark.asyncio
    async def test_a_triage_without_a_recovery_session_runs_read_only(self):
        _run()
        _execution("cpr-1")
        _lobster_tasks()
        chat = FakeChat()

        await _sweep(_service(chat, COMPLETED))

        [call] = chat.calls
        assert call.read_only is True

    @pytest.mark.asyncio
    async def test_an_auto_recover_triage_with_a_session_may_write(self):
        _auto_recover_run()
        chat = FakeChat()

        await _sweep(_service(chat, COMPLETED))

        [call] = chat.calls
        assert call.read_only is False

    @pytest.mark.asyncio
    async def test_the_chat_turn_asks_the_runtime_for_no_write_tools(self, monkeypatch):
        from qdash.agent.config import AgentConfig
        from qdash.agent.contracts import ChatRequest
        from qdash.api.services.agent import pi_chat

        sent: list[dict[str, Any]] = []

        async def capture(payload: dict[str, Any], **_: Any):
            sent.append(payload)
            yield ""

        monkeypatch.setattr(pi_chat.streaming, "stream_payload", capture)
        monkeypatch.setattr(pi_chat.payload, "user_instructions", lambda _username: None)
        request = ChatRequest(message="Triage", session_id="s1", request_id="r1", reattach=True)
        auth = pi_chat.QDashAuth(access_token="token", project_id="lab-a")

        for read_only in (True, False):
            async for _ in pi_chat.stream(
                request, AgentConfig(enabled=True), username="owner", auth=auth, read_only=read_only
            ):
                pass

        assert sent[0]["read_only"] is True
        assert "read_only" not in sent[1]
