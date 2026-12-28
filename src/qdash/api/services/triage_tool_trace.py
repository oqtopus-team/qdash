"""The evidence a diagnosis's Agent turn worked from, read off the turn's SSE events.

A :class:`ToolTrace` folds the turn's ``tool_start`` and ``tool_end`` events into an ordered
trace of tool calls, and keeps the context ``qdash_build_execution_triage_context`` returned
(the runtime forwards it on that call's ``tool_end`` as ``triage_context``) and the last valid
report ``qdash_submit_triage_report`` accepted (forwarded as ``triage_report``). It is also the
turn's evaluation recorder: it stores nothing, but reads each ``qcal_evaluate`` record for the
verdict the trace shows.

Before the evidence is stored, :func:`bounded_triage_context` and :func:`bounded_tool_trace`
sanitize it (secret-named keys, credentials inside strings, and the turn's own access token)
and only then bound it, in UTF-8 bytes, so it can be stored with the diagnosis and downloaded
for post-analysis whatever runner produced it.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue, TypeAdapter, ValidationError

from qdash.datamodel.execution_triage import (
    ExecutionTriageEvaluationSummary,
    ExecutionTriageToolStep,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from qdash.datamodel.triage_report import TriageReport

TRIAGE_CONTEXT_TOOL = "qdash_build_execution_triage_context"
TRIAGE_REPORT_TOOL = "qdash_submit_triage_report"
# Tool calls kept in one trace; a turn that makes more keeps its first ones and counts the rest.
MAX_TOOL_STEPS = 200
# Longest string argument kept; longer ones are cut and marked.
MAX_ARG_STRING_CHARS = 2_000
# Largest serialized arguments of one call kept in full, in UTF-8 bytes; larger keep a preview.
MAX_ARGS_BYTES = 8_000
# Largest serialized triage context kept, in UTF-8 bytes, as the runtime bounds it.
MAX_TRIAGE_CONTEXT_BYTES = 200_000
# Largest serialized trace kept, in UTF-8 bytes; the steps past it are dropped.
MAX_TOOL_TRACE_BYTES = 1_000_000
MAX_FIGURES_PER_STEP = 50
MAX_FIGURE_PATH_CHARS = 1_000
MAX_SHORT_TEXT_CHARS = 200
# The field of a tool_end's evaluation that names its record in the trace (see ToolTrace.record).
RECORD_KEY_FIELD = "trace_record"
REDACTED = "[redacted]"
# The integers MongoDB stores: signed 64-bit.
MIN_STORED_INT = -(2**63)
MAX_STORED_INT = 2**63 - 1

_SECRET_KEY = re.compile(
    r"token|password|passwd|secret|authorization|api[_-]?key|credential|cookie", re.IGNORECASE
)
# Start of an ASCII word, as pi-qdash's JavaScript ``\b`` has it: a credential written right after
# Japanese text, which Python's ``\b`` counts as the same word, is found too.
WORD_START = r"(?<![A-Za-z0-9_])"
# Credentials written inside a string: headers, bearer tokens, key=value pairs, and URL userinfo.
# Group 1 is the kept prefix (the name and its separator); the value after it is replaced whole.
# A quoted value is matched to its closing quote, past escaped quotes, so spaces, semicolons,
# and \" inside it are redacted too.
# The first two forms are a quoted value inside text that was itself quoted: \\"value\\".
QUOTED_VALUE = (
    r"""(?:\\+"[^"\r\n]*"?|\\+'[^'\r\n]*'?"""
    r"""|"(?:[^"\\\r\n]|\\.)*"?|'(?:[^'\\\r\n]|\\.)*'?)"""
)
# A value replaced before keeps the bracket that closes the object or array around it.
BARE_VALUE = r"""(?:\[redacted\](?=[\]}])|[^\s"',;&]+)"""
VALUE_SEPARATOR = r"""\\*["']?\s*[:=]\s*"""


