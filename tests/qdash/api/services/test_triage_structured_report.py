"""Structured triage reports: accepted by one rule, kept with the prose, and read tolerantly."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from qdash.agent.config import AgentConfig
from qdash.api.services.agent.session.service import AgentSessionService
from qdash.api.services.agent.triage import chat as run_triage_chat
from qdash.api.services.agent.triage import execution_service as execution_triage_service
from qdash.api.services.agent.triage import run_service as run_triage_service
from qdash.api.services.agent.triage.chat import TriageChat, TriageChatResult
from qdash.api.services.agent.triage.execution_service import ExecutionTriageService
from qdash.api.services.agent.triage.run_service import RunTriageService
from qdash.api.services.execution_triage_report import evidence_tasks
from qdash.api.services.triage_structured_report import (
    accepted_triage_report,
    finding_task_ids,
    findings_markdown,
)
from qdash.api.services.triage_tool_trace import sanitize
from qdash.common.utils.datetime import now
from qdash.datamodel.run_triage import (
    RunTriageConfig,
    RunTriageMode,
    RunTriageState,
    RunTriageStatus,
)
from qdash.datamodel.triage_report import (
    MAX_TRIAGE_FINDING_EVIDENCE_CHARS,
    MAX_TRIAGE_FINDING_NEXT_STEP_CHARS,
    MAX_TRIAGE_FINDING_SUMMARY_CHARS,
    MAX_TRIAGE_REPORT_BYTES,
    TriageFinding,
    TriageFindingStatus,
    TriageReport,
    TriageReportRejectedError,
    submitted_triage_report,
    triage_report_bytes,
    validate_triage_report,
)
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.execution.execution_triage import ExecutionTriageDocument
from tests.qdash.api.routers.test_calibration_sessions import CHIP, lab  # noqa: F401 - fixture
from tests.qdash.api.services.test_execution_triage_service import (
    ANSWER,
    _execution,
    _flagged_tasks,
    _settle,
    _stored,
    _task,
    _trigger,
)
from tests.qdash.api.services.test_run_triage_service import (
    FakePrefect,
    _lobster_tasks,
    _run,
    _session,
    _sweep,
    _triage,
)
from tests.qdash.api.services.test_run_triage_service import (
    _execution as _run_execution,
)

pytestmark = pytest.mark.usefixtures("lab")

_CASES = (
    Path(__file__).resolve().parents[4]
    / "packages"
    / "pi-qdash"
    / "tests"
    / "fixtures"
    / "triage-report-cases.json"
)


@pytest.fixture(autouse=True)
def agent_enabled(monkeypatch):
    enabled = lambda: AgentConfig(enabled=True)  # noqa: E731
    monkeypatch.setattr(execution_triage_service, "load_agent_config", enabled)
    monkeypatch.setattr(run_triage_service, "load_agent_config", enabled)
    monkeypatch.setattr(run_triage_chat, "load_agent_config", enabled)


def _finding(subject_id: str, kind: str = "qubit", **fields: Any) -> dict[str, Any]:
    return {
        "subject": {"kind": kind, "id": subject_id},
        "cause": "parameter",
        "status": "needs_human",
        "confidence": "medium",
        "summary": f"{subject_id} needs a narrower window.",
        "evidence": "The f01 peak sits on the window edge.",
        "next_step": "Retry with a shifted window.",
        **fields,
    }


def _report(*findings: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"schema_version": 1, "findings": list(findings), **fields}


CHEVRON_FIRST = _report(
    _finding(
        "12",
        status="action_proposed",
        primary_task_id="chevron-12",
        evidence_task_ids=["spec-0", "spec-12", "not-in-execution"],
        proposed_action={
            "kind": "run_task",
            "task_name": "CheckQubitSpectroscopy",
            "parameters": {"frequency_range_ghz": [6.6, 7.3]},
            "rationale": "The peak sits on the window edge.",
        },
    ),
    _finding(
        "14",
        cause="software",
        confidence="high",
        primary_task_id="drag-14",
        summary="CreateDRAGPIPulse raised KeyError: 'fig'.",
        next_step="Fix the figure key.",
    ),
)

# A stored report whose codes this version does not know, as a newer or older QDash wrote it.
FUTURE_REPORT = {
    "schema_version": 1,
    "findings": [
        {
            "subject": {"kind": "mux", "id": "mux-11"},
            "cause": "future_cause",
            "status": "future_status",
            "confidence": "certain",
            "primary_task_id": None,
            "evidence_task_ids": [],
            "summary": "s" * 2_000,
            "evidence": "e",
            "next_step": "n",
            "evidence_gaps": [],
            "proposed_action": {
                "kind": "future_action",
                "task_name": None,
                "task_id": None,
                "parameters": {},
                "rationale": "r",
            },
        }
    ],
    "overall_summary": None,
}


def _shared_cases() -> list[dict[str, Any]]:
    return json.loads(_CASES.read_text(encoding="utf-8"))["cases"]


def _case_report(case: dict[str, Any]) -> Any:
    """The report a shared case submits, built as the fixture's description says."""
    generate = case.get("generate")
    if generate is None:
        return case["report"]
    fill = generate["fill"]
    evidence_chars = generate.get("evidence_chars", MAX_TRIAGE_FINDING_EVIDENCE_CHARS)
    report = _report(
        *(
            {
                "subject": {"kind": "qubit", "id": str(index)},
                "cause": "inconclusive",
                "status": "needs_human",
                "confidence": "low",
                "summary": fill * MAX_TRIAGE_FINDING_SUMMARY_CHARS,
                "evidence": fill * evidence_chars,
                "next_step": fill * MAX_TRIAGE_FINDING_NEXT_STEP_CHARS,
            }
            for index in range(generate["findings"])
        )
    )
    total_bytes = generate.get("total_bytes")
    if total_bytes is not None:
        report["overall_summary"] = ""
        report["overall_summary"] = "x" * (total_bytes - triage_report_bytes(report))
    return report


