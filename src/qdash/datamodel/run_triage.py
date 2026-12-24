"""Post-run Agent triage: an opt-in review of a run's failed and borderline tasks.

A run launched with ``triage.enabled`` keeps a ``RunTriageState`` on its record. When its
flow run ends, QDash evaluates a deterministic gate over the run's task results; only a run
the gate flags opens an Agent chat, so a clean run costs no model call. ``triage_only`` reads,
evaluates figures, and reanalyzes offline; ``auto_recover`` also gets a bounded agent session
scoped to the qubits the gate considers recoverable.

A triage's verdict is kept twice: as the Agent's Markdown ``summary`` and, when the Agent
submitted one with ``qdash_submit_triage_report``, as a structured ``report`` (see
``qdash.datamodel.triage_report``). Lists of runs carry the triage without its report
(``RunTriageListItem``); one run's read carries it whole.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic field type
from enum import StrEnum

from pydantic import BaseModel, Field

from qdash.datamodel.triage_report import TriageReport  # noqa: TC001 - Pydantic field


class RunTriageMode(StrEnum):
    """What a triage may do.

    ``triage_only``: read results, evaluate figures, and reanalyze offline; never measure.
    ``auto_recover``: also retry the recoverable qubits, inside a bounded agent session.
    """

    TRIAGE_ONLY = "triage_only"
    AUTO_RECOVER = "auto_recover"


class RunTriageStatus(StrEnum):
    """Where a run's triage is.

    ``pending``: waiting for the run's flow run to end. ``evaluating_gate``: claimed by one API
    process, which evaluates the gate. ``skipped_clean``: nothing was flagged, or the run was
    cancelled or crashed, so no Agent turn ran. ``running``: the Agent chat is working.
    ``completed``: the chat ended and its summary is recorded. ``failed``: the triage could not
    run or ended with an error.
    """

    PENDING = "pending"
    EVALUATING_GATE = "evaluating_gate"
    SKIPPED_CLEAN = "skipped_clean"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


# A triage in one of these states may be started again by hand.
SETTLED_TRIAGE_STATUSES = frozenset(
    {RunTriageStatus.SKIPPED_CLEAN, RunTriageStatus.COMPLETED, RunTriageStatus.FAILED}
)


class RunTriageConfig(BaseModel):
    """The triage a run was launched with."""

    enabled: bool = Field(default=False, description="Triage the run once its flow run ends")
    mode: RunTriageMode = Field(
        default=RunTriageMode.TRIAGE_ONLY,
        description=(
            "triage_only reads, evaluates, and reanalyzes offline without measuring; "
            "auto_recover may also retry recoverable qubits in a bounded agent session"
        ),
    )
    max_retries_per_qubit: int = Field(
        default=1, ge=1, le=3, description="Retries auto_recover may spend on one qubit"
    )
    max_total_retries: int = Field(
        default=4, ge=1, le=16, description="Retries auto_recover may spend on the whole run"
    )


class RunTriageListItem(BaseModel):
    """A run's triage as lists of runs show it: everything but its structured report."""

    config: RunTriageConfig
    status: RunTriageStatus = RunTriageStatus.PENDING
    attempt_id: str | None = Field(
        default=None,
        description=(
            "The claim that runs the triage now, set when it is claimed; every later write "
            "of that attempt requires it, so a stale attempt never overwrites a newer one"
        ),
    )
    flagged_count: int = Field(default=0, description="Task results the gate flagged")
    flagged_qids: list[str] = Field(default_factory=list)
    flagged_task_ids: list[str] = Field(default_factory=list)
    triggered_by: str | None = Field(
        default=None,
        description="The user the triage runs as and whose Agent chat holds it",
    )
    chat_session_id: str | None = Field(
        default=None, description="The Agent chat session the triage ran in"
    )
    agent_session_id: str | None = Field(
        default=None, description="The bounded agent session of an auto_recover triage"
    )
    summary: str | None = Field(default=None, description="The Agent's final triage summary")
    error: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class RunTriageState(RunTriageListItem):
    """A run's triage: its configuration, where it is, and what it found."""

    report: TriageReport | None = Field(
        default=None,
        description=(
            "The structured report the Agent submitted with qdash_submit_triage_report: one "
            "finding per flagged qubit or coupling. Unset when it submitted none; the summary "
            "then holds the whole verdict"
        ),
    )
