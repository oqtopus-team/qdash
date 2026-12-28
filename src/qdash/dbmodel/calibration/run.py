"""Persistence model for runs: one record per launch, written before the launch.

The startup migration ``rename-calibration-run-collections-v1`` moves the runs an earlier
release stored under another collection name here, before the API or a worker of this release
reads them. All runs must be in one collection: a retry looked up in one of two could launch
a run the other already holds.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.launch_origin import ReportedLaunchOrigin  # noqa: TC001 - Pydantic field
from qdash.datamodel.run import (
    CalibrationRunKind,
    CalibrationRunStatus,
    CalibrationRunTrigger,
    RunAdmission,
    RunAssociation,
    RunFlowEndState,
)
from qdash.datamodel.run_triage import RunTriageState  # noqa: TC001 - Pydantic field
from qdash.dbmodel.odm import Document

RUN_COLLECTION = "calibration_runs"
# The unique index of the run scope (see ``RunDocument.idempotency_scope``).
RUN_SCOPE_INDEX = "run_idempotency_scope_unique"
# The unique index runs were keyed by before they had a scope. It is no longer declared, so it
# is not created again; on a database that still has it, it is harmless, because every run
# recorded without a calibration session is keyed by its own action. The optional
# ``python -m qdash.dbmodel.migration prepare-run-scope`` removes it.
LEGACY_SESSION_KEY_INDEX = "project_id_1_calibration_session_id_1_idempotency_key_1"
# Ordered keys of the two indexes above, as ``index_information()`` reports them.
RUN_SCOPE_INDEX_KEYS = (("project_id", 1), ("idempotency_scope", 1))
LEGACY_SESSION_KEY_INDEX_KEYS = (
    ("project_id", 1),
    ("calibration_session_id", 1),
    ("idempotency_key", 1),
)
# A launch reports back within seconds; a run still ``dispatching`` after this, or a
# reservation still pending after this, belongs to a request that may have died.
RUN_DISPATCH_STALE_AFTER = timedelta(minutes=5)


class RunDocument(Document):
    """One run, recorded before its launch: the authority for retrying and carrying it out.

    Identity and retry: ``run_id`` is unique. A run recorded by this release is found by a
    retry through ``idempotency_scope``, unique per project: for a request's key it is
    derived from the signed-in user and the key, never from the calibration session, so a
    retry finds the run whether or not it joined a session and whether or not that session
    still exists. ``request_hash`` is what a retry must repeat; for a request that named a
    calibration session it includes that session, so the same key with another session is a
    different request. A run recorded before scopes existed has none and is found by its
    original scope, ``(project_id, calibration_session_id, idempotency_key)``.

    Launch: ``dispatch_token`` names the attempt that holds the launch; only that attempt
    settles it, and only a flow run presenting it can bind the run (``flow_run_id``), once.
    ``admission`` says whether that attempt may be carried out. Once dispatched, the run's
    step executions are the executions of the project and chip whose
    ``note.calibration_run_id`` is ``run_id``, or, for runs recorded before that note existed,
    whose ``note.flow_run_id`` is ``flow_run_id``.

    Grouping: ``calibration_session_id`` is the calibration session the run belongs to, or
    None for a run recorded without one. None of the above depends on it, so the association
    can change form later without rewriting how a run is retried or carried out.

    A run the worker found unrecorded (a scheduled flow run) is inserted by the worker when
    the flow starts, already ``dispatched``, with IDs derived from its flow run, so a Prefect
    retry of the same flow run finds it instead of adding another.
    """

    run_id: str
    project_id: str
    # The calibration session the run belongs to; None for a run that joins none. Every run
    # recorded before runs could stand alone has one.
    calibration_session_id: str | None = None
    # How the run joined its session (``none`` for a run without one); None for a run
    # recorded before this was stored.
    association: RunAssociation | None = None
    chip_id: str
    run_kind: CalibrationRunKind = CalibrationRunKind.SPEC
    trigger: CalibrationRunTrigger = CalibrationRunTrigger.API
    # What the run launched: the workflow name, the spec name, or the task and target.
    run_name: str = ""
    # For an agent action's run: the agent session and the action that dispatched it.
    agent_session_id: str | None = None
    action_id: str | None = None
    # The key as the caller sent it (or as QDash generated it, ``srv-``; or derived from the
    # flow run, ``flow-run:``, or the action, ``agent-action:``). Shown, never looked up alone.
    idempotency_key: str
    # What a retry is found by, unique in the project: ``key:<digest of user and key>`` for a
    # request's key, ``flow-run:<id>`` for a run the worker recorded, ``agent-action:<id>``
    # for an agent action. None for a run recorded before scopes existed.
    idempotency_scope: str | None = None
    request_hash: str
    requested_by: str
    # How the caller said it started the run (client reported, never verified); None when it
    # reported nothing. ``requested_by`` stays the user the request authenticated.
    reported_origin: ReportedLaunchOrigin | None = None
    status: CalibrationRunStatus = CalibrationRunStatus.DISPATCHING
    dispatch_token: str
    # The calibration session reservation of the attempt that holds ``dispatch_token``, or
    # None for a run that joins no session. The attempt launches only after removing that
    # reservation, so a run still ``dispatching`` whose reservation is pending or was cleared
    # by a close was never launched.
    reservation_id: str | None = None
    # Whether the attempt that holds ``dispatch_token`` may be carried out: written
    # ``pending`` with a reservation and ``admitted`` once the reservation was finalized, or
    # ``admitted`` at once for a run without one. The worker reads it here, never from the
    # session. None for a run recorded before it was stored, whose admission is read from its
    # session's pending reservations as it was then.
    admission: RunAdmission | None = None
    attempts: int = 1
    # The spec's name, only for ``run_kind`` ``spec``; ``run_name`` names every kind. The field
    # keeps the name it is stored under.
    pipeline_name: str = ""
    backend_name: str = ""
    flow_run_id: str | None = None
    # The execution QDash pre-created for the first step; None when pre-creation failed.
    execution_id: str | None = None
    # The dispatch response, returned unchanged to a retry of the same request.
    response: dict[str, Any] | None = None
    error: str = ""
    # The normalized spec QDash validated for the attempt that holds the launch: the exact
    # request, so the audit can compare requested and executed run parameters. None for runs
    # recorded before it was stored.
    spec: dict[str, Any] | None = None
    # For a run started from a stored calibration plan: the plan, the review digest
    # the request approved, and the approved review content itself, so the audit keeps what
    # was approved after the plan expires or is deleted. None for runs started from a spec.
    plan_id: str | None = None
    review_digest: str | None = None
    approved_plan: dict[str, Any] | None = None
    # The decision of the session this run carries out, named by the request; None when the
    # request named none (every run recorded before decisions existed).
    decision_id: str | None = None
    # How the flow run in ``flow_run_id`` ended as a whole, once QDash read a terminal Prefect
    # state for it; None while it may still run, and for a run never observed. Written once,
    # for the flow run it names, and never inferred from the step executions or the time.
    flow_end_state: RunFlowEndState | None = None
    flow_end_observed_at: datetime | None = None
    # The post-run Agent triage the run was launched with (or started by hand); None for a
    # run without one. Only its ``status`` transitions claim work, so one API process runs it.
    triage: RunTriageState | None = None
    requested_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """MongoDB collection settings."""

        name = RUN_COLLECTION
        indexes: ClassVar = [
            IndexModel([("run_id", ASCENDING)], unique=True),
            IndexModel(
                [("project_id", ASCENDING), ("idempotency_scope", ASCENDING)],
                name=RUN_SCOPE_INDEX,
                unique=True,
                partialFilterExpression={"idempotency_scope": {"$type": "string"}},
            ),
            # A retry of a run recorded before scopes existed is found by its original scope.
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("calibration_session_id", ASCENDING),
                    ("requested_at", ASCENDING),
                ]
            ),
            # The Execution list finds the run a step execution belongs to by its flow run.
            IndexModel([("project_id", ASCENDING), ("flow_run_id", ASCENDING)]),
            IndexModel(
                [("project_id", ASCENDING), ("agent_session_id", ASCENDING)],
                sparse=True,
            ),
            # The lifecycle sweep finds the runs whose triage waits for their flow run.
            IndexModel([("triage.status", ASCENDING)], sparse=True),
        ]