class ReportingChat:
    """A chat runner that answers with a full result carrying a submitted report."""

    def __init__(self, answer: str, report: dict[str, Any] | None) -> None:
        self.answer = answer
        self.report = report
        self.calls: list[TriageChat] = []

    async def __call__(self, chat: TriageChat) -> TriageChatResult:
        self.calls.append(chat)
        return TriageChatResult(answer=self.answer, triage_report=self.report)


def _triage_service(chat: ReportingChat) -> RunTriageService:
    return RunTriageService(
        chat_runner=chat,
        agent_sessions=AgentSessionService,
        read_flow_states=FakePrefect({"fr-1": "COMPLETED"}),
    )


class TestSharedCases:
    @pytest.mark.parametrize("case", _shared_cases(), ids=lambda case: case["name"])
    def test_the_backend_accepts_exactly_what_the_submit_tool_accepts(self, case, caplog):
        report = _case_report(case)
        read_only = case["mode"] != "auto_recover"
        # The backend's order, as the tool's: redact, then check every rule.
        redacted = sanitize(report)

        if case["expect"] == "accept":
            validate_triage_report(redacted, read_only=read_only)
            assert accepted_triage_report(report, read_only=read_only, label="x") is not None
            serialized = case.get("serialized")
            if serialized is not None:
                # The exact text the submit tool forwards for this case.
                forwarded = json.loads(serialized)
                kept = accepted_triage_report(forwarded, read_only=read_only, label="x")
                assert kept is not None
                assert submitted_triage_report(kept) == forwarded
        else:
            with pytest.raises(TriageReportRejectedError):
                validate_triage_report(redacted, read_only=read_only)
            with caplog.at_level(logging.WARNING, logger="uvicorn.app"):
                assert accepted_triage_report(report, read_only=read_only, label="x") is None
            assert "x: refused a submitted triage report" in caplog.text

    def test_the_oversized_case_is_refused_for_its_size_alone(self):
        [case] = [case for case in _shared_cases() if case["name"] == "oversized_unicode_report"]
        report = _case_report(case)

        assert triage_report_bytes(report) > MAX_TRIAGE_REPORT_BYTES
        with pytest.raises(TriageReportRejectedError, match="bytes as compact JSON"):
            validate_triage_report(report, read_only=True)


class TestAcceptedReport:
    def test_an_accepted_report_is_kept_as_the_read_model(self):
        report = accepted_triage_report(
            _report(_finding("0-1", kind="coupling", evidence_gaps=["No figure saved"])),
            read_only=True,
            label="Diagnosis etr_1",
        )

        assert isinstance(report, TriageReport)
        [finding] = report.findings
        assert (finding.subject.kind, finding.subject.id) == ("coupling", "0-1")
        assert (finding.cause, finding.status, finding.confidence) == (
            "parameter",
            "needs_human",
            "medium",
        )
        assert finding.evidence_gaps == ["No figure saved"]

    def test_no_report_means_none(self):
        assert accepted_triage_report(None, read_only=True, label="x") is None

    def test_credentials_are_redacted_before_the_report_is_checked(self):
        report = accepted_triage_report(
            _report(_finding("46", evidence="Log has Authorization: Bearer abc.def and tok-9")),
            secrets=("tok-9",),
            read_only=True,
            label="x",
        )

        assert report is not None
        assert report.findings[0].evidence == "Log has Authorization: [redacted] and [redacted]"


