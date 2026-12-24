"""A diagnosis's tool trace: ordered, matched by call, bounded, and free of secrets."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from qdash.api.services.agent.runtime_presentation import evaluation_for_chat
from qdash.api.services.triage_tool_trace import (
    MAX_FIGURE_PATH_CHARS,
    MAX_FIGURES_PER_STEP,
    MAX_TOOL_STEPS,
    MAX_TOOL_TRACE_BYTES,
    MAX_TRIAGE_CONTEXT_BYTES,
    REDACTED,
    TRIAGE_CONTEXT_TOOL,
    TRIAGE_REPORT_TOOL,
    ToolTrace,
    bounded_args,
    bounded_tool_trace,
    bounded_triage_context,
    sanitize,
)
from qdash.datamodel.execution_triage import (
    ExecutionTriageEvaluationSummary,
    ExecutionTriageToolStep,
)
from qdash.datamodel.triage_report import (
    MAX_TRIAGE_REPORT_BYTES,
    TriageCause,
    TriageFindingStatus,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _start(trace: ToolTrace, tool: str, call_id: str | None = None, **data: Any) -> None:
    trace.apply("tool_start", {"tool": tool, "id": call_id, "label": tool.title(), **data})


def _end(trace: ToolTrace, tool: str, call_id: str | None = None, **data: Any) -> None:
    trace.apply("tool_end", {"tool": tool, "id": call_id, "is_error": False, **data})


def test_steps_keep_start_order_and_end_by_call_id_with_durations():
    clock = _Clock()
    trace = ToolTrace(clock)
    _start(trace, "qdash_get_task_figures", "a")
    clock.now = 0.5
    _start(trace, "qdash_get_task_figures", "b")
    clock.now = 2.0
    _end(trace, "qdash_get_task_figures", "b", figures=["/fig/b.png", 3, ""])
    clock.now = 3.0
    _end(trace, "qdash_get_task_figures", "a", is_error=True)

    a, b = trace.steps
    assert (a.duration_ms, a.is_error, a.figures) == (3000, True, [])
    assert (b.duration_ms, b.is_error, b.figures) == (1500, False, ["/fig/b.png"])


def test_a_call_without_an_id_ends_the_oldest_running_call_of_its_tool():
    trace = ToolTrace(_Clock())
    _start(trace, "bash")
    _start(trace, "qdash_query")
    _end(trace, "qdash_query")

    assert trace.steps[0].duration_ms is None
    assert trace.steps[1].duration_ms == 0
    # Other SSE events are ignored.
    trace.apply("delta", {"text": "hello"})
    assert len(trace.steps) == 2


def test_only_the_first_successful_triage_context_is_kept():
    trace = ToolTrace(_Clock())
    _start(trace, TRIAGE_CONTEXT_TOOL, "1")
    _end(trace, TRIAGE_CONTEXT_TOOL, "1", is_error=True, triage_context={"bad": True})
    assert trace.triage_context is None
    _end(trace, TRIAGE_CONTEXT_TOOL, "2", triage_context={"qubits": [1]})
    _end(trace, TRIAGE_CONTEXT_TOOL, "3", triage_context={"qubits": [2]})
    # Another tool's context is never taken.
    _end(trace, "qdash_query", "4", triage_context={"qubits": [3]})

    assert trace.triage_context == {"qubits": [1]}


def _evaluate(
    trace: ToolTrace,
    call_id: str,
    record: dict[str, Any],
    call: str | None = None,
    **shown: Any,
) -> None:
    """One qcal_evaluate result as both adapters deliver it: the record goes to the recorder,
    and what it returns is merged into the evaluation the tool_end shows
    (``runtime_presentation.evaluation_for_chat``).
    """
    evaluation = evaluation_for_chat({"prompt": "p", **shown}, record, trace, call=call)
    _end(trace, "qcal_evaluate", call_id, evaluation=evaluation)


def test_each_evaluation_reads_its_own_record_and_stores_nothing():
    trace = ToolTrace(_Clock())
    _start(trace, "qcal_evaluate", "e1")
    _start(trace, "qcal_evaluate", "e2")
    # They end in the other order than they started; each still reads its own record.
    _evaluate(
        trace,
        "e2",
        {"task_id": "t-2", "evaluation": {"diagnosis": {"success": True}}},
        model="m/two",
    )
    _evaluate(trace, "e1", {"task_id": "t-1", "evaluation": {"model": "m/one"}}, fallback=True)

    first, second = (step.evaluation for step in trace.steps)
    assert first is not None
    assert second is not None
    assert (first.task_id, first.model, first.fallback) == ("t-1", "m/one", True)
    assert (second.task_id, second.model, second.success) == ("t-2", "m/two", True)
    # The record key is the trace's own; it is not part of the stored summary.
    assert "trace_record" not in first.model_dump()


def test_an_evaluation_whose_tool_end_names_no_record_gets_no_verdict():
    trace = ToolTrace(_Clock())
    trace.record({"task_id": "t-1"})
    _start(trace, "qcal_evaluate", "e1")
    _end(trace, "qcal_evaluate", "e1", evaluation={"prompt": "p"})

    evaluation = trace.steps[0].evaluation
    assert evaluation is not None
    assert evaluation.task_id is None


def test_a_turn_keeps_its_first_steps_only():
    trace = ToolTrace(_Clock())
    for index in range(MAX_TOOL_STEPS + 5):
        _start(trace, "qdash_query", str(index))
        _end(trace, "qdash_query", str(index))

    assert len(trace.steps) == MAX_TOOL_STEPS
    # Every call is counted, also those past the kept steps.
    assert trace.call_count == MAX_TOOL_STEPS + 5


def test_an_untraced_calls_end_never_closes_an_open_call_of_the_same_tool():
    clock = _Clock()
    trace = ToolTrace(clock)
    for index in range(MAX_TOOL_STEPS - 1):
        _start(trace, "qdash_query", f"done-{index}")
        _end(trace, "qdash_query", f"done-{index}")
    _start(trace, "qdash_query", "kept")
    # Past the cap: counted, never traced.
    _start(trace, "qdash_query", "omitted")
    clock.now = 1.0
    _end(trace, "qdash_query", "omitted")

    assert trace.steps[-1].duration_ms is None
    clock.now = 4.0
    _end(trace, "qdash_query", "kept")
    assert trace.steps[-1].duration_ms == 4000
    assert trace.call_count == MAX_TOOL_STEPS + 1


def test_args_are_redacted_cut_and_previewed():
    args = bounded_args(
        {"Authorization": "Bearer x", "nested": {"api_key": "k", "keep": 1}, "code": "y" * 3000}
    )
    assert args is not None
    assert args["Authorization"] == "[redacted]"
    assert args["nested"] == {"api_key": "[redacted]", "keep": 1}
    assert isinstance(args["code"], str)
    assert args["code"].endswith("[truncated 1000]")

    assert bounded_args(None) is None
    assert bounded_args(["a"]) == {"value": ["a"]}
    big = bounded_args({f"k{index}": "v" * 1500 for index in range(10)})
    assert big is not None
    assert big["truncated"] is True
    assert isinstance(big["preview"], str)


def test_a_triage_context_over_the_bound_or_not_an_object_is_dropped():
    assert bounded_triage_context({"a": 1}) == {"a": 1}
    assert bounded_triage_context([1]) is None
    assert bounded_triage_context({"a": "x" * MAX_TRIAGE_CONTEXT_BYTES}) is None


def test_the_triage_context_bound_counts_utf8_bytes_not_characters():
    # 70,000 characters, 210,000 bytes in UTF-8.
    multibyte = {"note": "あ" * 70_000}
    assert len(json.dumps(multibyte, ensure_ascii=False)) < MAX_TRIAGE_CONTEXT_BYTES
    assert bounded_triage_context(multibyte) is None
    assert bounded_triage_context({"note": "あ" * 60_000}) is not None


def test_nested_secrets_in_a_triage_context_are_redacted():
    context = bounded_triage_context(
        {
            "qubits": [{"wiring": {"api_key": "k-1", "note": "Authorization: Bearer abc.def"}}],
            "links": {"execution": "http://qdash/execution/x?token=t-123&chip=64Q"},
            "echo": "used owner-token to read",
        },
        secrets=("owner-token",),
    )

    assert context is not None
    text = json.dumps(context)
    for secret in ("k-1", "abc.def", "t-123", "owner-token"):
        assert secret not in text
    assert context["qubits"][0]["wiring"]["api_key"] == REDACTED
    assert context["links"]["execution"].endswith(f"token={REDACTED}&chip=64Q")
    assert context["echo"] == f"used {REDACTED} to read"


# Assembled at run time so the source holds no literal curl auth header for leak scanners.
AUTH_HEADER = "Authorization"


def curl_command(*headers: str, url: str = "$URL") -> str:
    """``curl -H '<header>' ... <url>``, one ``-H`` per header."""
    return " ".join(["curl", *(f"-H '{header}'" for header in headers), url])


def test_credentials_in_command_and_code_arguments_are_redacted():
    args = bounded_args(
        {
            "command": curl_command(f"{AUTH_HEADER}: Bearer sk-live-1", "X-API-Key: xk-2"),
            "code": 'fetch(url, {headers: {"CF-Access-Client-Secret": "cf-3"}})\npassword=pw-4',
            "note": "Bearer tok-5 then api_key=ak-6",
        },
        secrets=("owner-token",),
    )

    text = json.dumps(args)
    for secret in ("sk-live-1", "xk-2", "cf-3", "pw-4", "tok-5", "ak-6"):
        assert secret not in text
    assert args is not None
    assert "curl -H" in str(args["command"])
    assert sanitize("plain text, no secret") == "plain text, no secret"


def test_the_turns_access_token_is_redacted_before_a_long_argument_is_cut():
    trace = ToolTrace(_Clock(), secrets=("owner-token",))
    # The token straddles the cut: redacted first, so no prefix of it survives.
    _start(trace, "bash", "1", args={"command": "x" * 1995 + "owner-token" + "y" * 10})

    args = trace.steps[0].args
    assert args is not None
    command = args["command"]
    assert "owner-to" not in str(command)
    assert "[reda" in str(command)


def test_an_alternate_runners_trace_is_sanitized_and_bounded():
    noisy = ExecutionTriageToolStep(
        tool="bash",
        label="L" * 1000,
        args={"command": "echo owner-token", "headers": {"Authorization": "Bearer x"}},
        figures=["/fig/" + "a" * 5000] * (MAX_FIGURES_PER_STEP + 10),
        evaluation=ExecutionTriageEvaluationSummary(model="m" * 1000, status="token=abc"),
    )

    [step] = bounded_tool_trace([noisy], secrets=("owner-token",))

    assert len(step.label) == 200
    assert step.args == {"command": f"echo {REDACTED}", "headers": {"Authorization": REDACTED}}
    assert len(step.figures) == MAX_FIGURES_PER_STEP
    assert all(len(path) <= MAX_FIGURE_PATH_CHARS for path in step.figures)
    assert step.evaluation is not None
    assert step.evaluation.model == "m" * 200
    assert step.evaluation.status == f"token={REDACTED}"


def test_an_alternate_runners_oversized_trace_keeps_what_fits():
    many = [
        ExecutionTriageToolStep(tool="qdash_query", args={"q": "あ" * 1_900})
        for _ in range(MAX_TOOL_STEPS + 50)
    ]

    kept = bounded_tool_trace(many)

    assert 0 < len(kept) <= MAX_TOOL_STEPS
    size = len(
        json.dumps([step.model_dump(mode="json") for step in kept], ensure_ascii=False).encode()
    )
    assert size <= MAX_TOOL_TRACE_BYTES


COOKIE_HEADER = "Cookie: session=SYNTHETIC_ONE; auth=SYNTHETIC_TWO"
QUOTED_PASSWORDS = (
    'password="SYNTHETIC_FIRST SYNTHETIC_SECOND"',
    "password='SYNTHETIC_FIRST; SYNTHETIC_SECOND'",
    '{"password": "SYNTHETIC_FIRST SYNTHETIC_SECOND"}',
    "Authorization: 'Bearer SYNTHETIC_FIRST SYNTHETIC_SECOND'",
)
SYNTHETIC = ("SYNTHETIC_ONE", "SYNTHETIC_TWO", "SYNTHETIC_FIRST", "SYNTHETIC_SECOND")


def _leaks(value: object) -> list[str]:
    text = json.dumps(value, ensure_ascii=False)
    return [secret for secret in SYNTHETIC if secret in text]


def test_a_cookie_header_is_redacted_whole():
    assert sanitize(COOKIE_HEADER) == f"Cookie: {REDACTED}"
    assert sanitize(f"Set-Cookie: {COOKIE_HEADER[8:]}\nnext line") == (
        f"Set-Cookie: {REDACTED}\nnext line"
    )
    # A quoted header stops at its closing quote.
    assert sanitize(f"curl -H '{COOKIE_HEADER}' $URL") == f"curl -H 'Cookie: {REDACTED}' $URL"


def test_a_quoted_credential_is_redacted_to_its_closing_quote():
    for text in QUOTED_PASSWORDS:
        assert _leaks(sanitize(text)) == [], text
    assert sanitize('password="a b" next') == f"password={REDACTED} next"


def test_cookies_and_quoted_passwords_never_reach_a_stored_triage_context():
    context = bounded_triage_context(
        {"notes": [COOKIE_HEADER, *QUOTED_PASSWORDS], "nested": {"cmd": COOKIE_HEADER}}
    )
    assert context is not None
    assert _leaks(context) == []


def test_cookies_and_quoted_passwords_never_reach_a_stored_tool_trace():
    steps = [
        ExecutionTriageToolStep(
            tool="bash",
            label=COOKIE_HEADER,
            args={"command": f"curl -H '{COOKIE_HEADER}' $URL", "code": text},
            figures=[f"/fig?{COOKIE_HEADER}"],
            evaluation=ExecutionTriageEvaluationSummary(status=text),
        )
        for text in QUOTED_PASSWORDS
    ]
    kept = bounded_tool_trace(steps)
    assert len(kept) == len(QUOTED_PASSWORDS)
    assert _leaks([step.model_dump() for step in kept]) == []


def test_compound_credential_names_in_a_code_mode_argument_are_redacted():
    # Assembled at run time so the source holds no literal credential field for leak scanners.
    fields = ["auth" + "Token", "access" + "Token", "api" + "Key", "client" + "Secret"]
    fields += ["user" + "Password", "aws_access" + "_key", "private" + "Key", "db" + "Credential"]
    body = ", ".join(f'"{field}":"SYNTHETIC_{index}"' for index, field in enumerate(fields))
    code = f"const response = await fetch(url, {{ body: JSON.stringify({{{body}}}) }});"

    trace = ToolTrace(_Clock())
    _start(trace, "codemode", "1", args={"code": code})
    [kept] = bounded_tool_trace([ExecutionTriageToolStep(tool="codemode", args={"code": code})])

    for args in (trace.steps[0].args, kept.args):
        assert args is not None
        shown = str(args["code"])
        assert "SYNTHETIC_" not in shown, shown
        assert f'"{fields[0]}":{REDACTED}' in shown
    # A count such as total_tokens is not a credential.
    assert sanitize("total_tokens: 30") == "total_tokens: 30"


def test_a_restart_replays_the_turn_into_a_fresh_trace():
    trace = ToolTrace(_Clock())
    _start(trace, TRIAGE_CONTEXT_TOOL, "a")
    _end(trace, TRIAGE_CONTEXT_TOOL, "a", triage_context={"run": 1})
    _start(trace, "qcal_evaluate", "b")
    _evaluate(trace, "b", {"task_id": "t-1"}, call="entry:5")
    _start(trace, "qdash_query", "c")  # still open when the stream restarts

    trace.apply("restart", {})
    # The replay reports the same evaluation again under the same durable call.
    _start(trace, TRIAGE_CONTEXT_TOOL, "a")
    _end(trace, TRIAGE_CONTEXT_TOOL, "a", triage_context={"run": 2})
    _start(trace, "qcal_evaluate", "b")
    _evaluate(trace, "b", {"task_id": "t-1"}, call="entry:5")
    _start(trace, "qdash_query", "c")
    _end(trace, "qdash_query", "c")

    assert [step.tool for step in trace.steps] == [
        TRIAGE_CONTEXT_TOOL,
        "qcal_evaluate",
        "qdash_query",
    ]
    assert trace.call_count == 3
    assert trace.triage_context == {"run": 2}
    evaluation = trace.steps[1].evaluation
    assert evaluation is not None
    assert evaluation.task_id == "t-1"
    assert all(step.duration_ms is not None for step in trace.steps)


def _task_ids(trace: ToolTrace) -> list[str | None]:
    return [step.evaluation.task_id for step in trace.steps if step.evaluation is not None]


def test_a_replay_without_durable_calls_never_hands_a_record_to_a_later_evaluation():
    trace = ToolTrace(_Clock())
    _start(trace, "qcal_evaluate", "a")
    _evaluate(trace, "a", {"task_id": "task-a"})

    trace.apply("restart", {})
    _start(trace, "qcal_evaluate", "a")
    _evaluate(trace, "a", {"task_id": "task-a"})
    _start(trace, "qcal_evaluate", "b")
    _evaluate(trace, "b", {"task_id": "task-b"})

    assert _task_ids(trace) == ["task-a", "task-b"]


def test_a_replay_with_durable_calls_reads_each_record_by_its_call():
    trace = ToolTrace(_Clock())
    _start(trace, "qcal_evaluate", "a")
    _evaluate(trace, "a", {"task_id": "task-a"}, call="entry:1")
    # A replay reports the record again, possibly before the restart reaches the trace.
    replayed = trace.record({"task_id": "task-a"}, "entry:1")

    trace.apply("restart", {})
    _start(trace, "qcal_evaluate", "a")
    _end(trace, "qcal_evaluate", "a", evaluation={"prompt": "p", **(replayed or {})})
    _start(trace, "qcal_evaluate", "b")
    _evaluate(trace, "b", {"task_id": "task-b"}, call="entry:2")
    # Mixed: a later evaluation without a durable call still reads only its own record.
    _start(trace, "qcal_evaluate", "c")
    _evaluate(trace, "c", {"task_id": "task-c"})

    assert _task_ids(trace) == ["task-a", "task-b", "task-c"]


def _report(subject_id: str = "46", **finding: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "findings": [
            {
                "subject": {"kind": "qubit", "id": subject_id},
                "cause": "device",
                "status": "no_action_needed",
                "confidence": "high",
                "summary": "Bare resonator without punch-out.",
                "evidence": "Vertical bare line; no mapping response.",
                "next_step": "Exclude the qubit.",
                **finding,
            }
        ],
    }


def test_the_last_accepted_triage_report_is_kept():
    trace = ToolTrace(_Clock())
    _end(trace, TRIAGE_REPORT_TOOL, "1", is_error=True, triage_report=_report("1"))
    assert trace.triage_report is None
    _end(trace, TRIAGE_REPORT_TOOL, "2", triage_report=_report("46"))
    _end(trace, TRIAGE_REPORT_TOOL, "3", triage_report=_report("47"))
    # A later refused submission, or another tool's report, never replaces an accepted one.
    _end(trace, TRIAGE_REPORT_TOOL, "4", triage_report=_report("48", cause="telegraph_noise"))
    _end(trace, TRIAGE_REPORT_TOOL, "5", triage_report=[_report("49")])
    _end(trace, TRIAGE_REPORT_TOOL, "6", triage_report=_report("50", status="action_proposed"))
    _end(trace, "qdash_query", "7", triage_report=_report("51"))

    assert trace.triage_report is not None
    [finding] = trace.triage_report.findings
    assert finding.subject.id == "47"
    assert (finding.cause, finding.status) == (TriageCause.DEVICE, "no_action_needed")


def test_a_restart_forgets_the_triage_report():
    trace = ToolTrace(_Clock())
    _end(trace, TRIAGE_REPORT_TOOL, "1", triage_report=_report())
    trace.apply("restart", {})
    assert trace.triage_report is None


def test_an_oversized_report_is_refused_by_its_compact_utf8_size():
    trace = ToolTrace(_Clock())
    _end(trace, TRIAGE_REPORT_TOOL, "1", triage_report=_report("46"))
    oversized = _report("47")
    # Extra fields are ignored by the schema but still count toward the byte bound.
    oversized["padding"] = "あ" * (MAX_TRIAGE_REPORT_BYTES // 3 + 1)
    _end(trace, TRIAGE_REPORT_TOOL, "2", triage_report=oversized)

    assert trace.triage_report is not None
    assert trace.triage_report.findings[0].subject.id == "46"


def test_credentials_in_a_triage_report_are_redacted():
    trace = ToolTrace(_Clock(), secrets=("live-token",))
    report = _report(
        status="action_proposed",
        cause="parameter",
        evidence="Authorization: Bearer abc.def seen with live-token",
        proposed_action={
            "kind": "run_task",
            "task_name": "CheckResonatorQubitMapping",
            "parameters": {"api_token": "t-1", "readout_power_db": -5},
            "rationale": "Telegraph noise at the current readout power.",
        },
    )
    _end(trace, TRIAGE_REPORT_TOOL, "1", triage_report=report)

    assert trace.triage_report is not None
    [finding] = trace.triage_report.findings
    assert "abc.def" not in finding.evidence
    assert "live-token" not in finding.evidence
    assert finding.proposed_action is not None
    assert finding.proposed_action.parameters == {"api_token": REDACTED, "readout_power_db": -5}


def test_a_read_only_turn_keeps_its_valid_report_over_a_later_retry_claim(caplog):
    trace = ToolTrace(_Clock())
    _end(trace, TRIAGE_REPORT_TOOL, "1", triage_report=_report("46"))
    # The Agent passed mode auto_recover to the tool, so the tool accepted the claim; the turn
    # ran no retry, so the trace refuses it, by the same rule the services apply.
    retried = _report("46", status="resolved_by_retry", cause="parameter")
    with caplog.at_level(logging.WARNING, logger="uvicorn.app"):
        _end(trace, TRIAGE_REPORT_TOOL, "2", triage_report=retried)

    assert trace.triage_report is not None
    [finding] = trace.triage_report.findings
    assert finding.status == TriageFindingStatus.NO_ACTION_NEEDED
    assert "Triage turn: refused a submitted triage report" in caplog.text
    assert "resolved_by_retry, but this triage runs no retry" in caplog.text


def test_a_turn_that_may_retry_keeps_a_report_resolved_by_retry():
    trace = ToolTrace(_Clock(), allow_retry_resolution=True)
    _end(trace, TRIAGE_REPORT_TOOL, "1", triage_report=_report("46"))
    retried = _report("46", status="resolved_by_retry", cause="parameter")
    _end(trace, TRIAGE_REPORT_TOOL, "2", triage_report=retried)

    assert trace.triage_report is not None
    assert trace.triage_report.findings[0].status == TriageFindingStatus.RESOLVED_BY_RETRY


_SHARED_CASES = (
    Path(__file__).resolve().parents[4]
    / "packages"
    / "pi-qdash"
    / "tests"
    / "fixtures"
    / "credential-redaction-cases.json"
)


@pytest.mark.parametrize(
    ("text", "expected"), json.loads(_SHARED_CASES.read_text(encoding="utf-8"))["cases"]
)
def test_credentials_in_text_are_redacted_as_pi_qdash_redacts_them(text, expected):
    assert sanitize({"evidence": text}) == {"evidence": expected}


def test_integers_mongodb_cannot_store_are_kept_as_text_in_args_and_context():
    big = 10**20
    args = bounded_args({"n": big, "ok": 5, "flag": True, "l": [-(2**63) - 1, -(2**63)]})
    context = bounded_triage_context({"qubits": [{"value": 2**64, "edge": 2**63 - 1}]})

    assert args == {
        "n": "100000000000000000000",
        "ok": 5,
        "flag": True,
        "l": ["-9223372036854775809", -(2**63)],
    }
    assert context == {"qubits": [{"value": "18446744073709551616", "edge": 2**63 - 1}]}
    trace = ToolTrace(_Clock())
    _start(trace, "qdash_query", "1", args={"limit": big})
    assert trace.steps[0].args == {"limit": "100000000000000000000"}
    [kept] = bounded_tool_trace(trace.steps)
    assert kept.args == {"limit": "100000000000000000000"}
