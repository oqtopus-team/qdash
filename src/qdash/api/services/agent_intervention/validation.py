"""Checks an intervention request must pass before it is recorded.

Every reference must belong to the session's project and scope, each attempt's references
must form one chain of the session's own evidence, and a plan checkpoint must continue the
plan the session approved. Failures are plain 422s, except a checkpoint that QDash's records
do not support, which carries ``code=checkpoint_rejected``.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, cast

from fastapi import HTTPException, status

from qdash.api.services.agent_execution_links import resolve_chip_links
from qdash.api.services.agent_intervention.plan import PlanHistory, plan_identity
from qdash.api.services.agent_session_gate import given
from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.agent_session import AgentActionDocument, AgentInterventionDocument
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import CreateAgentInterventionRequest
    from qdash.datamodel.agent_session import AgentPlanCheckpoint
    from qdash.dbmodel.agent_session import AgentSessionDocument

CHECKPOINT_REJECTED = "checkpoint_rejected"


def conflict(detail: str) -> HTTPException:
    """A request the intervention's or session's current state refuses."""
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def invalid(detail: str) -> HTTPException:
    """A request whose references or scope are invalid."""
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def checkpoint_rejected(detail: str) -> HTTPException:
    """A checkpoint that QDash's records of the session's plan do not support.

    The detail carries ``code`` so a runner can tell this rejection from a malformed,
    unauthorized, or out-of-scope request and record the stop without a checkpoint.
    Nothing of the rejected checkpoint is stored, so such a record can never resume a plan.
    """
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={"code": CHECKPOINT_REJECTED, "message": detail},
    )


def validate_references(
    session: AgentSessionDocument, body: CreateAgentInterventionRequest
) -> None:
    """Check that every reference belongs to this project and session scope."""
    project_id = session.project_id
    policy = session.policy
    outside = sorted(set(body.qids) - set(policy.qids))
    if outside:
        raise invalid(f"Targets are outside the session scope: {', '.join(outside)}")
    if body.task_name is not None and body.task_name not in policy.allowed_tasks:
        raise invalid(f"Task '{body.task_name}' is outside the session scope")

    action_ids = {a.action_id for a in body.attempts if given(a.action_id)}
    checkpoint = body.checkpoint
    if checkpoint is not None:
        action_ids |= {c.action_id for c in checkpoint.accepted_candidates}
        if checkpoint.qid not in policy.qids:
            raise invalid(f"Checkpoint qid '{checkpoint.qid}' is outside the session scope")
        for node in checkpoint.nodes:
            if node.task_name not in policy.allowed_tasks:
                raise invalid(
                    f"Checkpoint node {node.id} task '{node.task_name}' is outside the "
                    "session scope"
                )
        if checkpoint.planner == "evaluation" and policy.autonomy.value != "auto":
            raise invalid("An evaluation-planned checkpoint needs a session with autonomy=auto")
    actions: dict[str, AgentActionDocument] = {}
    if action_ids:
        actions = {
            doc.action_id: doc
            for doc in cast(
                "list[AgentActionDocument]",
                AgentActionDocument.find(
                    {
                        "project_id": project_id,
                        "session_id": session.session_id,
                        "action_id": {"$in": sorted(action_ids)},
                    }
                ).run(),
            )
        }
        missing = sorted(action_ids - set(actions))
        if missing:
            raise invalid(f"Actions are not part of this session: {', '.join(missing)}")

    validate_attempt_evidence(session, body, actions)
    if checkpoint is not None and checkpoint.accepted_candidates:
        task_ids = {c.task_id for c in checkpoint.accepted_candidates}
        known = {
            doc.task_id
            for doc in cast(
                "list[TaskResultHistoryDocument]",
                TaskResultHistoryDocument.find(
                    {"project_id": project_id, "task_id": {"$in": sorted(task_ids)}}
                ).run(),
            )
        }
        missing = sorted(task_ids - known)
        if missing:
            raise invalid(f"Task results not found in this project: {', '.join(missing)}")
    if checkpoint is not None and given(checkpoint.source_execution_id):
        # Provenance only (the snapshot the plan was started from); it need not be one of
        # this session's executions, but it must be a real execution of the session's chip.
        source = ExecutionHistoryDocument.find_one(
            {
                "project_id": project_id,
                "chip_id": session.chip_id,
                "execution_id": checkpoint.source_execution_id,
            }
        ).run()
        if source is None:
            raise invalid(
                f"Checkpoint source execution {checkpoint.source_execution_id} is not an "
                f"execution of chip {session.chip_id} in this project"
            )
    if body.previous_intervention_id is not None:
        previous = AgentInterventionDocument.find_one(
            {
                "project_id": project_id,
                "session_id": session.session_id,
                "intervention_id": body.previous_intervention_id,
            }
        ).run()
        if previous is None:
            raise invalid("The previous intervention is not part of this session")
    # Last, so every reference, scope, and format failure above stays a plain 422 and
    # only a reconciliation failure carries code=checkpoint_rejected.
    if checkpoint is not None:
        validate_checkpoint(session, checkpoint)


def validate_attempt_evidence(
    session: AgentSessionDocument,
    body: CreateAgentInterventionRequest,
    actions: dict[str, AgentActionDocument],
) -> None:
    """Check that each attempt's references form one chain of this session's evidence.

    An attempt's ``transition``, ``status``, and ``reason`` are what the client reports;
    QDash stores them as given. Its ids are evidence, and QDash checks them together
    rather than one by one:

    - the action belongs to this session, and its execution is the one QDash links to
      that action (``agent_execution_links``, so a claimed or ambiguous execution links
      nothing);
    - an execution cited without an action is one that an action of this session
      dispatched;
    - the task result came from that execution (or, without one, from an execution of
      this session), on the session's chip, for a target and task in its scope and the
      attempt's own ``qid`` and ``task_name``;
    - the evaluation evaluated that task result, and belongs to the cited run; a run
      cited without an evaluation evaluated the result's task on the session's chip.

    No field is required: an attempt that failed before dispatch, or before a result
    existed, cites only what it has. Every failure is a plain 422.
    """
    project_id = session.project_id
    policy = session.policy
    attempts = body.attempts
    if not attempts:
        return
    evaluation_ids = sorted({a.evaluation_id for a in attempts if given(a.evaluation_id)})
    evaluations = (
        {
            doc.evaluation_id: doc
            for doc in cast(
                "list[EvaluationDocument]",
                EvaluationDocument.find(
                    {"project_id": project_id, "evaluation_id": {"$in": evaluation_ids}}
                ).run(),
            )
        }
        if evaluation_ids
        else {}
    )
    missing = sorted(set(evaluation_ids) - set(evaluations))
    if missing:
        raise invalid(f"Evaluations not found in this project: {', '.join(missing)}")
    run_ids = sorted({a.evaluation_run_id for a in attempts if given(a.evaluation_run_id)})
    runs = (
        {
            doc.run_id: doc
            for doc in cast(
                "list[EvaluationRunDocument]",
                EvaluationRunDocument.find(
                    {"project_id": project_id, "run_id": {"$in": run_ids}}
                ).run(),
            )
        }
        if run_ids
        else {}
    )
    missing = sorted(set(run_ids) - set(runs))
    if missing:
        raise invalid(f"Evaluation runs not found in this project: {', '.join(missing)}")
    task_ids = sorted(
        {a.task_id for a in attempts if given(a.task_id)}
        | {evaluations[a.evaluation_id].task_id for a in attempts if given(a.evaluation_id)}
    )
    results = (
        {
            doc.task_id: doc
            for doc in cast(
                "list[TaskResultHistoryDocument]",
                TaskResultHistoryDocument.find(
                    {"project_id": project_id, "task_id": {"$in": task_ids}}
                ).run(),
            )
        }
        if task_ids
        else {}
    )
    missing = sorted(set(task_ids) - set(results))
    if missing:
        raise invalid(f"Task results not found in this project: {', '.join(missing)}")
    needs_links = any(a.execution_id or a.action_id for a in attempts) or bool(task_ids)
    links = resolve_chip_links(project_id, session.chip_id) if needs_links else None

    for index, attempt in enumerate(attempts):
        label = f"Attempt {index + 1}"
        if attempt.qid and attempt.qid not in policy.qids:
            raise invalid(f"{label}: target {attempt.qid} is outside the session scope")
        if attempt.task_name and attempt.task_name not in policy.allowed_tasks:
            raise invalid(f"{label}: task '{attempt.task_name}' is outside the session scope")
        action = actions.get(attempt.action_id) if given(attempt.action_id) else None
        if action is not None and action.action_type == AgentActionType.RUN_TASK:
            if attempt.task_name and action.task_name != attempt.task_name:
                raise invalid(
                    f"{label}: action {action.action_id} ran {action.task_name}, "
                    f"not {attempt.task_name}"
                )
            if attempt.qid and attempt.qid not in action.qids:
                raise invalid(f"{label}: action {action.action_id} did not run on {attempt.qid}")

        # The execution the attempt stands for: the action's own, else the one cited.
        execution_id = attempt.execution_id
        if action is not None and links is not None:
            link = links.by_action.get(action.action_id)
            linked = link.execution_id if link is not None else None
            if given(execution_id) and execution_id != linked:
                raise invalid(
                    f"{label}: execution {execution_id} is not the execution QDash links "
                    f"to action {action.action_id}"
                )
            execution_id = execution_id or linked
        elif given(execution_id) and links is not None:
            link = links.by_execution.get(execution_id)
            if link is None or link.session_id != session.session_id:
                raise invalid(
                    f"{label}: execution {execution_id} was not dispatched by this session"
                )

        run_id = attempt.evaluation_run_id
        evaluation = (
            evaluations.get(attempt.evaluation_id) if given(attempt.evaluation_id) else None
        )
        task_id = attempt.task_id
        if evaluation is not None:
            if given(task_id) and evaluation.task_id != task_id:
                raise invalid(
                    f"{label}: evaluation {evaluation.evaluation_id} evaluated task result "
                    f"{evaluation.task_id}, not {task_id}"
                )
            if given(run_id) and evaluation.run_id != run_id:
                raise invalid(
                    f"{label}: evaluation {evaluation.evaluation_id} is not part of "
                    f"evaluation run {attempt.evaluation_run_id}"
                )
            task_id = task_id or evaluation.task_id
        run = runs.get(run_id) if given(run_id) else None
        if run is not None and not given(task_id):
            raise invalid(
                f"{label}: evaluation run {run.run_id} is cited without the task result "
                "it evaluated"
            )
        if task_id is None:
            continue
        if action is not None and not given(execution_id):
            raise invalid(
                f"{label}: task result {task_id} cannot be linked to action "
                f"{action.action_id} without its resolved execution"
            )
        result = results[task_id]
        if result.chip_id != session.chip_id or result.qid not in policy.qids:
            raise invalid(
                f"{label}: task result {task_id} is outside the session's chip and targets"
            )
        if attempt.qid and result.qid != attempt.qid:
            raise invalid(f"{label}: task result {task_id} is for {result.qid}, not {attempt.qid}")
        if attempt.task_name and result.name != attempt.task_name:
            raise invalid(
                f"{label}: task result {task_id} is a {result.name} result, not {attempt.task_name}"
            )
        if given(execution_id):
            if result.execution_id != execution_id:
                raise invalid(
                    f"{label}: task result {task_id} did not come from execution {execution_id}"
                )
        else:
            link = links.by_execution.get(result.execution_id) if links else None
            if link is None or link.session_id != session.session_id:
                raise invalid(
                    f"{label}: task result {task_id} did not come from an execution of this session"
                )
        if run is not None and (run.chip_id != session.chip_id or run.task_name != result.name):
            raise invalid(
                f"{label}: evaluation run {run.run_id} did not evaluate {result.name} "
                f"on chip {session.chip_id}"
            )
        if evaluation is not None and (
            evaluation.chip_id != session.chip_id or evaluation.qid != result.qid
        ):
            raise invalid(
                f"{label}: evaluation {evaluation.evaluation_id} does not match task "
                f"result {task_id}"
            )


def validate_checkpoint(session: AgentSessionDocument, checkpoint: AgentPlanCheckpoint) -> None:
    """Reconcile a checkpoint with the session's plan and with QDash's own records.

    A session runs one approved plan. Its first checkpoint binds the plan's identity
    (prefix, nodes, and bounds) and every later one must name the same plan and extend
    the recorded path. Visit counts may be higher than QDash's actions show (a visit
    can end before its action reached QDash) but never lower, and every run_task
    action of the session must be a node visit of the plan, so neither a fresh prefix
    nor lowered counts restore a spent node budget. Carried candidates must come from
    the plan's own authorized runs, for the node's parameter, task, and target.

    A checkpoint that breaks the session policy or contradicts itself is invalid (plain
    422). One that is well formed but that QDash's records do not support, such as a
    session whose history mixes manual run_task actions with the plan's, is rejected
    with ``code=checkpoint_rejected`` (see ``checkpoint_rejected``); those checks run
    last, so that code never covers a policy or self-consistency failure.
    """
    policy = session.policy
    if checkpoint.planner == "evaluation" and (
        checkpoint.max_node_visits is None
        or checkpoint.max_node_visits > policy.max_rounds_per_target
    ):
        raise invalid(
            "An evaluation-planned checkpoint must limit node visits to the session's "
            f"{policy.max_rounds_per_target} rounds per target"
        )
    path_counts = Counter(checkpoint.node_path)
    if any(
        path_counts.get(node.id, 0) != checkpoint.visit_counts.get(node.id, 0)
        for node in checkpoint.nodes
    ):
        raise invalid("The checkpoint's visit counts do not match its node path")
    candidates = checkpoint.accepted_candidates
    names = [candidate.parameter_name for candidate in candidates]
    if len(set(names)) != len(names):
        raise invalid("The checkpoint carries more than one candidate per parameter")

    identity = plan_identity(checkpoint)
    binding = session.plan_binding
    if binding is not None:
        changed = sorted(
            key for key, value in identity.items() if binding["identity"].get(key) != value
        )
        if changed:
            raise checkpoint_rejected(
                "The checkpoint does not continue the plan this session approved "
                f"(changed: {', '.join(changed)}); a newly authorized session is needed"
            )
        recorded_path = list(binding.get("node_path", []))
        if checkpoint.node_path[: len(recorded_path)] != recorded_path:
            raise checkpoint_rejected(
                "The checkpoint's node path does not extend the path QDash recorded for this plan"
            )
        for node_id, length in binding.get("planner_history_lengths", {}).items():
            if len(checkpoint.planner_history.get(node_id, [])) < length:
                raise checkpoint_rejected(
                    f"The checkpoint drops planner verdicts recorded for node {node_id}"
                )

    history = PlanHistory.load(session, checkpoint)
    if history.errors:
        raise checkpoint_rejected(
            "The session ran actions that are not part of this plan, so the plan's "
            "budget cannot be checked: " + "; ".join(history.errors[:5])
        )
    lowered = sorted(
        f"{node_id} (checkpoint {checkpoint.visit_counts.get(node_id, 0)}, QDash {visits})"
        for node_id, visits in history.visits.items()
        if checkpoint.visit_counts.get(node_id, 0) < visits
    )
    if lowered:
        raise checkpoint_rejected(
            "The checkpoint reports fewer node visits than QDash recorded: " + ", ".join(lowered)
        )

    results = (
        {
            doc.task_id: doc
            for doc in cast(
                "list[TaskResultHistoryDocument]",
                TaskResultHistoryDocument.find(
                    {
                        "project_id": session.project_id,
                        "task_id": {"$in": sorted({c.task_id for c in candidates})},
                    }
                ).run(),
            )
        }
        if candidates
        else {}
    )
    for candidate in candidates:
        attributed = history.actions.get(candidate.action_id)
        if attributed is None:
            raise checkpoint_rejected(
                f"Checkpoint candidate {candidate.parameter_name} does not come from a "
                "run of this plan"
            )
        action, index = attributed
        node = checkpoint.nodes[index]
        result = results.get(candidate.task_id)
        if (
            action.decision != AgentActionDecision.AUTHORIZED
            or node.candidate_parameter != candidate.parameter_name
            or result is None
            or action.execution_id is None
            or result.execution_id != action.execution_id
            or result.name != action.task_name
            or result.qid != checkpoint.qid
            or result.chip_id != session.chip_id
        ):
            raise checkpoint_rejected(
                f"Checkpoint candidate {candidate.parameter_name} does not match the "
                f"authorized run, task result, and parameter of plan node {node.id}"
            )
