"""Exceptions raised when a metric script worker run fails."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash.api.metric_runtime.types import DiagnosticDict


class MetricRuntimeError(Exception):
    """Base class of executor failures."""

    def __init__(
        self,
        message: str,
        *,
        diagnostics: list[DiagnosticDict] | None = None,
        log: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.diagnostics = diagnostics or []
        self.log = log


class QueueFullError(MetricRuntimeError):
    """No worker slot became free in time."""


class RunnerUnavailableError(MetricRuntimeError):
    """The metric runner cannot be reached or did not take the job; nothing ran."""


class WorkerFailure(MetricRuntimeError):
    """The worker timed out, exceeded its output bound or exited without a result."""


class ScriptFailure(MetricRuntimeError):
    """The script itself failed (compile error, policy violation, invalid declaration)."""
