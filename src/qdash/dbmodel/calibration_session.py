"""Persistence models for calibration sessions and their decisions.

Runs are ``qdash.dbmodel.run.RunDocument``; ``CalibrationPipelineRunDocument`` is its earlier
name, kept for the code and tests that use it.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic resolves this runtime annotation
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (  # noqa: TC001 - Pydantic field types
    AgentDecisionAssessment,
    AgentDecisionNextAction,
    AgentModelIdentity,
)
from qdash.datamodel.calibration_session import (
    CalibrationChildReservation,
    CalibrationDecisionOutcome,
    CalibrationExperimentStage,
    CalibrationSessionCloseOrigin,
    CalibrationSessionOrigin,
    CalibrationSessionStatus,
)
from qdash.dbmodel.odm import Document
from qdash.dbmodel.run import RunDocument


class CalibrationSessionDocument(Document):
    """One calibration objective on one chip.

    Agent sessions name it in ``AgentSessionDocument.calibration_session_id``; runs name it
    in ``RunDocument.calibration_session_id``. Neither is copied here: the session record holds
    only its admission control (the count and the reservations), its close, and, for an
    automatic session, when QDash last checked whether its work ended.
    """

    calibration_session_id: str
    project_id: str
    chip_id: str
    objective: str
    # Output parameters the experiment comparison shows, in order; empty shows every numeric
    # output parameter. Sessions recorded before this field existed declare none.
    tracked_parameters: list[str] = Field(default_factory=list)
    # The signed-in user who created it, from the request's authentication.
    created_by: str
    status: CalibrationSessionStatus = CalibrationSessionStatus.OPEN
    # ``automatic`` when QDash created it for a run started without a session ID. Every
    # session recorded before this field existed was created by a person: ``manual``.
    origin: CalibrationSessionOrigin = CalibrationSessionOrigin.MANUAL
    # Raised, on the condition that the session is open, before every run or agent session is
    # started in it. Closing compares it with the value its check of the children read, so a
    # child started meanwhile makes the close fail instead of being hidden by it.
    child_count: int = 0
    # Children counted by the update above whose request has not finished writing them: added
    # with the count, removed by that request once the child's record exists. A close is
    # refused while a recent one is pending, and clears the rest in its own update.
    pending_children: list[CalibrationChildReservation] = Field(default_factory=list)
    # Reservations of agent sessions whose start was finalized: pushed by the same update that
    # removes the reservation, so a reservation is either pending, finalized (listed here), or
    # cleared by a close, and an agent session's admission is read from this record.
    admitted_reservation_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    closed_at: datetime | None = None
    closed_by: str | None = None
    # ``automatic`` when QDash closed it because its work ended; None for an open session and
    # for one closed before this was recorded, which a person closed.
    close_origin: CalibrationSessionCloseOrigin | None = None
    closing_note: str = ""
    # Runs whose dispatch outcome was unknown when the session was closed; the person who
    # closed it stated that they checked them.
    closed_with_unknown_runs: list[str] = Field(default_factory=list)
    # Agent sessions whose start was reserved long ago and never recorded when the session was
    # closed; the person who closed it acknowledged them. One recorded later stays ``pending``
    # admission, is rejected, and never operates.
    closed_with_unknown_starts: list[CalibrationChildReservation] = Field(default_factory=list)
    # When QDash last checked whether an open automatic session's work has ended; the check
    # visits the least recently checked sessions first. None until it was first checked.
    lifecycle_checked_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """MongoDB collection settings."""

        name = "calibration_sessions"
        indexes: ClassVar = [
            IndexModel([("calibration_session_id", ASCENDING)], unique=True),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("created_at", DESCENDING),
                ]
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("created_by", ASCENDING),
                    ("created_at", DESCENDING),
                ]
            ),
            # The automatic close visits open automatic sessions, least recently checked first.
            IndexModel(
                [
                    ("status", ASCENDING),
                    ("origin", ASCENDING),
                    ("lifecycle_checked_at", ASCENDING),
                ]
            ),
        ]


# The run record, under the name it had when every run was a pipeline run.
CalibrationPipelineRunDocument = RunDocument


class RequestedParameterChange(BaseModel):
    """One run parameter a decision asks a task to use, as the recorder stated it."""

    task_name: str
    call_id: str | None = None
    parameter: str
    value: bool | int | float | str | None = None
    previous: bool | int | float | str | None = None


class CalibrationExperimentPlan(BaseModel):
    """The experiment a decision proposes: candidate identity, stage, target, and changes."""

    candidate_id: str
    stage: CalibrationExperimentStage
    target: str
    requested_changes: list[RequestedParameterChange] = Field(default_factory=list)


class CalibrationConclusion(BaseModel):
    """What a concluding decision recommends; a statement of its recorder."""

    outcome: CalibrationDecisionOutcome
    recommended_candidate_id: str | None = None


class CalibrationDecisionDocument(Document):
    """One decision in a calibration session's audit, shaped like an agent session decision.

    The same audit semantics as ``AgentDecisionDocument``: the recorder's assessment,
    interpretation, and chosen next step, with references to evidence that QDash checked
    belongs to the session and a frozen ``evidence_snapshot`` of what its records said then.
    Evidence here is the session's own: its pipeline runs, task results on its chip, and its
    earlier decisions. ``experiment`` states the run a decision proposes before it is
    dispatched; a pipeline run started with ``decision_id`` records which decision it carries
    out. ``conclusion`` states a final recommendation. Records are append-only; a correction
    supersedes an earlier decision. A decision grants nothing and changes no session state.
    """

    decision_id: str
    project_id: str
    calibration_session_id: str
    chip_id: str
    idempotency_key: str
    request_hash: str
    recorded_by: str
    recorded_at: datetime = Field(default_factory=now)
    session_status_at_record: str
    assessment: AgentDecisionAssessment | None = None
    interpretation: str
    next_action: AgentDecisionNextAction
    next_detail: str = ""
    evidence_run_ids: list[str] = Field(default_factory=list)
    evidence_task_ids: list[str] = Field(default_factory=list)
    evidence_decision_ids: list[str] = Field(default_factory=list)
    supersedes_decision_id: str | None = None
    experiment: CalibrationExperimentPlan | None = None
    conclusion: CalibrationConclusion | None = None
    # What QDash's records said about the cited evidence when the decision was recorded.
    evidence_snapshot: dict[str, Any] = Field(default_factory=dict)
    # The model the client host reported; client reported, not verified.
    model: AgentModelIdentity | None = None
    # Position in the session's decision quota; unique per session, so a quota race is decided
    # by the insert itself.
    quota_slot: int

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """MongoDB collection settings."""

        name = "calibration_decisions"
        indexes: ClassVar = [
            IndexModel([("decision_id", ASCENDING)], unique=True),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("calibration_session_id", ASCENDING),
                    ("idempotency_key", ASCENDING),
                ],
                unique=True,
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("calibration_session_id", ASCENDING),
                    ("recorded_at", ASCENDING),
                ]
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("calibration_session_id", ASCENDING),
                    ("quota_slot", ASCENDING),
                ],
                unique=True,
            ),
        ]