# A credential's name before an array or object, which holds its values.
_NAMED_BRACKET = re.compile(
    rf"{WORD_START}[A-Za-z0-9_]*(?:token|secrets?|passwords?|passwd|credentials?|authorization"
    rf"|cookies?|(?:api[ \t_-]*|access[_-]?|private[_-]?)keys?){VALUE_SEPARATOR}(?=[\[{{])",
    re.IGNORECASE,
)


def _bracket_end(text: str, start: int) -> int:
    """The end of the array or object at *start*, or of the text when it was cut before that.

    A bracket inside a quoted value does not count. A quote opens a value only where one may
    begin, so an apostrophe does not, and may be escaped, in JSON that was itself quoted.
    """
    depth = backslashes = 0
    quote: tuple[str, int] | None = None
    value_may_begin = True
    for index in range(start, len(text)):
        char = text[index]
        if char == "\\":
            backslashes += 1
            continue
        escapes, backslashes = backslashes, 0
        if quote is not None:
            opened, level = quote
            if char == opened and (escapes == level if level else escapes % 2 == 0):
                quote = None
            continue
        if char in "\"'" and value_may_begin:
            quote = (char, escapes)
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return index + 1
        if not char.isspace():
            value_may_begin = char in "[{,:"
    return len(text)


def _redact_named_brackets(text: str) -> str:
    """``text`` with every array and object under a credential's name replaced whole."""
    parts: list[str] = []
    position = 0
    while (match := _NAMED_BRACKET.search(text, position)) is not None:
        parts += [text[position : match.end()], REDACTED]
        position = _bracket_end(text, match.end())
    return "".join([*parts, text[position:]])


def _keep_prefix(match: re.Match[str]) -> str:
    return f"{match.group(1)}{REDACTED}"


