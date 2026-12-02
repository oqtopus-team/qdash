"""Command-line entry point for user-operated QDash calibration agents."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from qdash.client.services.agent_runner import (
    AgentCalibrationRunner,
    AgentPlanNode,
    AgentPlanOutcome,
    AgentPlanRunner,
    AgentSkillTransition,
    AgentStepOutcome,
    resume_state_from_intervention,
)
from qdash.client.services.client import QDashClient as QDashClient  # noqa: PLC0414
from qdash.client.services.errors import QDashApiError
from qdash.client.services.evaluation_planner import EvaluationPlanner

if TYPE_CHECKING:
    from qdash.client.services.client_models import AgentInterventionResponse


def _reported_model(provider: str, model_id: str) -> dict[str, str] | None:
    """The model the operator reported for the session, or None when it was not given."""
    if not provider and not model_id:
        return None
    if not provider or not model_id:
        raise SystemExit("--model-provider and --model-id are given together")
    return {"provider": provider, "model_id": model_id, "host": "qdash-agent-cli"}


def _json_object(value: str) -> dict[str, Any]:
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("value must be a JSON object")
    return parsed


def _plan_nodes(value: str) -> list[AgentPlanNode]:
    parsed = json.loads(value)
    if not isinstance(parsed, list) or not parsed:
        raise argparse.ArgumentTypeError("plan must be a non-empty JSON array")

    allowed_keys = {
        "task_name",
        "candidate_parameter",
        "id",
        "on_pass",
        "on_rollback",
        "parameter_overrides",
        "diagnosis",
        "reconfigure_before_task",
        "commit_candidate",
        "apply_backend",
        "push_to_github",
    }
    nodes: list[AgentPlanNode] = []
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise argparse.ArgumentTypeError(f"plan node {index} must be a JSON object")
        unknown = sorted(set(item) - allowed_keys)
        if unknown:
            raise argparse.ArgumentTypeError(
                f"plan node {index} has unknown fields: {', '.join(unknown)}"
            )
        task_name = item.get("task_name")
        candidate_parameter = item.get("candidate_parameter")
        if not isinstance(task_name, str) or not isinstance(candidate_parameter, str):
            raise argparse.ArgumentTypeError(
                f"plan node {index} requires string task_name and candidate_parameter"
            )
        node_id = item.get("id")
        on_pass = item.get("on_pass")
        on_rollback = item.get("on_rollback")
        if any(
            value is not None and not isinstance(value, str)
            for value in (node_id, on_pass, on_rollback)
        ):
            raise argparse.ArgumentTypeError(f"plan node {index} graph fields must be strings")
        diagnosis = item.get("diagnosis", "")
        overrides = item.get("parameter_overrides", {})
        if not isinstance(diagnosis, str) or not isinstance(overrides, dict):
            raise argparse.ArgumentTypeError(
                f"plan node {index} diagnosis must be a string and overrides an object"
            )
        bool_fields = (
            "reconfigure_before_task",
            "commit_candidate",
            "apply_backend",
            "push_to_github",
        )
        if any(not isinstance(item.get(name, False), bool) for name in bool_fields):
            raise argparse.ArgumentTypeError(f"plan node {index} flags must be booleans")
        if any(
            not isinstance(key, str) or isinstance(raw, bool) or not isinstance(raw, (int, float))
            for key, raw in overrides.items()
        ):
            raise argparse.ArgumentTypeError(
                f"invalid plan node {index}: parameter overrides must contain numeric values"
            )
        try:
            numeric_overrides = {str(key): float(raw) for key, raw in overrides.items()}
            nodes.append(
                AgentPlanNode(
                    task_name=task_name,
                    candidate_parameter=candidate_parameter,
                    node_id=node_id,
                    on_pass=on_pass,
                    on_rollback=on_rollback,
                    parameter_overrides=numeric_overrides,
                    diagnosis=diagnosis,
                    **{name: item.get(name, False) for name in bool_fields},
                )
            )
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(f"invalid plan node {index}: {exc}") from exc
    return nodes


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qdash-agent",
        description="Run bounded calibration-agent operations through QDash.",
    )
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--profile", help="QDash config profile name (default: default)")
    auth.add_argument(
        "--from-env",
        action="store_true",
        help="Load QDash connection settings from QDASH_* environment variables",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    start = commands.add_parser("start-session", help="Create a bounded agent session")
    start.add_argument("--chip-id", required=True)
    start.add_argument("--qid", action="append", required=True, dest="qids")
    start.add_argument("--task", action="append", required=True, dest="tasks")
    start.add_argument(
        "--allowed-overrides",
        required=True,
        type=_json_object,
        help='JSON bounds, e.g. {"t1":{"minimum":1,"maximum":500}}',
    )
    start.add_argument(
        "--task-quality-gates",
        type=_json_object,
        default={},
        help=(
            "JSON quality bounds per task on metrics QDash records (r2), e.g. "
            '{"CheckRabi":{"r2":{"minimum":0.9}}}; results of other tasks are not checked'
        ),
    )
    start.add_argument(
        "--evaluation",
        choices=("off", "required"),
        default="off",
        help=(
            "Calibration evaluator use for the session, fixed at approval: required makes "
            "every commit wait for a completed qcal_evaluate evaluation that supports it"
        ),
    )
    start.add_argument("--max-actions", type=int, default=100)
    start.add_argument(
        "--allow-reconfigure",
        action="store_true",
        help="Authorize explicit hardware Configure before an agent task",
    )
    start.add_argument(
        "--autonomy",
        choices=("confirm_each", "auto"),
        default="confirm_each",
        help=(
            "auto: approve the plan, bounds, and budget once; a plan run with "
            "--planner evaluation then chooses each next node from the evaluation"
        ),
    )
    start.add_argument(
        "--max-rounds-per-target",
        type=int,
        default=3,
        help="How many times an autonomous plan may run one node on a target",
    )
    start.add_argument("--expires-in-seconds", type=int, default=21_600)
    start.add_argument("--skill-name", default="")
    start.add_argument("--skill-version", default="")
    start.add_argument("--skill-hash", default="")
    start.add_argument(
        "--model-provider",
        default="",
        help="Provider of the model the agent runs with; recorded as reported, with --model-id",
    )
    start.add_argument(
        "--model-id",
        default="",
        help="ID of that model within its provider; recorded as reported, with --model-provider",
    )

    step = commands.add_parser("run-step", help="Run one staged Skill measurement node")
    step.add_argument("--session-id", required=True)
    step.add_argument("--task", required=True)
    step.add_argument("--qid", required=True)
    step.add_argument(
        "--source-execution-id",
        help="Execution the step was decided from, recorded for provenance; the task runs on the current calibration state",
    )
    step.add_argument("--candidate-parameter", required=True)
    step.add_argument(
        "--parameter-overrides",
        type=_json_object,
        default={},
        help="JSON calibration input parameter overrides",
    )
    step.add_argument("--diagnosis", default="")
    step.add_argument(
        "--reconfigure-before-task",
        action="store_true",
        help="Run Configure before the requested task when the session allows it",
    )
    step.add_argument("--commit", action="store_true", dest="commit_candidate")
    step.add_argument(
        "--apply-backend",
        action="store_true",
        help="Apply the committed candidate on a worker and verify mapped backend files",
    )
    step.add_argument(
        "--github-push",
        action="store_true",
        dest="push_to_github",
        help="Version changed backend files in GitHub",
    )
    step.add_argument("--action-idempotency-key")
    step.add_argument("--commit-idempotency-key")
    step.add_argument("--backend-apply-idempotency-key")
    step.add_argument("--action-timeout-seconds", type=float, default=120.0)
    step.add_argument("--execution-timeout-seconds", type=float, default=600.0)
    step.add_argument("--backend-apply-timeout-seconds", type=float, default=300.0)
    step.add_argument("--poll-interval-seconds", type=float, default=1.0)

    plan_cmd = commands.add_parser(
        "run-plan",
        help="Run a bounded single-qubit plan",
    )
    plan_cmd.add_argument("--session-id", required=True)
    plan_cmd.add_argument("--qid", required=True)
    plan_cmd.add_argument(
        "--source-execution-id",
        help="Execution the step was decided from, recorded for provenance; the task runs on the current calibration state",
    )
    plan_cmd.add_argument("--plan", required=True, type=_plan_nodes)
    plan_cmd.add_argument("--max-pre-dispatch-retries", type=int, default=1)
    plan_cmd.add_argument("--max-node-executions", type=int)
    plan_cmd.add_argument("--commit-on-success", action="store_true")
    plan_cmd.add_argument("--idempotency-prefix")
    plan_cmd.add_argument("--action-timeout-seconds", type=float, default=120.0)
    plan_cmd.add_argument("--execution-timeout-seconds", type=float, default=600.0)
    plan_cmd.add_argument("--backend-apply-timeout-seconds", type=float, default=300.0)
    plan_cmd.add_argument("--poll-interval-seconds", type=float, default=1.0)
    plan_cmd.add_argument(
        "--planner",
        choices=("none", "evaluation"),
        default="none",
        help=(
            "evaluation: after each node, evaluate its result with the calibration-evaluation "
            "model and take the task knowledge's next action for the reported status. "
            "Needs a session whose policy sets autonomy=auto."
        ),
    )
    plan_cmd.add_argument(
        "--evaluation-timeout-seconds",
        type=float,
        default=300.0,
        help="How long to wait for one evaluation with --planner evaluation",
    )
    plan_cmd.add_argument(
        "--no-record-intervention",
        action="store_false",
        dest="record_intervention",
        help=(
            "Do not record a non-pass ending in QDash. By default the ending is recorded as an "
            "intervention, which pauses the session until an expert answers"
        ),
    )

    resume_cmd = commands.add_parser(
        "resume-plan",
        help="Continue a plan after an expert authorized its resume in QDash",
    )
    resume_cmd.add_argument("--session-id", required=True)
    resume_cmd.add_argument("--intervention-id", required=True)
    resume_cmd.add_argument(
        "--claim-key",
        help=(
            "Claim key of an earlier resume-plan run of this intervention, to continue after "
            "that run was interrupted; a new key is generated otherwise"
        ),
    )
    resume_cmd.add_argument("--action-timeout-seconds", type=float, default=120.0)
    resume_cmd.add_argument("--execution-timeout-seconds", type=float, default=600.0)
    resume_cmd.add_argument("--backend-apply-timeout-seconds", type=float, default=300.0)
    resume_cmd.add_argument("--poll-interval-seconds", type=float, default=1.0)
    resume_cmd.add_argument("--evaluation-timeout-seconds", type=float, default=300.0)
    resume_cmd.add_argument(
        "--no-record-intervention",
        action="store_false",
        dest="record_intervention",
        help="Do not record a non-pass ending of the resumed plan in QDash",
    )
    resume_cmd.add_argument(
        "--record-outcome",
        metavar="TRANSITION",
        choices=[transition.value for transition in AgentSkillTransition],
        help=(
            "Only record how an earlier run with --claim-key ended (the transition it "
            "printed), without running anything; for when that run could not record it"
        ),
    )
    resume_cmd.add_argument("--outcome-reason", default="", help="Reason for --record-outcome")
    resume_cmd.add_argument(
        "--follow-up-intervention-id",
        help="Intervention the earlier run recorded when it stopped, for --record-outcome",
    )

    return parser


def _outcome_payload(outcome: AgentStepOutcome) -> dict[str, Any]:
    return {
        "transition": outcome.transition.value,
        "reason": outcome.reason,
        "session_id": outcome.session_id,
        "action_id": outcome.action_id,
        "operation_id": outcome.operation_id,
        "execution_id": outcome.execution_id,
        "action": outcome.action.model_dump(mode="json") if outcome.action else None,
        "candidate": (outcome.candidate.model_dump(mode="json") if outcome.candidate else None),
        "commit": outcome.commit.model_dump(mode="json") if outcome.commit else None,
    }


def _evaluation_planner(
    client: QDashClient, args: argparse.Namespace
) -> tuple[EvaluationPlanner | None, dict[str, Any] | None]:
    """The evaluation planner for the session, or the refusal to print when it is not allowed."""
    session = client.get_agent_session(args.session_id)
    if session.policy.autonomy != "auto":
        return None, {
            "transition": "human_escalation",
            "reason": (
                "The session policy sets autonomy="
                f"{session.policy.autonomy!r}; --planner evaluation needs autonomy='auto'"
            ),
            "session_id": args.session_id,
        }
    planner = EvaluationPlanner(
        client,
        chip_id=session.chip_id,
        allowed_overrides=session.policy.allowed_overrides,
        max_rounds_per_target=session.policy.max_rounds_per_target,
        evaluation_timeout_seconds=args.evaluation_timeout_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
    )
    return planner, None


def _planner_trace_payload(planner: EvaluationPlanner) -> list[dict[str, Any]]:
    return [
        {
            "node_id": trace.node_id,
            "task_id": trace.task_id,
            "evaluation_id": trace.verdict.evaluation_id if trace.verdict else None,
            "status": trace.verdict.status if trace.verdict else None,
            "suggested_range": list(trace.verdict.suggested_range)
            if trace.verdict and trace.verdict.suggested_range
            else None,
            "fit_reliability": trace.verdict.fit_reliability if trace.verdict else None,
            "target_node_id": trace.decision.target_node_id,
            "parameter_overrides": trace.decision.parameter_overrides,
            "reason": trace.decision.reason,
        }
        for trace in planner.traces
    ]


def _intervention_payload(outcome: AgentPlanOutcome) -> dict[str, Any] | None:
    intervention = outcome.intervention
    if intervention is None:
        return None
    return {
        "intervention_id": intervention.intervention_id,
        "status": intervention.status,
        "reason": intervention.reason,
        "session_status": intervention.session_status,
        "page_path": intervention.page_path,
        "notification_status": intervention.notification.get("status"),
    }


def _plan_outcome_payload(outcome: AgentPlanOutcome) -> dict[str, Any]:
    return {
        "escalation_reason": (
            outcome.escalation_reason.value if outcome.escalation_reason is not None else None
        ),
        "intervention": _intervention_payload(outcome),
        "intervention_error": outcome.intervention_error,
        "checkpoint_rejection": outcome.checkpoint_rejection,
        "transition": outcome.transition.value,
        "reason": outcome.reason,
        "session_id": outcome.session_id,
        "qid": outcome.qid,
        "source_execution_id": outcome.source_execution_id,
        "completed_nodes": outcome.completed_nodes,
        "attempts": outcome.attempts,
        "carried_overrides": outcome.carried_overrides,
        "node_path": outcome.node_path,
        "candidate_set_commit": (
            outcome.candidate_set_commit.model_dump(mode="json")
            if outcome.candidate_set_commit
            else None
        ),
        "planner_decisions": [
            {
                "target_node_id": decision.target_node_id,
                "reason": decision.reason,
                "parameter_overrides": decision.parameter_overrides,
            }
            for decision in outcome.planner_decisions
        ],
        "outcomes": [_outcome_payload(step) for step in outcome.outcomes],
    }


def run(argv: list[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "run-step" and args.apply_backend and not args.commit_candidate:
        parser.error("--apply-backend requires --commit")
    if (
        args.command == "run-plan"
        and args.planner == "evaluation"
        and any(
            node.commit_candidate or node.apply_backend or node.push_to_github for node in args.plan
        )
    ):
        parser.error(
            "--planner evaluation cannot be combined with per-node commit_candidate, "
            "apply_backend, or push_to_github; use --commit-on-success"
        )
    client = (
        QDashClient.from_env()
        if args.from_env
        else QDashClient.from_profile(args.profile or "default")
    )
    try:
        if args.command == "start-session":
            session = client.create_agent_session(
                chip_id=args.chip_id,
                policy={
                    "qids": args.qids,
                    "allowed_tasks": args.tasks,
                    "allowed_overrides": args.allowed_overrides,
                    "task_quality_gates": args.task_quality_gates,
                    "allow_reconfigure": args.allow_reconfigure,
                    "max_actions": args.max_actions,
                    "autonomy": args.autonomy,
                    "max_rounds_per_target": args.max_rounds_per_target,
                    "evaluation": args.evaluation,
                },
                expires_in_seconds=args.expires_in_seconds,
                skill_name=args.skill_name,
                skill_version=args.skill_version,
                skill_hash=args.skill_hash,
                model=_reported_model(args.model_provider, args.model_id),
            )
            if args.task_quality_gates and not session.policy.task_quality_gates:
                # A server that predates task_quality_gates ignores the field.
                print(
                    json.dumps(
                        {
                            "error": (
                                "QDash created the session without its task quality gates; "
                                "the server predates task_quality_gates. Do not run steps in "
                                "it: complete it and upgrade QDash first."
                            ),
                            "session_id": session.session_id,
                        },
                        sort_keys=True,
                    ),
                    file=sys.stderr,
                )
                return 1
            if session.policy.evaluation != args.evaluation:
                print(
                    json.dumps(
                        {
                            "error": "QDash created the session without its approved evaluation mode. "
                            "Do not run steps in it: complete it and upgrade QDash first.",
                            "session_id": session.session_id,
                        },
                        sort_keys=True,
                    ),
                    file=sys.stderr,
                )
                return 1
            print(json.dumps(session.model_dump(mode="json"), sort_keys=True))
            return 0

        if args.command == "run-plan":
            plan_runner = AgentPlanRunner(
                client,
                action_timeout_seconds=args.action_timeout_seconds,
                execution_timeout_seconds=args.execution_timeout_seconds,
                backend_apply_timeout_seconds=args.backend_apply_timeout_seconds,
                poll_interval_seconds=args.poll_interval_seconds,
            )
            planner = None
            max_node_executions = args.max_node_executions
            max_node_visits = None
            if args.planner == "evaluation":
                planner, refusal = _evaluation_planner(client, args)
                if refusal is not None:
                    print(json.dumps(refusal, sort_keys=True))
                    return 2
                if planner is None:
                    raise RuntimeError(
                        "evaluation planner returned neither a planner nor a refusal"
                    )
                # The session's round budget bounds every node visit, whichever rule
                # led back to the node, and the plan as a whole.
                max_node_visits = planner.max_rounds_per_target
                if max_node_executions is None:
                    max_node_executions = len(args.plan) * planner.max_rounds_per_target
            plan_outcome = plan_runner.run_plan(
                session_id=args.session_id,
                qid=args.qid,
                source_execution_id=args.source_execution_id,
                nodes=args.plan,
                max_pre_dispatch_retries=args.max_pre_dispatch_retries,
                max_node_executions=max_node_executions,
                commit_on_success=args.commit_on_success,
                planner=planner,
                max_node_visits=max_node_visits,
                idempotency_prefix=args.idempotency_prefix,
                record_interventions=args.record_intervention,
                planner_name=args.planner,
            )
            payload = _plan_outcome_payload(plan_outcome)
            if planner is not None:
                payload["evaluations"] = _planner_trace_payload(planner)
            print(json.dumps(payload, sort_keys=True))
            return 0 if plan_outcome.transition.value == "pass" else 2

        if args.command == "resume-plan":
            return _resume_plan(client, args)

        runner = AgentCalibrationRunner(
            client,
            action_timeout_seconds=args.action_timeout_seconds,
            execution_timeout_seconds=args.execution_timeout_seconds,
            backend_apply_timeout_seconds=args.backend_apply_timeout_seconds,
            poll_interval_seconds=args.poll_interval_seconds,
        )
        outcome = runner.run_step(
            session_id=args.session_id,
            task_name=args.task,
            qid=args.qid,
            source_execution_id=args.source_execution_id,
            candidate_parameter=args.candidate_parameter,
            parameter_overrides={
                str(key): float(value) for key, value in args.parameter_overrides.items()
            },
            diagnosis=args.diagnosis,
            reconfigure_before_task=args.reconfigure_before_task,
            commit_candidate=args.commit_candidate,
            apply_backend=args.apply_backend,
            push_to_github=args.push_to_github,
            action_idempotency_key=args.action_idempotency_key,
            commit_idempotency_key=args.commit_idempotency_key,
            backend_apply_idempotency_key=args.backend_apply_idempotency_key,
        )
        print(json.dumps(_outcome_payload(outcome), sort_keys=True))
        return 0 if outcome.transition.value == "pass" else 2
    finally:
        client.close()


def _resume_plan(client: QDashClient, args: argparse.Namespace) -> int:
    """Claim an authorized resume, continue the plan from its checkpoint, report the outcome."""
    try:
        intervention = client.get_agent_intervention(args.session_id, args.intervention_id)
    except QDashApiError as exc:
        print(json.dumps({"transition": "human_escalation", "reason": str(exc)}, sort_keys=True))
        return 2
    if intervention.status == "resumed":
        if not args.claim_key or args.claim_key != intervention.resume_claim_key:
            print(
                json.dumps(
                    {
                        "transition": "human_escalation",
                        "reason": (
                            "A runner already resumed this intervention; only its claim key "
                            "can continue it"
                        ),
                        "intervention_status": intervention.status,
                        "session_id": args.session_id,
                    },
                    sort_keys=True,
                )
            )
            return 2
        if intervention.resume_outcome is not None:
            # The resumed run already ended and its outcome is recorded: never run it again.
            recorded = intervention.resume_outcome
            print(
                json.dumps(
                    {
                        "transition": recorded.get("transition"),
                        "reason": recorded.get("reason", ""),
                        "already_recorded": True,
                        "follow_up_intervention_id": recorded.get("follow_up_intervention_id"),
                        "resumed_intervention_id": args.intervention_id,
                        "claim_key": args.claim_key,
                        "session_id": args.session_id,
                    },
                    sort_keys=True,
                )
            )
            return 0 if recorded.get("transition") == "pass" else 2
    if args.record_outcome is not None:
        return _record_outcome_only(client, args, intervention)
    if intervention.status not in {"resume_authorized", "resumed"}:
        print(
            json.dumps(
                {
                    "transition": "human_escalation",
                    "reason": (
                        f"The intervention is {intervention.status}; an expert must authorize "
                        "a resume in QDash first"
                    ),
                    "intervention_status": intervention.status,
                    "resume_blockers": intervention.resume_blockers,
                    "session_id": args.session_id,
                },
                sort_keys=True,
            )
        )
        return 2
    claim_key = args.claim_key or f"resume-{uuid4()}"
    print(
        f"qdash-agent: resuming with claim key {claim_key}; pass --claim-key {claim_key} "
        "to continue this resume if the run is interrupted",
        file=sys.stderr,
    )
    try:
        claimed = client.claim_agent_resume(
            args.session_id, args.intervention_id, claim_key=claim_key
        )
        nodes, state, settings = resume_state_from_intervention(claimed)
    except (QDashApiError, ValueError) as exc:
        print(
            json.dumps(
                {"transition": "human_escalation", "reason": f"Resume refused: {exc}"},
                sort_keys=True,
            )
        )
        return 2

    planner = None
    if settings["planner"] == "evaluation":
        planner, refusal = _evaluation_planner(client, args)
        if refusal is not None:
            print(json.dumps(refusal, sort_keys=True))
            return 2
    plan_runner = AgentPlanRunner(
        client,
        action_timeout_seconds=args.action_timeout_seconds,
        execution_timeout_seconds=args.execution_timeout_seconds,
        backend_apply_timeout_seconds=args.backend_apply_timeout_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
    )
    outcome = plan_runner.run_plan(
        session_id=args.session_id,
        qid=settings["qid"],
        source_execution_id=settings["source_execution_id"],
        nodes=nodes,
        max_pre_dispatch_retries=settings["max_pre_dispatch_retries"],
        max_node_executions=settings["max_node_executions"],
        commit_on_success=settings["commit_on_success"],
        planner=planner,
        max_node_visits=settings["max_node_visits"],
        idempotency_prefix=settings["idempotency_prefix"],
        record_interventions=args.record_intervention,
        resume=state,
        planner_name=settings["planner"],
    )
    payload = _plan_outcome_payload(outcome)
    payload["resumed_intervention_id"] = args.intervention_id
    payload["resumed_from_node_id"] = state.start_node_id
    payload["expert_guidance"] = state.guidance
    payload["claim_key"] = claim_key
    if planner is not None:
        payload["evaluations"] = _planner_trace_payload(planner)
    follow_up = outcome.intervention.intervention_id if outcome.intervention else None
    try:
        client.record_agent_resume_outcome(
            args.session_id,
            args.intervention_id,
            claim_key=claim_key,
            transition=outcome.transition.value,
            reason=outcome.reason,
            follow_up_intervention_id=follow_up,
        )
    except QDashApiError as exc:
        # The run ended but QDash does not know how, so the resume is not complete. Rerunning
        # resume-plan would run the plan again; recording the outcome alone does not.
        payload["resume_outcome_error"] = str(exc)
        print(json.dumps(payload, sort_keys=True))
        connection = "--from-env" if args.from_env else f"--profile {args.profile or 'default'}"
        command = (
            f"qdash-agent {connection} resume-plan --session-id {args.session_id} "
            f"--intervention-id {args.intervention_id} --claim-key {claim_key} "
            f"--record-outcome {outcome.transition.value}"
        )
        if follow_up is not None and follow_up != "":
            command += f" --follow-up-intervention-id {follow_up}"
        print(
            "qdash-agent: the resumed run ended but QDash did not record its outcome "
            f"({exc}). Do not run resume-plan again to fix this; record the outcome "
            f"without running anything: {command} --outcome-reason '...'",
            file=sys.stderr,
        )
        return 3
    print(json.dumps(payload, sort_keys=True))
    return 0 if outcome.transition.value == "pass" else 2


def _record_outcome_only(
    client: QDashClient, args: argparse.Namespace, intervention: AgentInterventionResponse
) -> int:
    """Record how an earlier resumed run ended, without claiming or running anything."""
    if intervention.status != "resumed" or not args.claim_key:
        print(
            json.dumps(
                {
                    "transition": "human_escalation",
                    "reason": (
                        "--record-outcome needs the --claim-key of the run that resumed this "
                        f"intervention; the intervention is {intervention.status}"
                    ),
                    "intervention_status": intervention.status,
                    "session_id": args.session_id,
                },
                sort_keys=True,
            )
        )
        return 2
    try:
        recorded = client.record_agent_resume_outcome(
            args.session_id,
            args.intervention_id,
            claim_key=args.claim_key,
            transition=args.record_outcome,
            reason=args.outcome_reason,
            follow_up_intervention_id=args.follow_up_intervention_id,
        )
    except QDashApiError as exc:
        print(
            json.dumps(
                {"transition": args.record_outcome, "resume_outcome_error": str(exc)},
                sort_keys=True,
            )
        )
        return 3
    print(
        json.dumps(
            {
                "transition": args.record_outcome,
                "reason": args.outcome_reason,
                "recorded": True,
                "intervention_status": recorded.status,
                "resumed_intervention_id": args.intervention_id,
                "claim_key": args.claim_key,
                "session_id": args.session_id,
            },
            sort_keys=True,
        )
    )
    return 0


def main() -> None:
    """Console-script entry point."""
    raise SystemExit(run())


if __name__ == "__main__":
    main()
