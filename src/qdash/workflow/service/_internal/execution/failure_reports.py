"""Keep the failure text of a step's target results within a MongoDB-safe size.

A step's results for every target land in one execution document, which MongoDB
caps at 16 MiB. A failure repeated over a 1,024-qubit step (a lost worker chunk,
a batch that failed MUX by MUX) would otherwise store the same message and
traceback per target and per call. Sizes are counted in UTF-8 bytes, as BSON
stores strings, so multi-byte text such as Japanese is bounded too. Full
tracebacks stay in the worker logs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from qdash.workflow.service._internal.types import (
        StageResultsMap,
        TargetCallSummaryDict,
        TargetResultsMap,
    )

# Bounds on one stored failure message and one stored traceback.
MAX_ERROR_BYTES: Final = 1_024
MAX_ERROR_DETAILS_BYTES: Final = 8_192
# Bound on the failure text of every target of one step result together.
REPORT_TEXT_BUDGET_BYTES: Final = 1024 * 1024
# A message up to this size is stored whole on every target while the budget lasts.
SHORT_ERROR_BYTES: Final = 256
# A longer message repeated on a later target, or one that no longer fits whole,
# keeps this much of its head (a repeat also points to the target storing it whole).
REPEATED_ERROR_HEAD_BYTES: Final = 120

# What a message or traceback becomes once the budget is spent; their size is
# reserved up front, so the whole report stays within the budget. A report with so
# many fields that even the markers would not fit uses the shorter pairs.
_OMISSION_MARKERS: Final = (
    ("[omitted: report size limit]", "[details omitted: report size limit; see the worker logs]"),
    ("[omitted]", "[omitted]"),
    ("", ""),
)


def utf8_safe(text: str) -> str:
    """``text`` with any lone surrogate escaped, so it encodes as UTF-8 and BSON.

    Python decodes undecodable file names and output with surrogate escapes; BSON
    rejects them, which would fail the whole step's record.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8")
    return text


def utf8_size(text: str) -> int:
    """The size of ``text`` in UTF-8 bytes, as BSON stores it."""
    return len(utf8_safe(text).encode("utf-8"))


def bounded_utf8(text: str, limit: int) -> str:
    """``text`` cut to about ``limit`` UTF-8 bytes, keeping its head and its tail.

    The cut never splits a multi-byte character, and a lone surrogate is escaped.
    """
    text = utf8_safe(text)
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    keep = max(limit // 2 - 32, 1)
    head = data[:keep].decode("utf-8", "ignore")
    tail = data[-keep:].decode("utf-8", "ignore")
    omitted = len(data) - utf8_size(head) - utf8_size(tail)
    return f"{head}\n... [{omitted} bytes omitted] ...\n{tail}"


def _head_utf8(text: str, limit: int) -> str:
    """The first ``limit`` UTF-8 bytes of ``text``, without splitting a character."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", "ignore") + "..."


def _text_fields(summaries: Iterable[Any]) -> tuple[int, int]:
    """How many messages and tracebacks ``summaries`` hold, targets and calls together."""
    errors = details = 0
    for summary in summaries:
        if not isinstance(summary, Mapping) or not isinstance(summary.get("calls"), list):
            continue
        for record in (summary, *summary["calls"]):
            errors += isinstance(record.get("error"), str)
            details += isinstance(record.get("error_details"), str)
    return errors, details


class _Compactor:
    """Replaces repeated failure text with references, within a byte budget.

    The first target that stores a long message or a traceback keeps it; later
    targets keep a short reference to it. Text is stored while it fits in the
    budget less the space reserved for one omission marker per field; a field
    that no longer fits becomes that marker, so the report never exceeds the
    budget.
    """

    def __init__(self, budget: int, summaries: Iterable[Any]) -> None:
        errors, details = _text_fields(summaries)

        def reserved(markers: tuple[str, str]) -> int:
            return errors * utf8_size(markers[0]) + details * utf8_size(markers[1])

        markers = next(pair for pair in _OMISSION_MARKERS if reserved(pair) <= budget)
        self.error_omitted, self.details_omitted = markers
        self.available = budget - reserved(markers)
        self.used = 0
        self.error_owner: dict[str, str] = {}
        self.details_owner: dict[str, str] = {}

    def _store(self, candidates: list[str], omitted: str) -> str:
        """The first candidate that still fits in the budget, else ``omitted``."""
        for candidate in candidates:
            size = utf8_size(candidate)
            if self.used + size <= self.available:
                self.used += size
                return candidate
        return omitted

    def error(self, target: str, text: str) -> str:
        text = utf8_safe(text)
        owner = self.error_owner.setdefault(text, target)
        head = _head_utf8(text, REPEATED_ERROR_HEAD_BYTES)
        if owner == target:
            candidates = [text, head]
        else:
            pointer = f"{head} (same error as target {owner})"
            candidates = [text, pointer] if utf8_size(text) <= SHORT_ERROR_BYTES else [pointer]
        return self._store(candidates, self.error_omitted)

    def details(self, target: str, text: str) -> str:
        text = utf8_safe(text)
        owner = self.details_owner.setdefault(text, target)
        candidates = [text] if owner == target else [f"Same details as target {owner}."]
        return self._store(candidates, self.details_omitted)

    def target(self, target: str, summary: TargetCallSummaryDict) -> TargetCallSummaryDict:
        if not isinstance(summary, Mapping) or not isinstance(summary.get("calls"), list):
            return summary
        compacted: dict[str, Any] = dict(summary)
        if "error" in summary:
            compacted["error"] = self.error(target, summary["error"])
        if "error_details" in summary:
            compacted["error_details"] = self.details(target, summary["error_details"])
        calls: list[Any] = []
        for call in summary["calls"]:
            entry: dict[str, Any] = dict(call)
            if isinstance(entry.get("error"), str):
                entry["error"] = self.error(target, entry["error"])
            if isinstance(entry.get("error_details"), str):
                entry["error_details"] = self.details(target, entry["error_details"])
            calls.append(entry)
        compacted["calls"] = calls
        return cast("TargetCallSummaryDict", compacted)


def compact_failure_reports(
    results: Mapping[str, TargetCallSummaryDict], *, budget: int = REPORT_TEXT_BUDGET_BYTES
) -> TargetResultsMap:
    """``results`` with repeated failure text referenced and the rest within ``budget`` bytes.

    Results without failures are returned unchanged.
    """
    compactor = _Compactor(budget, results.values())
    return {target: compactor.target(target, summary) for target, summary in results.items()}


def compact_stage_failure_reports(
    results: StageResultsMap, *, budget: int = REPORT_TEXT_BUDGET_BYTES
) -> StageResultsMap:
    """:func:`compact_failure_reports` over every stage of a step, sharing one budget."""
    compactor = _Compactor(
        budget, (summary for targets in results.values() for summary in targets.values())
    )
    return {
        stage: {target: compactor.target(target, summary) for target, summary in targets.items()}
        for stage, targets in results.items()
    }