def _is_basic_credential(token: str) -> bool:
    """Strict base64 decoding to UTF-8 text with a ``:`` (user:password); prose never does."""
    if len(token) % 4 != 0:
        return False
    try:
        return ":" in base64.b64decode(token, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False


def _basic(match: re.Match[str]) -> str:
    return f"{match.group(1)}{REDACTED}" if _is_basic_credential(match.group(2)) else match.group(0)


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    # A URL's userinfo password: scheme://user:password@host keeps the user and the host.
    (
        re.compile(
            rf"{WORD_START}([a-z][a-z0-9+.-]*://[^\s/?#@:]+:)[^\s/?#@]+(?=@)", re.IGNORECASE
        ),
        _keep_prefix,
    ),
    # A cookie header holds every cookie up to its closing quote or the end of the line.
    (
        re.compile(
            rf"""({WORD_START}(?:set-)?cookie{VALUE_SEPARATOR})(?:{QUOTED_VALUE}|[^\r\n"']+)""",
            re.IGNORECASE,
        ),
        _keep_prefix,
    ),
    # A Digest header's parameters (username="u", response="...") run to the end of the line.
    (
        re.compile(
            rf"""({WORD_START}(?:proxy-)?authorization{VALUE_SEPARATOR})"""
            rf"""(?:{QUOTED_VALUE}|digest\s+[^\r\n]*|(?:(?:bearer|basic|token)\s+)?{BARE_VALUE})""",
            re.IGNORECASE,
        ),
        _keep_prefix,
    ),
    (re.compile(rf"{WORD_START}(bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), _keep_prefix),
    # A Basic credential outside a header, kept unless it decodes to user:password.
    (
        re.compile(
            rf"{WORD_START}(basic\s+)([A-Za-z0-9+/]+={{0,2}})(?![A-Za-z0-9+/=])", re.IGNORECASE
        ),
        _basic,
    ),
    (
        re.compile(
            rf"""({WORD_START}(?:x-api-key|x-qdash-token|cf-access-client-secret"""
            rf"""|cf-access-client-id){VALUE_SEPARATOR})(?:{QUOTED_VALUE}|{BARE_VALUE})""",
            re.IGNORECASE,
        ),
        _keep_prefix,
    ),
    (
        re.compile(
            # A compound or camelCase name counts too: authToken, clientSecret, userPassword.
            rf"""({WORD_START}[A-Za-z0-9_]*(?:token|secret|password|passwd|api[_-]?key|"""
            rf"""access[_-]?key|private[_-]?key|credential){VALUE_SEPARATOR})(?:{QUOTED_VALUE}|{BARE_VALUE})""",
            re.IGNORECASE,
        ),
        _keep_prefix,
    ),
)
# Vendor tokens that carry no name before them, known by their prefix, also inside a longer
# identifier or right after a letter, and up to their last segment. Three prefixes also end ordinary
# words: after a letter, sk- needs a long key mixing cases and digits (task-<hex ID> has none),
# sk_test_ never counts, and hf_ needs a long first segment, a segment mixing letters and digits, or
# hyphens and capitals (chf_sweep_result_01 has none).
_BARE_KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}"
    r"|[rs]k_test_[A-Za-z0-9]{16,}[A-Za-z0-9_-]*)"
    r"|sk-(?:proj|ant|svcacct|or-v1)-[A-Za-z0-9_-]{16,}"
    r"|sk-(?=[a-z0-9]*[A-Z])(?=[A-Z0-9]*[a-z])(?=[A-Za-z]*[0-9])[A-Za-z0-9]{32,}"
    r"|[rs]k_live_[A-Za-z0-9]{16,}[A-Za-z0-9_-]*"
    r"|hf_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*"
    r"|hf_(?=(?:[A-Za-z0-9]+[_-])*(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{8}"
    r"|[A-Za-z0-9_]*-[A-Za-z0-9_-]*[A-Z]|[a-z0-9_]*[A-Z][A-Za-z0-9_]*-"
    r")[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}"
    r"|AIza[A-Za-z0-9_-]{20,}"
    r"|npm_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*"
    r"|xox[a-z]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
)
# pi-qdash applies the same patterns before a value leaves a tool
# (packages/pi-qdash/extensions/lib/query/credential-redaction.ts); the shared cases in
# packages/pi-qdash/tests/fixtures/credential-redaction-cases.json keep them in step.
_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def _redact_text(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    text = _redact_named_brackets(text)
    for pattern, replace in _SECRET_PATTERNS:
        text = pattern.sub(replace, text)
    return _BARE_KEY.sub(REDACTED, text)


def redact_secrets(text: str) -> str:
    """``text`` with credentials written inside it redacted.

    Covers URL userinfo passwords, authorization headers and bearer tokens, secret-named
    ``key=value`` and ``key: value`` pairs, and bare provider API keys.
    """
    return _redact_text(text, ())


def sanitize(value: Any, secrets: Iterable[str] = ()) -> Any:
    """``value`` with secret-named keys, credentials in strings, and ``secrets`` redacted."""
    known = tuple(secret for secret in secrets if secret)

    def walk(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                str(key): REDACTED if _SECRET_KEY.search(str(key)) else walk(child)
                for key, child in item.items()
            }
        if isinstance(item, (list, tuple)):
            return [walk(child) for child in item]
        if isinstance(item, str):
            return _redact_text(item, known)
        return item

    return walk(value)


def _cut(value: Any) -> Any:
    """``value`` with every string longer than ``MAX_ARG_STRING_CHARS`` cut and marked."""
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_cut(item) for item in value]
    if isinstance(value, str) and len(value) > MAX_ARG_STRING_CHARS:
        return f"{value[:MAX_ARG_STRING_CHARS]}… [truncated {len(value) - MAX_ARG_STRING_CHARS}]"
    return value


def _storable(value: Any) -> Any:
    """``value`` with every integer MongoDB cannot store (outside signed 64-bit) as a string.

    A tool's arguments or context may hold any JSON number; storing one past signed 64-bit
    would fail the whole diagnosis, so it is kept as its decimal text instead.
    """
    if isinstance(value, dict):
        return {key: _storable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_storable(item) for item in value]
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and not (MIN_STORED_INT <= value <= MAX_STORED_INT)
    ):
        return str(value)
    return value