class TestReadModelTolerance:
    def test_a_stored_run_report_with_unknown_codes_loads_and_survives_a_save(self):
        _session()
        run = _run()
        RunDocument.get_collection().update_one(
            {"run_id": run.run_id}, {"$set": {"triage.report": FUTURE_REPORT}}
        )

        loaded = RunDocument.find_one({"run_id": run.run_id}).run()
        assert loaded is not None
        assert loaded.triage is not None
        assert loaded.triage.report is not None
        assert loaded.triage.report.model_dump(mode="json") == FUTURE_REPORT
        loaded.save()
        raw = RunDocument.get_collection().find_one({"run_id": run.run_id})
        assert raw is not None
        assert raw["triage"]["report"] == FUTURE_REPORT

    def test_a_stored_diagnosis_report_with_unknown_codes_loads_and_survives_a_save(self):
        ExecutionTriageDocument(
            evaluation_id="etr_future",
            project_id="lab-a",
            execution_id="ex-1",
            chip_id=CHIP,
            triggered_by="owner",
            requested_at=now(),
        ).insert()
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": "etr_future"}, {"$set": {"report": FUTURE_REPORT}}
        )

        loaded = ExecutionTriageDocument.find_one({"evaluation_id": "etr_future"}).run()
        assert loaded is not None
        assert loaded.report is not None
        assert loaded.report.model_dump(mode="json") == FUTURE_REPORT
        loaded.save()
        raw = ExecutionTriageDocument.get_collection().find_one({"evaluation_id": "etr_future"})
        assert raw is not None
        assert raw["report"] == FUTURE_REPORT


class TestFindingsMarkdown:
    def test_a_report_renders_as_the_summary_table_and_detailed_findings(self):
        report = TriageReport.model_validate(
            _report(
                *CHEVRON_FIRST["findings"],
                _finding(
                    "0-1",
                    kind="coupling",
                    cause="inconclusive",
                    confidence="low",
                    summary="No | task knowledge\nfor this task.",
                    evidence_gaps=["No task knowledge for CheckCrossResonance", "No figure"],
                ),
                overall_summary="Two qubits need attention.",
            )
        )

        markdown = findings_markdown(report)
        lines = markdown.splitlines()

        assert lines[0] == "## Triage Summary"
        assert lines[2] == "| Qubit | Cause | Status | Confidence | Evidence | Next step |"
        assert lines[4] == (
            "| 12 | parameter | action_proposed | medium | 12 needs a narrower window. "
            "([chevron-12](/task-results/chevron-12)) | Retry with a shifted window. |"
        )
        # Pipes and line breaks never break the table.
        assert (
            "| 0-1 | inconclusive | needs_human | low | No \\| task knowledge for this task. |"
            in (markdown)
        )
        assert markdown.index("Two qubits need attention.") < markdown.index("## Detailed Findings")
        detail = markdown[markdown.index("### Qubit 12") : markdown.index("### Qubit 14")]
        assert (
            "- **Task results**: [chevron-12](/task-results/chevron-12), "
            "[spec-0](/task-results/spec-0), [spec-12](/task-results/spec-12)"
        ) in detail
        assert (
            "- **Proposed action**: `run_task` `CheckQubitSpectroscopy`: "
            "The peak sits on the window edge."
        ) in detail
        assert '- **Parameters**: `{"frequency_range_ghz": [6.6, 7.3]}`' in detail
        assert "### Coupling 0-1" in markdown
        assert "- **Evidence gaps**: No task knowledge for CheckCrossResonance; No figure" in (
            markdown
        )

    def test_a_task_id_that_is_not_a_plain_id_is_shown_as_code_not_linked(self):
        report = TriageReport.model_validate(
            _report(_finding("12", primary_task_id="x)(javascript:alert"))
        )

        markdown = findings_markdown(report)

        assert "`x)(javascript:alert`" in markdown
        assert "](/task-results/x)" not in markdown

    def test_finding_task_ids_keep_finding_order_once_each(self):
        findings = [TriageFinding.model_validate(finding) for finding in CHEVRON_FIRST["findings"]]
        findings.append(
            TriageFinding.model_validate(
                _finding(
                    "15",
                    status="action_proposed",
                    primary_task_id="spec-12",
                    evidence_task_ids=["drag-14"],
                    proposed_action={
                        "kind": "reanalyze_result",
                        "task_id": "spec-15",
                        "rationale": "r",
                    },
                )
            )
        )

        assert finding_task_ids(findings) == [
            "chevron-12",
            "spec-0",
            "spec-12",
            "not-in-execution",
            "drag-14",
            "spec-15",
        ]


