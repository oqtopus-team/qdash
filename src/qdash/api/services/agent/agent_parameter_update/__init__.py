"""Checks for parameter updates made under a session's ``parameter_updates`` authority.

A person approves a session's update authority once, when the session is created
(``AgentSessionPolicy.parameter_updates``). The agent may then commit, and with
``apply_backend`` apply, the candidates of passing measurements without asking again. These
checks are what keeps that authority narrow:

- only the signed-in creator of the ``auto`` session uses it, and only for the approved
  parameters, tasks, and qubits;
- every update rests on an explicit ``pass`` assessment the agent recorded for exactly that
  measurement, on every existing evaluation of the result being completed with a reliable fit
  and a ``SUCCESS`` diagnosis and no reviewer disagreeing, and on QDash's own mechanical
  gates: the task completed (so its own checks, such as an R² threshold, passed), the
  candidate is inside the session's numeric bounds when it has any for the parameter, and
  the quality gates of its task (and any legacy session-wide gate) hold. A grant needs no
  bounds: without them the task's own checks are the numeric criterion;
- the stored value must still be the one recorded when the measurement was proposed, and the
  commit writes with a compare-and-set against exactly that value
  (``qdash.dbmodel.agent_parameter_state``).

Unresolved evidence stops the session. A run of the session that settled without
completing, a result any decision assessed ``fail`` or ``inconclusive``, an evaluation that
failed, was cancelled or interrupted, has no diagnosis, judged the fit unreliable, reported a
status other than ``SUCCESS``, completed without both a fit-reliability and a diagnosis
answer, or that a reviewer disputed, and, for a granted task, a result whose candidates
cannot be read, carry no granted parameter, or were rejected, each refuse every autonomous
step, commit, and apply of the session (``unresolved_evidence``). An evaluation still
pending or running only makes the session wait. Only a person clears unresolved evidence: an
intervention answered with ``resume`` that cites exactly that action in its attempts,
answered at or after the latest of all the action's problems was recorded. An answer given
before a later failure, diagnosis, or reviewer verdict of the same action does not cover it.
Repeating the task, recording a new ``pass``, or answering an unrelated intervention does not
clear it, and the answer never makes the result committable.

A dependent step (a different task on the same qubit) also waits while the newest valid
result of another granted task has an accepted granted candidate that is not committed or,
with ``apply_backend``, not applied (``dependency_refusal``). A person's answer does not skip
that: the value is committed and applied, through this authority or the reviewed calls.

The ``pass`` is the agent's reading, recorded as ``agent_reported``. The gates are mechanical
and are not a scientific verdict either; the audit says which is which.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_parameter_update.apply import check_apply
from qdash.api.services.agent.agent_parameter_update.authority import (
    BASELINE_METADATA_KEY,
    EVIDENCE_NOTE,
    EVIDENCE_SCHEMA,
    LIVE_COMMIT_STATUSES,
    PENDING_EVALUATION_STATUSES,
    RELIABLE_FIT,
    RESUMED_INTERVENTION_STATUSES,
    SUCCESS_DIAGNOSIS,
    UNCERTAIN_ASSESSMENTS,
    UPDATE_NEXT_ACTIONS,
    committed_value_is_stored,
    record_baseline,
    update_authority,
)
from qdash.api.services.agent.agent_parameter_update.commit import (
    CommitGrounds,
    check_commit,
    check_required_evaluation,
)
from qdash.api.services.agent.agent_parameter_update.evaluations import (
    EvaluationFacts,
    EvaluationProblem,
    evaluation_problem,
)
from qdash.api.services.agent.agent_parameter_update.evidence import EvidenceReview, review_evidence
from qdash.api.services.agent.agent_parameter_update.guards import (
    dependency_refusal,
    downstream_refusal,
    paused_session_overlap,
)

if TYPE_CHECKING:
    from qdash.api.services.agent.agent_parameter_update.authority import (
        CandidatesOf as CandidatesOf,
    )
    from qdash.api.services.agent.agent_parameter_update.authority import (
        EvaluationsOf as EvaluationsOf,
    )

__all__ = [
    "BASELINE_METADATA_KEY",
    "EVIDENCE_NOTE",
    "EVIDENCE_SCHEMA",
    "LIVE_COMMIT_STATUSES",
    "PENDING_EVALUATION_STATUSES",
    "RELIABLE_FIT",
    "RESUMED_INTERVENTION_STATUSES",
    "SUCCESS_DIAGNOSIS",
    "UNCERTAIN_ASSESSMENTS",
    "UPDATE_NEXT_ACTIONS",
    "CommitGrounds",
    "EvaluationFacts",
    "EvaluationProblem",
    "EvidenceReview",
    "check_apply",
    "check_commit",
    "check_required_evaluation",
    "committed_value_is_stored",
    "dependency_refusal",
    "downstream_refusal",
    "evaluation_problem",
    "paused_session_overlap",
    "record_baseline",
    "review_evidence",
    "update_authority",
]