def _head_bytes(text: str, limit: int) -> str:
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def bounded_args(args: Any, secrets: Iterable[str] = ()) -> dict[str, JsonValue] | None:
    """A call's arguments as kept in the trace: sanitized first, then cut, and JSON only.

    Arguments that are not an object are kept under ``value``; ones still over
    ``MAX_ARGS_BYTES`` once cut keep a serialized preview instead. An integer MongoDB cannot
    store is kept as its decimal text.
    """
    if args is None:
        return None
    safe = _cut(_storable(sanitize(args if isinstance(args, dict) else {"value": args}, secrets)))
    try:
        text = json.dumps(safe, ensure_ascii=False, default=str)
        parsed = _JSON_OBJECT.validate_python(json.loads(text))
    except (TypeError, ValueError, ValidationError):
        return {"unreadable": True}
    if len(text.encode("utf-8")) > MAX_ARGS_BYTES:
        return {"truncated": True, "preview": _head_bytes(text, MAX_ARGS_BYTES)}
    return parsed


def bounded_triage_context(value: Any, secrets: Iterable[str] = ()) -> dict[str, Any] | None:
    """The triage context as kept: sanitized, as a JSON object of at most 200 KB in UTF-8.

    An integer MongoDB cannot store is kept as its decimal text.
    """
    if not isinstance(value, dict):
        return None
    try:
        text = json.dumps(_storable(sanitize(value, secrets)), ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    if len(text.encode("utf-8")) > MAX_TRIAGE_CONTEXT_BYTES:
        return None
    parsed = json.loads(text)
    return parsed if isinstance(parsed, dict) else None


def _short(value: Any) -> str | None:
    return value[:MAX_SHORT_TEXT_CHARS] if isinstance(value, str) and value else None


def _bounded_evaluation(
    evaluation: ExecutionTriageEvaluationSummary | None, secrets: tuple[str, ...]
) -> ExecutionTriageEvaluationSummary | None:
    if evaluation is None:
        return None
    fields = sanitize(evaluation.model_dump(), secrets)
    return ExecutionTriageEvaluationSummary.model_validate(
        {key: _short(item) if isinstance(item, str) else item for key, item in fields.items()}
    )


def _bounded_step(
    step: ExecutionTriageToolStep, secrets: tuple[str, ...]
) -> ExecutionTriageToolStep:
    figures = [
        _redact_text(path, secrets)[:MAX_FIGURE_PATH_CHARS]
        for path in step.figures[:MAX_FIGURES_PER_STEP]
        if path
    ]
    return ExecutionTriageToolStep(
        tool=_short(_redact_text(step.tool, secrets)) or "unknown",
        label=_short(_redact_text(step.label, secrets)) or "",
        args=bounded_args(step.args, secrets),
        is_error=step.is_error,
        duration_ms=step.duration_ms,
        figures=figures,
        evaluation=_bounded_evaluation(step.evaluation, secrets),
    )


def bounded_tool_trace(
    steps: Iterable[ExecutionTriageToolStep], secrets: Iterable[str] = ()
) -> list[ExecutionTriageToolStep]:
    """The trace as kept: each step sanitized then bounded, at most ``MAX_TOOL_STEPS`` steps
    and ``MAX_TOOL_TRACE_BYTES`` serialized in UTF-8; the steps past either bound are dropped.
    """
    known = tuple(secret for secret in secrets if secret)
    kept: list[ExecutionTriageToolStep] = []
    total = 2  # the enclosing brackets
    for step in steps:
        if len(kept) >= MAX_TOOL_STEPS:
            break
        bounded = _bounded_step(step, known)
        size = _json_bytes(bounded.model_dump(mode="json")) + 1
        if total + size > MAX_TOOL_TRACE_BYTES:
            break
        kept.append(bounded)
        total += size
    return kept


def evaluation_summary(
    shown: dict[str, Any], record: dict[str, Any] | None
) -> ExecutionTriageEvaluationSummary:
    """What a ``qcal_evaluate`` call judged: the chat's summary, with its record's verdict."""
    evaluation = record.get("evaluation") if isinstance(record, dict) else None
    evaluation = evaluation if isinstance(evaluation, dict) else {}
    diagnosis = evaluation.get("diagnosis")
    diagnosis = diagnosis if isinstance(diagnosis, dict) else {}

    def answer(question: str, key: str) -> str | None:
        entry = diagnosis.get(question)
        return _short(entry.get(key)) if isinstance(entry, dict) else None

    fallback = shown.get("fallback", evaluation.get("fallback"))
    success = diagnosis.get("success")
    return ExecutionTriageEvaluationSummary(
        model=_short(shown.get("model")) or _short(evaluation.get("model")),
        fallback=fallback if isinstance(fallback, bool) else None,
        task_id=_short(record.get("task_id")) if isinstance(record, dict) else None,
        task_name=_short(record.get("task_name")) if isinstance(record, dict) else None,
        status=answer("calibration_diagnosis", "status"),
        outcome=answer("experimental_conclusion", "classification"),
        fit_reliability=answer("fit_reliability", "assessment"),
        success=success if isinstance(success, bool) else None,
    )


@dataclass
class _Running:
    index: int
    call_id: str | None
    tool: str
    started: float


class ToolTrace:
    """The tool calls of one turn, in the order they started, its triage context and report.

    ``triage_report`` is the last report a successful ``qdash_submit_triage_report`` call
    returned that the triage accepts (``accepted_triage_report``): a later accepted submission
    replaces an earlier one, a refused one does not. Unless ``allow_retry_resolution`` (a turn
    that may retry, with a recovery session), a report claiming ``resolved_by_retry`` is
    refused whatever ``mode`` the Agent passed the tool.

    ``secrets`` (the turn's access token) are redacted from every argument kept.
    ``call_count`` counts every call started, also those past ``MAX_TOOL_STEPS``.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        secrets: Iterable[str] = (),
        *,
        allow_retry_resolution: bool = False,
    ) -> None:
        self._clock = clock
        self._secrets = tuple(secret for secret in secrets if secret)
        self._allow_retry_resolution = allow_retry_resolution
        self.steps: list[ExecutionTriageToolStep] = []
        self.call_count = 0
        self.triage_context: dict[str, Any] | None = None
        self.triage_report: TriageReport | None = None
        self._running: list[_Running] = []
        # Evaluation records by the key ``record`` returned for them. The adapters merge that
        # return value into the evaluation the call's ``tool_end`` shows (as they do a stored
        # evaluation's ids), so each tool_end names its own record: nothing is paired by order.
        self._records: dict[str, dict[str, Any]] = {}
        self._unkeyed = 0

    # The turn's evaluation recorder (``pi_chat.EvaluationRecorder``): it reads, never stores.
    def record(self, record: dict[str, Any], call: str | None = None) -> dict[str, str] | None:
        """Keep ``record`` and return the key its call's ``tool_end`` will show.

        A durable ``call`` (the result's entry) names the call the same way in every replay,
        so a replay finds the record again under it. A record without one gets a key of its
        own, read once: a replayed or later call can never take it.
        """
        if call is not None and call != "":
            key = f"call:{call}"
        else:
            self._unkeyed += 1
            key = f"unkeyed:{self._unkeyed}"
        self._records[key] = record
        return {RECORD_KEY_FIELD: key}

    def _record_for(self, shown: dict[str, Any]) -> dict[str, Any] | None:
        key = shown.get(RECORD_KEY_FIELD)
        if not isinstance(key, str):
            return None
        # A durable record stays for a replay of its call; any other is read once.
        return self._records.get(key) if key.startswith("call:") else self._records.pop(key, None)

    def _restart(self) -> None:
        """The stream replays the turn from its start: forget what it folded so far."""
        self.steps = []
        self.call_count = 0
        self.triage_context = None
        self.triage_report = None
        self._running = []

    def finish(self, answer: str) -> None:
        del answer

    def apply(self, event: str, data: dict[str, Any]) -> None:
        """Fold one SSE event of the turn; events other than tool calls are ignored.

        ``restart`` (``chat.turn_runs`` reconnected and replays the turn) starts the trace
        over, so a replayed call is recorded and counted once.
        """
        if event == "restart":
            self._restart()
        elif event == "tool_start":
            self._start(data)
        elif event == "tool_end":
            self._end(data)

    def _start(self, data: dict[str, Any]) -> None:
        tool = data.get("tool")
        if not isinstance(tool, str):
            return
        self.call_count += 1
        if len(self.steps) >= MAX_TOOL_STEPS:
            return
        label = data.get("label")
        self.steps.append(
            ExecutionTriageToolStep(
                tool=tool,
                label=label if isinstance(label, str) else "",
                args=bounded_args(data.get("args"), self._secrets),
            )
        )
        call_id = data.get("id")
        self._running.append(
            _Running(
                index=len(self.steps) - 1,
                call_id=call_id if isinstance(call_id, str) and call_id else None,
                tool=tool,
                started=self._clock(),
            )
        )

    def _end(self, data: dict[str, Any]) -> None:
        tool = data.get("tool")
        shown = data.get("evaluation")
        # Read even when the call is not traced, so an unkeyed record does not linger.
        record = self._record_for(shown) if isinstance(shown, dict) else None
        if tool == TRIAGE_CONTEXT_TOOL and not data.get("is_error") and self.triage_context is None:
            self.triage_context = bounded_triage_context(data.get("triage_context"), self._secrets)
        if tool == TRIAGE_REPORT_TOOL and not data.get("is_error"):
            self._keep_report(data.get("triage_report"))
        running = self._match(data.get("id"), tool)
        if running is None:
            return
        self._running.remove(running)
        figures = [path for path in data.get("figures") or [] if isinstance(path, str) and path]
        step = self.steps[running.index]
        self.steps[running.index] = step.model_copy(
            update={
                "is_error": bool(data.get("is_error")),
                "duration_ms": round((self._clock() - running.started) * 1000),
                "figures": figures[:MAX_FIGURES_PER_STEP],
                "evaluation": evaluation_summary(shown, record)
                if isinstance(shown, dict)
                else None,
            }
        )

    def _keep_report(self, value: Any) -> None:
        """Keep a submitted report when the triage would accept it; else keep the earlier one.

        The same rule as the services (``accepted_triage_report``), so a turn that may not
        retry never trades a valid report for one claiming ``resolved_by_retry``.
        """
        # Imported here: the acceptance rule builds on this module's sanitizer.
        from qdash.api.services.triage_structured_report import accepted_triage_report

        report = accepted_triage_report(
            value,
            secrets=self._secrets,
            read_only=not self._allow_retry_resolution,
            label="Triage turn",
        )
        if report is not None:
            self.triage_report = report

    def _match(self, call_id: Any, tool: Any) -> _Running | None:
        """The open call a ``tool_end`` ends: by its ID when it has one, else by tool name.

        An ID no open call holds (a call past ``MAX_TOOL_STEPS``, never traced) ends nothing.
        """
        if isinstance(call_id, str) and call_id:
            return next((running for running in self._running if running.call_id == call_id), None)
        return next((running for running in self._running if running.tool == tool), None)


__all__ = [
    "MAX_TOOL_STEPS",
    "MAX_TOOL_TRACE_BYTES",
    "MAX_TRIAGE_CONTEXT_BYTES",
    "TRIAGE_CONTEXT_TOOL",
    "TRIAGE_REPORT_TOOL",
    "ToolTrace",
    "bounded_args",
    "bounded_tool_trace",
    "bounded_triage_context",
    "evaluation_summary",
    "sanitize",
]