class TestEvidenceTasks:
    def test_the_reports_task_ids_come_before_the_summarys_citations(self):
        _execution()
        _flagged_tasks()
        _task("rabi-3", "CheckRabi", "3", 4)
        doc = ExecutionTriageDocument(
            evaluation_id="etr_order",
            project_id="lab-a",
            execution_id="ex-1",
            chip_id=CHIP,
            triggered_by="owner",
            requested_at=now(),
            flagged_task_ids=["spec-12", "chevron-12", "drag-14"],
        )
        findings = [TriageFinding.model_validate(finding) for finding in CHEVRON_FIRST["findings"]]

        tasks = evidence_tasks(doc, "Also see rabi-3 and spec-12.", findings)

        # The report first (each finding's primary, then its evidence; unknown IDs skipped),
        # then the summary's citations, then the flagged task results none of them cited.
        assert [task.task_id for task in tasks] == [
            "chevron-12",
            "spec-0",
            "spec-12",
            "drag-14",
            "rabi-3",
        ]


class TestExecutionDiagnosis:
    @pytest.mark.asyncio
    async def test_a_submitted_report_is_kept_next_to_the_prose_and_left_out_of_lists(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(
            ExecutionTriageService(chat_runner=ReportingChat(ANSWER, CHEVRON_FIRST))
        )
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.COMPLETED
        assert doc.summary is not None
        assert "| 12 | REANALYZED | spec-12 |" in doc.summary
        assert doc.report is not None
        assert doc.report.schema_version == 1
        assert [(f.subject.id, f.cause, f.status) for f in doc.report.findings] == [
            ("12", "parameter", "action_proposed"),
            ("14", "software", "needs_human"),
        ]
        assert [task.task_id for task in doc.evidence_tasks] == [
            "chevron-12",
            "spec-0",
            "spec-12",
            "drag-14",
        ]
        service = ExecutionTriageService()
        assert service.get("lab-a", response.evaluation_id).report is not None
        assert service.bundle("lab-a", response.evaluation_id).report is not None
        assert service.for_execution("lab-a", "ex-1").evaluations[0].report is not None
        [listed] = service.list_page("lab-a").evaluations
        assert "report" not in listed.model_dump()

    @pytest.mark.asyncio
    async def test_without_a_submitted_report_nothing_changes(self):
        _execution()
        _flagged_tasks()

        response = await _trigger(ExecutionTriageService(chat_runner=ReportingChat(ANSWER, None)))
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.report is None
        assert doc.summary is not None
        assert "| 12 | REANALYZED | spec-12 |" in doc.summary
        assert [task.task_id for task in doc.evidence_tasks] == [
            "spec-12",
            "chevron-12",
            "drag-14",
        ]

    @pytest.mark.asyncio
    async def test_a_retry_claimed_by_a_read_only_diagnosis_keeps_the_prose_only(self):
        _execution()
        _flagged_tasks()
        retried = _report(_finding("12", status="resolved_by_retry"))

        response = await _trigger(
            ExecutionTriageService(chat_runner=ReportingChat("Done.", retried))
        )
        await _settle()

        doc = _stored(response.evaluation_id)
        assert doc.status == RunTriageStatus.COMPLETED
        assert doc.report is None
        assert doc.summary == "Done."


class TestRunTriage:
    @pytest.mark.asyncio
    async def test_the_report_is_kept_on_the_runs_triage(self):
        _session()
        _run()
        _run_execution("cpr-1")
        _lobster_tasks()

        await _sweep(_triage_service(ReportingChat(ANSWER, CHEVRON_FIRST)))

        triage = _triage()
        assert triage.status == RunTriageStatus.COMPLETED
        assert triage.report is not None
        assert [finding.subject.id for finding in triage.report.findings] == ["12", "14"]
        assert triage.summary is not None
        assert "| 12 | REANALYZED | spec-12 |" in triage.summary

    @pytest.mark.asyncio
    async def test_a_read_only_run_triage_refuses_a_retry_it_never_ran(self):
        _session()
        _run()
        _run_execution("cpr-1")
        _lobster_tasks()
        retried = _report(_finding("12", status="resolved_by_retry"))

        await _sweep(_triage_service(ReportingChat(ANSWER, retried)))

        triage = _triage()
        assert triage.report is None
        assert triage.summary is not None
        assert "| 12 | REANALYZED | spec-12 |" in triage.summary

    @pytest.mark.asyncio
    async def test_a_recovering_run_triage_may_resolve_by_retry(self):
        _session()
        _run(mode=RunTriageMode.AUTO_RECOVER)
        _run_execution("cpr-1")
        _lobster_tasks()
        chat = ReportingChat(ANSWER, _report(_finding("12", status="resolved_by_retry")))

        await _sweep(_triage_service(chat))

        triage = _triage()
        assert triage.agent_session_id is not None
        [call] = chat.calls
        assert call.read_only is False
        assert 'mode: "auto_recover"' in call.opening
        assert triage.report is not None
        assert [finding.status for finding in triage.report.findings] == [
            TriageFindingStatus.RESOLVED_BY_RETRY
        ]

    def test_a_new_triage_record_starts_without_a_report(self):
        state = RunTriageState(config=RunTriageConfig(enabled=True))
        assert state.report is None
        assert state.model_dump(mode="json")["report"] is None


async def _stream_turn(
    monkeypatch, session_id: str, read_only: bool, *reports: dict[str, Any]
) -> TriageChatResult:
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.triage.chat import create_chat_session, run_triage_chat

    tool = "qdash_submit_triage_report"

    async def stream(request, config, **_: Any):
        for index, report in enumerate(reports):
            call = f"r{index}"
            yield sse_event("tool_start", {"id": call, "tool": tool, "args": {}})
            yield sse_event(
                "tool_end", {"id": call, "tool": tool, "is_error": False, "triage_report": report}
            )
        yield sse_event("result", {"blocks": [{"type": "text", "content": "Done."}]})

    monkeypatch.setattr(pi_chat, "stream", stream)
    create_chat_session("owner", session_id, _run())
    return await run_triage_chat(
        TriageChat(
            username="owner",
            project_id="lab-a",
            session_id=session_id,
            chip_id=CHIP,
            message="Diagnose",
            opening="# Execution diagnosis",
            access_token="owner-token",
            read_only=read_only,
        )
    )


@pytest.mark.asyncio
async def test_the_turn_returns_the_report_its_submit_call_accepted(monkeypatch):
    result = await _stream_turn(monkeypatch, "triage-chat-report", True, CHEVRON_FIRST)

    assert result.triage_report is not None
    assert [f["subject"]["id"] for f in result.triage_report["findings"]] == ["12", "14"]


@pytest.mark.parametrize(
    ("read_only", "kept"), [(True, "no_action_needed"), (False, "resolved_by_retry")]
)
@pytest.mark.asyncio
async def test_a_turns_retry_claim_is_kept_only_when_the_turn_may_retry(
    monkeypatch, read_only, kept
):
    first = _report(_finding("12", cause="false_alarm", status="no_action_needed"))
    retried = _report(_finding("12", status="resolved_by_retry"))

    result = await _stream_turn(monkeypatch, "triage-chat-mode", read_only, first, retried)

    assert result.triage_report is not None
    assert result.triage_report["findings"][0]["status"] == kept


def _at_the_byte_bound() -> dict[str, Any]:
    [case] = [
        case for case in _shared_cases() if case["name"] == "unicode_report_at_the_byte_bound"
    ]
    report = _case_report(case)
    assert triage_report_bytes(report) == MAX_TRIAGE_REPORT_BYTES
    return report


def test_an_accepted_report_travels_on_at_its_submitted_size():
    report = _at_the_byte_bound()

    accepted = accepted_triage_report(report, read_only=True, label="x")

    assert accepted is not None
    submitted = submitted_triage_report(accepted)
    assert submitted == report
    assert triage_report_bytes(submitted) == MAX_TRIAGE_REPORT_BYTES
    # The read model's defaults alone would push it past the bound.
    assert triage_report_bytes(accepted.model_dump(mode="json")) > MAX_TRIAGE_REPORT_BYTES
    assert accepted_triage_report(submitted, read_only=True, label="x") is not None


@pytest.mark.asyncio
async def test_a_report_at_the_byte_bound_survives_the_trace_the_turn_and_the_diagnosis(
    monkeypatch,
):
    from qdash.api.lib.sse import sse_event
    from qdash.api.services.agent import pi_chat

    report = _at_the_byte_bound()
    tool = "qdash_submit_triage_report"

    async def stream(request, config, **_: Any):
        yield sse_event("tool_start", {"id": "r1", "tool": tool, "args": {}})
        yield sse_event(
            "tool_end", {"id": "r1", "tool": tool, "is_error": False, "triage_report": report}
        )
        yield sse_event("result", {"blocks": [{"type": "text", "content": ""}]})

    monkeypatch.setattr(pi_chat, "stream", stream)
    _execution()
    _flagged_tasks()

    # No chat runner: the turn runs through run_triage_chat and its ToolTrace.
    response = await _trigger(ExecutionTriageService())
    await _settle()

    doc = _stored(response.evaluation_id)
    assert doc.status == RunTriageStatus.COMPLETED, doc.error
    assert doc.report is not None
    assert len(doc.report.findings) == len(report["findings"])
    assert doc.report.overall_summary == report["overall_summary"]
    # The answer was blank, so the summary is rendered from the report.
    assert doc.summary is not None
    assert doc.summary.startswith("## Triage Summary")


class TestStorableParameters:
    @pytest.mark.parametrize(
        "parameters",
        [
            {"bad": float("nan")},
            {"bad": float("inf")},
            {"sweep": [1.0, float("-inf")]},
            {"bad": 2**53},
            {"bad": -(2**53)},
            {"bad": 2**63 - 1},
            {"bad": -(2**63)},
            {"bad": 1e20},
            {"bad": 2.0**53},
            {"nested": {"deeper": [{"bad": 10**30}]}},
        ],
    )
    def test_a_number_the_tool_cannot_carry_exactly_is_refused(self, parameters):
        report = _report(
            _finding(
                "46",
                status="action_proposed",
                proposed_action={
                    "kind": "run_task",
                    "task_name": "CheckRabi",
                    "parameters": parameters,
                    "rationale": "r",
                },
            )
        )

        with pytest.raises(TriageReportRejectedError, match="parameters cannot be stored"):
            validate_triage_report(report, read_only=True)

    def test_the_safe_integer_bounds_and_ordinary_numbers_are_kept(self):
        parameters = {"min": -(2**53 - 1), "max": 2**53 - 1, "f": 7.1e9, "ok": True, "x": None}
        report = _report(
            _finding(
                "46",
                status="action_proposed",
                proposed_action={
                    "kind": "run_task",
                    "task_name": "CheckRabi",
                    "parameters": parameters,
                    "rationale": "r",
                },
            )
        )

        submitted = validate_triage_report(report, read_only=True)

        assert submitted.findings[0].proposed_action is not None
        assert submitted.findings[0].proposed_action.parameters == parameters


class TestProposedActionTarget:
    def _rendered(self, **action: Any) -> str:
        finding = _finding(
            "46",
            status="action_proposed",
            primary_task_id="spec-46",
            proposed_action={"rationale": "r", **action},
        )
        return findings_markdown(TriageReport.model_validate(_report(finding)))

    def test_a_reanalysis_names_its_task_result_else_the_findings_primary(self):
        own = self._rendered(kind="reanalyze_result", task_id="spec-46b", task_name="Ignored")
        fallback = self._rendered(kind="reanalyze_result", task_id="  ", task_name="Ignored")

        assert "`reanalyze_result` [spec-46b](/task-results/spec-46b): r" in own
        assert "`reanalyze_result` [spec-46](/task-results/spec-46): r" in fallback
        assert "Ignored" not in own + fallback

    def test_a_run_names_its_task(self):
        rendered = self._rendered(kind="run_task", task_name="CheckRabi", task_id="spec-46b")

        assert "- **Proposed action**: `run_task` `CheckRabi`: r" in rendered


def test_a_task_id_with_a_trailing_newline_is_never_linked():
    report = TriageReport.model_validate(_report(_finding("12", primary_task_id="cr-46\n")))

    markdown = findings_markdown(report)

    assert "](/task-results/cr-46" not in markdown
    assert "`cr-46`" in markdown
