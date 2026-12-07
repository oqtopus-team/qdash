"""A diagnosis's tool trace: ordered, matched by call, bounded, and free of secrets."""

from __future__ import annotations

import json
from typing import Any

from qdash.api.services.triage_tool_trace import (
    MAX_FIGURE_PATH_CHARS,
    MAX_FIGURES_PER_STEP,
    MAX_TOOL_STEPS,
    MAX_TOOL_TRACE_BYTES,
    MAX_TRIAGE_CONTEXT_BYTES,
    REDACTED,
    TRIAGE_CONTEXT_TOOL,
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


def test_evaluation_records_are_read_in_order_and_store_nothing():
    trace = ToolTrace(_Clock())
    assert trace.record({"task_id": "t-1", "evaluation": {"model": "m/one"}}) is None
    trace.record({"task_id": "t-2", "evaluation": {"diagnosis": {"success": True}}})
    _start(trace, "qcal_evaluate", "e1")
    _start(trace, "qcal_evaluate", "e2")
    _end(trace, "qcal_evaluate", "e1", evaluation={"prompt": "p", "fallback": True})
    _end(trace, "qcal_evaluate", "e2", evaluation={"prompt": "p", "model": "m/two"})

    first, second = (step.evaluation for step in trace.steps)
    assert first is not None
    assert second is not None
    assert (first.task_id, first.model, first.fallback) == ("t-1", "m/one", True)
    assert (second.task_id, second.model, second.success) == ("t-2", "m/two", True)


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
