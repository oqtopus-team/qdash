"""Runs: one launch QDash records before it creates the flow run that carries it out.

A run is the durable record of one launch, whatever it launched (a saved workflow, a
calibration spec, a single task, or an agent action). It owns what makes the launch safe
to retry and to execute: the launch intent and its request hash, the idempotency scope a
retry is found by, the dispatch token of the attempt that holds the launch, the dispatch
outcome, the admission of that attempt, and the binding to the one flow run that carries it
out. The worker stamps the run's ID on every step execution, so the step executions in
``execution_history`` and ``task_result_history`` stay the measurement record and the run
says which launch they came from.

A run may also belong to a calibration session, which records the purpose it was started for
(``calibration_session_id``). That association is optional: a run without one is just as
valid, retryable, and bindable, and nothing about a run's guarantees is read from its
session. A session can stop new runs from joining it (a close); it can never invalidate a run
already admitted, and it never authorizes an operation.

The stored data keeps some earlier names: the collection is ``calibration_pipeline_runs``, and
a run of a spec recorded by an earlier release has the kind ``pipeline``, which is read as
``spec`` (:class:`CalibrationRunKind`). ``RunKind``, ``RunTrigger``, and ``RunDispatchStatus``
are the short names used in code.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import override

# Key of the Prefect flow-run context that carries a run's identity to the worker. The wire
# name is unchanged so that a worker and an API of the same release agree on it.
RUN_CONTEXT_KEY = "qdash_calibration_run"

# The ``run_kind`` stored for a run of a spec before the kind was named ``spec``.
_LEGACY_SPEC_KIND = "pipeline"


class CalibrationRunKind(StrEnum):
    """What one run launched.

    ``spec``: a calibration spec (every run recorded before other kinds existed).
    ``workflow``: a saved workflow (flow). ``task``: one catalog task, from the Task Workbench
    or a re-execution. ``agent_action``: the task an agent session's action ran.
    """

    SPEC = "spec"
    WORKFLOW = "workflow"
    TASK = "task"
    AGENT_ACTION = "agent_action"

    @classmethod
    @override
    def _missing_(cls, value: object) -> CalibrationRunKind | None:
        """Read the kind runs of a spec were stored with before it was named ``spec``.

        Enum lookup and Pydantic validation both resolve unknown values here, so documents
        and raw projections of ``calibration_pipeline_runs`` normalize alike.
        """
        return cls.SPEC if value == _LEGACY_SPEC_KIND else None


class CalibrationRunTrigger(StrEnum):
    """Who started a run, as QDash recorded it.

    ``api``: a signed-in request to QDash recorded the run before launching it. ``schedule``:
    Prefect's scheduler started the flow run from a cron schedule; the worker recorded it when
    the flow started. ``worker``: the worker found a flow run QDash had not recorded (a
    one-time schedule, or a run started in Prefect directly) and recorded it when it started.
    """

    API = "api"
    SCHEDULE = "schedule"
    WORKER = "worker"


class CalibrationRunStatus(StrEnum):
    """Dispatch state of one run, whatever its kind.

    ``dispatching``: the request was recorded and its launch has not reported back.
    ``dispatched``: QDash created the run's flow run; its executions carry its ``run_id``.
    ``rejected``: QDash refused the launch before any flow run was created (the hardware was
    busy, the worker deployment was missing, or the attempt was never admitted); a retry with
    the same key may launch it.
    ``unknown``: the launch failed in a way that may have created a flow run anyway, or it
    stayed ``dispatching`` past the time a launch takes. A retry with the same key never
    launches it again.
    """

    DISPATCHING = "dispatching"
    DISPATCHED = "dispatched"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class RunFlowEndState(StrEnum):
    """How the whole flow run that carried out a run ended, as Prefect reported it.

    Recorded once QDash reads a terminal Prefect state for the run's flow run: the flow as a
    whole, after its retries, never one step of it. A state Prefect may still leave (scheduled,
    awaiting retry, pending, running, paused, cancelling) is never recorded. ``completed``,
    ``failed``, ``cancelled``, and ``crashed`` are Prefect's own terminal state types; they say
    how the flow run ended, not whether its calibration results are good.
    """

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CRASHED = "crashed"


class RunFlowStatus(StrEnum):
    """The state of a run's whole flow run, as one read of the run found it.

    Never stored: each read decides it from the run's record and, for a launched run, from
    Prefect at that moment. ``dispatching``: the launch has not reported back.
    ``not_launched``: QDash refused the launch; no flow run was created. ``running``: Prefect
    reports a state the flow run may still leave (scheduled, awaiting retry, late, pending,
    running, paused, or cancelling). ``completed``, ``failed``, ``cancelled``, and ``crashed``:
    Prefect reports that terminal state now. ``unknown``: the launch outcome is unknown, no flow
    run was recorded, or Prefect does not report the flow run. ``unavailable``: Prefect could
    not be read. A step execution's status never decides it.
    """

    DISPATCHING = "dispatching"
    NOT_LAUNCHED = "not_launched"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CRASHED = "crashed"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"


# Short names in code; the class names are the API schema's component names.
RunKind = CalibrationRunKind
RunTrigger = CalibrationRunTrigger
RunDispatchStatus = CalibrationRunStatus


class RunAdmission(StrEnum):
    """Whether the attempt that holds a run's launch may be carried out by a flow run.

    Stored on the run itself, so the worker checks it without reading any calibration
    session. ``pending``: the attempt still waits to be admitted to the calibration session
    the run joins; no flow run may carry it out. ``admitted``: the attempt was admitted (its
    reservation in the session was finalized, or the run joins no session and needs none).
    Admission is written before the launch and never revoked. A run recorded before admission
    was stored has none; see ``RunDocument.admission``.
    """

    PENDING = "pending"
    ADMITTED = "admitted"


class RunAssociation(StrEnum):
    """How a run came to belong to its calibration session, or that it belongs to none.

    ``explicit``: the request named the session. ``automatic``: the request named none, so
    QDash created or chose an automatic session for it. ``agent_session``: an agent action's
    run, in the calibration session its agent session was admitted to. ``none``: the run joins
    no session. QDash records it only for an action of an agent session that has no
    calibration session (one created before agent sessions were grouped); a run recorded
    earlier may also carry it, and is read as it is.
    """

    EXPLICIT = "explicit"
    AUTOMATIC = "automatic"
    AGENT_SESSION = "agent_session"
    NONE = "none"


class RunIdentity(BaseModel):
    """The run a flow run carries out, and its calibration session if it has one.

    Handed to the worker in the flow-run context (``RUN_CONTEXT_KEY``). ``dispatch_token``
    is the opaque token of the launch attempt QDash recorded for the run, generated by the
    API and stored only on the run's record. The API hands it to the flow run it creates, so
    the worker can prove that the flow run is the one QDash dispatched for the run: IDs alone
    are not a claim. It is never part of an API response, an execution note, or a log line;
    identities the worker records itself carry none.
    """

    model_config = ConfigDict(extra="ignore")

    run_id: str = Field(min_length=1)
    calibration_session_id: str | None = Field(default=None, min_length=1)
    dispatch_token: str | None = Field(default=None, repr=False)
