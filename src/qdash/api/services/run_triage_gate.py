"""The deterministic gate of a post-run triage: which task results need the Agent's attention.

Pure and fast: it reads task results QDash already recorded and calls nothing. A run the gate
does not flag is never sent to a model. The rules come from completed spectroscopy runs on
two chips, where they caught most downstream failures without flagging clean qubits:

- ``TASK_FAILED_CODE_EXCEPTION``: a failed task whose error is not a postprocess validation
  (for example ``KeyError: 'fig'``). Retrying cannot help, so it is ``do_not_retry``.
- ``TASK_FAILED_VALIDATION``: a failed task whose postprocess rejected the result
  (``PostprocessValidationError``): low margin, a poor fit, a missing metric.
- ``BORDERLINE_QUBIT_SPEC``: a completed ``CheckQubitSpectroscopy`` with
  ``f01_quality_level`` of 2 or less.
- ``BORDERLINE_WINDOW_EDGE``: a completed ``CheckQubitSpectroscopy`` or
  ``CheckControlAmplitude`` whose ``coarse_qubit_frequency`` lies within 5 MHz of the qubit
  frequency window it searched (its own inputs, or the window an earlier task of the qubit
  used or published).
- ``BORDERLINE_AMP_SATURATED``: a completed ``CheckControlAmplitude`` whose
  ``coarse_control_amplitude`` reached the ceiling (0.99 or more).

Flags are grouped by qubit, in the order the tasks ran, so the Agent sees a cascade (a
borderline spectroscopy, then the Chevron that failed on it) rather than isolated symptoms.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

QUBIT_SPECTROSCOPY = "CheckQubitSpectroscopy"
CONTROL_AMPLITUDE = "CheckControlAmplitude"
FREQUENCY_WINDOW = "CheckQubitFrequencyWindow"
VALIDATION_ERROR = "PostprocessValidationError"

BORDERLINE_QUALITY_LEVEL = 2
WINDOW_EDGE_GHZ = 0.005
SATURATED_AMPLITUDE = 0.99
# Absorbs float noise in frequencies stored on a 5 MHz grid.
_EPSILON = 1e-9
DETAIL_LIMIT = 200
_TRUNCATION_MARK = "... (truncated)"


class TriageReason(StrEnum):
    """Why the gate flagged a task result."""

    TASK_FAILED_CODE_EXCEPTION = "TASK_FAILED_CODE_EXCEPTION"
    TASK_FAILED_VALIDATION = "TASK_FAILED_VALIDATION"
    BORDERLINE_QUBIT_SPEC = "BORDERLINE_QUBIT_SPEC"
    BORDERLINE_WINDOW_EDGE = "BORDERLINE_WINDOW_EDGE"
    BORDERLINE_AMP_SATURATED = "BORDERLINE_AMP_SATURATED"


@dataclass(frozen=True)
class GateTaskResult:
    """What the gate reads of one task result."""

    task_id: str
    task_name: str
    qid: str
    status: str
    message: str = ""
    stack_trace: str = ""
    input_parameters: Mapping[str, Any] = field(default_factory=dict)
    output_parameters: Mapping[str, Any] = field(default_factory=dict)
    start_at: datetime | None = None


@dataclass(frozen=True)
class TriageFlag:
    """One reason one task result needs attention."""

    task_id: str
    task_name: str
    qid: str
    reason: TriageReason
    detail: str
    do_not_retry: bool = False


@dataclass(frozen=True)
class QidCascade:
    """The flags of one qubit, in the order its tasks ran."""

    qid: str
    flags: tuple[TriageFlag, ...]

    @property
    def recoverable(self) -> bool:
        """Whether any flag of the qubit is one a retry might fix."""
        return any(not flag.do_not_retry for flag in self.flags)


@dataclass(frozen=True)
class TriageGateResult:
    """Every flag of a run, grouped by qubit in the order each qubit was first flagged."""

    cascades: tuple[QidCascade, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.cascades

    @property
    def flags(self) -> list[TriageFlag]:
        return [flag for cascade in self.cascades for flag in cascade.flags]

    @property
    def flagged_task_ids(self) -> list[str]:
        return list(dict.fromkeys(flag.task_id for flag in self.flags))

    @property
    def flagged_count(self) -> int:
        """Task results flagged, each counted once however many rules it matched."""
        return len(self.flagged_task_ids)

    @property
    def flagged_qids(self) -> list[str]:
        return [cascade.qid for cascade in self.cascades]

    @property
    def recoverable_qids(self) -> list[str]:
        """Qubits with at least one flag a retry might fix (not only code exceptions)."""
        return [cascade.qid for cascade in self.cascades if cascade.recoverable]

    @property
    def recoverable_task_names(self) -> list[str]:
        """The tasks a bounded retry of the recoverable qubits may run, in flag order."""
        return list(
            dict.fromkeys(
                flag.task_name
                for cascade in self.cascades
                if cascade.recoverable
                for flag in cascade.flags
                if not flag.do_not_retry
            )
        )


def evaluate_triage_gate(results: Sequence[GateTaskResult]) -> TriageGateResult:
    """Flag the failed and borderline task results of one run, grouped by qubit."""
    ordered = [
        result
        for _, result in sorted(
            enumerate(results),
            key=lambda item: (_sort_time(item[1].start_at), item[0]),
        )
    ]
    windows: dict[str, tuple[float, float]] = {}
    by_qid: dict[str, list[TriageFlag]] = {}
    for result in ordered:
        window = _window_of(result.input_parameters) or windows.get(result.qid)
        flags = _flags_of(result, window)
        if flags:
            by_qid.setdefault(result.qid, []).extend(flags)
        learned = _learned_window(result)
        if learned is not None:
            windows[result.qid] = learned
    return TriageGateResult(
        cascades=tuple(QidCascade(qid=qid, flags=tuple(flags)) for qid, flags in by_qid.items())
    )


def _flags_of(result: GateTaskResult, window: tuple[float, float] | None) -> list[TriageFlag]:
    status = result.status.lower()
    if status == "failed":
        if is_validation_failure(result):
            return [_flag(result, TriageReason.TASK_FAILED_VALIDATION, _failure_detail(result))]
        return [
            _flag(
                result,
                TriageReason.TASK_FAILED_CODE_EXCEPTION,
                _failure_detail(result),
                do_not_retry=True,
            )
        ]
    if status != "completed":
        return []
    flags: list[TriageFlag] = []
    outputs = result.output_parameters
    if result.task_name == QUBIT_SPECTROSCOPY:
        level = parameter_value(outputs, "f01_quality_level")
        if level is not None and level <= BORDERLINE_QUALITY_LEVEL:
            flags.append(
                _flag(
                    result,
                    TriageReason.BORDERLINE_QUBIT_SPEC,
                    f"f01_quality_level={_format(level)} (<= {BORDERLINE_QUALITY_LEVEL})",
                )
            )
    if result.task_name in (QUBIT_SPECTROSCOPY, CONTROL_AMPLITUDE) and window is not None:
        frequency = parameter_value(outputs, "coarse_qubit_frequency")
        if frequency is not None:
            low, high = window
            edge = min(abs(frequency - low), abs(frequency - high))
            if edge <= WINDOW_EDGE_GHZ + _EPSILON:
                flags.append(
                    _flag(
                        result,
                        TriageReason.BORDERLINE_WINDOW_EDGE,
                        (
                            f"coarse_qubit_frequency={_format(frequency)} GHz is "
                            f"{edge * 1000:.1f} MHz from the window "
                            f"[{_format(low)}, {_format(high)}] GHz"
                        ),
                    )
                )
    if result.task_name == CONTROL_AMPLITUDE:
        amplitude = parameter_value(outputs, "coarse_control_amplitude")
        if amplitude is not None and amplitude >= SATURATED_AMPLITUDE - _EPSILON:
            flags.append(
                _flag(
                    result,
                    TriageReason.BORDERLINE_AMP_SATURATED,
                    f"coarse_control_amplitude={_format(amplitude)} (>= {SATURATED_AMPLITUDE})",
                )
            )
    return flags


def is_validation_failure(result: GateTaskResult) -> bool:
    """Whether a failed task was rejected by its postprocess rather than by a code error.

    The executor records the traceback of the error, which names
    ``PostprocessValidationError`` for a rejected result; the message alone is the rejection
    text and does not say so.
    """
    return VALIDATION_ERROR in result.stack_trace or VALIDATION_ERROR in result.message


def _failure_detail(result: GateTaskResult) -> str:
    """The line that names the error: the traceback's last line, else the message's first."""
    lines = [line.strip() for line in result.stack_trace.strip().splitlines() if line.strip()]
    if lines and lines[-1] != _TRUNCATION_MARK and not is_validation_failure(result):
        return lines[-1][:DETAIL_LIMIT]
    first = (result.message.strip().splitlines() or [""])[0]
    return first[:DETAIL_LIMIT] or "no error message recorded"


def _flag(
    result: GateTaskResult, reason: TriageReason, detail: str, *, do_not_retry: bool = False
) -> TriageFlag:
    return TriageFlag(
        task_id=result.task_id,
        task_name=result.task_name,
        qid=result.qid,
        reason=reason,
        detail=detail,
        do_not_retry=do_not_retry,
    )


def _learned_window(result: GateTaskResult) -> tuple[float, float] | None:
    """The window a task used or published, which later tasks of its qubit searched in."""
    if result.task_name == FREQUENCY_WINDOW and result.status.lower() == "completed":
        published = _window_of(result.output_parameters)
        if published is not None:
            return published
    if result.task_name in (QUBIT_SPECTROSCOPY, FREQUENCY_WINDOW):
        return _window_of(result.input_parameters)
    return None


def _window_of(parameters: Mapping[str, Any]) -> tuple[float, float] | None:
    low = parameter_value(parameters, "qubit_frequency_window_min")
    high = parameter_value(parameters, "qubit_frequency_window_max")
    if low is None or high is None or low >= high:
        return None
    return low, high


def parameter_value(parameters: Mapping[str, Any], name: str) -> float | None:
    """A numeric parameter, whether stored as a snapshot (``{"value": ...}``) or bare."""
    value = parameters.get(name)
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _format(value: float) -> str:
    return f"{value:g}" if value != int(value) else str(int(value))


def _sort_time(value: datetime | None) -> float:
    return value.timestamp() if value is not None else float("-inf")


__all__ = [
    "GateTaskResult",
    "QidCascade",
    "TriageFlag",
    "TriageGateResult",
    "TriageReason",
    "evaluate_triage_gate",
    "is_validation_failure",
    "parameter_value",
]
