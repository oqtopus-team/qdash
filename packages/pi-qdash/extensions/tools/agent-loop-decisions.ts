/** The agent-loop tools that record a decision or commit a session update: `qdash_record_agent_decision` and `qdash_commit_agent_session_update`. */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import { withAbort } from "../lib/connection/abort.js";
import { errorText, sdkStatusCode } from "../lib/connection/errors.js";
import { hostModelIdentity } from "../lib/connection/host-model.js";
import type {
  AgentCandidateCommitResponse,
  AgentCandidateResponse,
  AgentDecisionAssessment,
  AgentDecisionNextAction,
} from "../lib/connection/qdash-connection.js";
import { callIdempotencyKey, sessionOwnerRefusal } from "../lib/session/agent-loop.js";
import {
  ASSESSMENTS,
  connectionParams,
  listDecisions,
  NEXT_ACTIONS,
  ownedSessionContext,
  QUOTA_FULL,
  recordCallDecision,
  refusedByQDash,
  REQUEST_HUMAN_DECISION_NOTE,
  signedInUser,
  type AgentLoopDependencies,
  type ConnectionParams,
} from "../lib/session/agent-loop-calls.js";
import { toTextToolResult } from "../lib/query/results.js";

/** Registers registerAgentDecisionTools; see `registerAgentLoopTools`. */
export function registerAgentDecisionTools(pi: Pick<ExtensionAPI, "registerTool">, deps: AgentLoopDependencies): void {
  pi.registerTool({
    name: "qdash_record_agent_decision",
    label: "QDash Record Agent Decision",
    description:
      "Append your decision to a QDash agent session's audit: how you judged a result, your concise reasoning citing the evidence, and the next step you chose. QDash checks that every cited action, evaluation, intervention, and earlier decision belongs to the session and freezes what its records say about the cited results. Works in your own session in any status, including a paused or ended one; it changes no session state and runs nothing. Records are append-only: to correct one, record a new decision with supersedesDecisionId.",
    promptSnippet: "Record your reading of a result and your next step in a QDash agent session's audit",
    promptGuidelines: [
      "qdash_run_agent_session_step and qdash_request_agent_human already record a decision from their rationale or summary; call qdash_record_agent_decision for a decision no step carries: a result you accept before proposing a commit, a target you skip, stopping, or finishing the goal.",
      "Write the interpretation as the evidence and the conclusion (fit values, quality metrics, evaluation status, task-knowledge criterion), in a few sentences. Do not paste raw arrays, logs, or credentials.",
      "Never claim a commit or apply happened in a decision; QDash records those itself.",
      "nextAction request_human only records your choice; it opens no intervention and pauses nothing. To stop for an expert, call qdash_request_agent_human, which records the decision itself.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      sessionId: Type.String(),
      assessment: Type.Optional(
        Type.Union(
          ASSESSMENTS.map((value) => Type.Literal(value)),
          { description: "pass, fail, or inconclusive; omit when you did not judge a result." },
        ),
      ),
      interpretation: Type.String({ description: "Your concise reasoning, citing the evidence (2000 characters)." }),
      nextAction: Type.Union(
        NEXT_ACTIONS.map((value) => Type.Literal(value)),
        {
          description:
            "next_task, repeat, adjust_and_retry, rollback, propose_commit, request_human, skip_target, complete, or stop.",
        },
      ),
      nextDetail: Type.Optional(Type.String({ description: "The chosen next step in a few words (500 characters)." })),
      evidenceActionIds: Type.Optional(
        Type.Array(Type.String(), {
          description: "Actions of this session whose results the decision reads, at most 20.",
        }),
      ),
      evaluationIds: Type.Optional(
        Type.Array(Type.String(), { description: "Evaluations of those results, at most 20." }),
      ),
      nextActionId: Type.Optional(
        Type.String({ description: "The action of this session that carries out the next step, when one exists." }),
      ),
      interventionId: Type.Optional(
        Type.String({ description: "The intervention of this session the decision opened or acts on." }),
      ),
      supersedesDecisionId: Type.Optional(
        Type.String({ description: "An earlier decision of this session this one corrects." }),
      ),
    }),
    async execute(
      toolCallId,
      params: ConnectionParams & {
        sessionId: string;
        assessment?: AgentDecisionAssessment;
        interpretation: string;
        nextAction: AgentDecisionNextAction;
        nextDetail?: string;
        evidenceActionIds?: string[];
        evaluationIds?: string[];
        nextActionId?: string;
        interventionId?: string;
        supersedesDecisionId?: string;
      },
      signal,
      _onUpdate,
      ctx,
    ) {
      // The host's current model, recorded with every record this call writes.
      const model = hostModelIdentity(ctx);
      const client = await deps.makeClient(params);
      const key = callIdempotencyKey("decision", params.sessionId, toolCallId);
      const details = { tool: "qdash_record_agent_decision", sessionId: params.sessionId };
      const [session, username, listed] = await Promise.all([
        withAbort(client.getAgentSession(params.sessionId), signal, `Agent session ${params.sessionId}`),
        signedInUser(client, signal),
        listDecisions(client, params.sessionId, signal),
      ]);
      const decisions = listed.items;
      const refusal = sessionOwnerRefusal(session, username);
      if (refusal)
        return toTextToolResult(`Not recorded: ${refusal}`, { reason: refusal }, { ...details, refused: true });
      const existing = decisions?.find((item) => item.idempotency_key === key);
      let decision = existing;
      if (!decision) {
        try {
          decision = await withAbort(
            client.recordAgentDecision(params.sessionId, {
              idempotencyKey: key,
              assessment: params.assessment,
              interpretation: params.interpretation.slice(0, 2000),
              nextAction: params.nextAction,
              nextDetail: params.nextDetail?.slice(0, 500),
              evidenceActionIds: params.evidenceActionIds,
              evaluationIds: params.evaluationIds,
              nextActionId: params.nextActionId,
              interventionId: params.interventionId,
              supersedesDecisionId: params.supersedesDecisionId,
              model,
            }),
            signal,
            "Recording the decision",
          );
        } catch (error) {
          if (signal?.aborted) throw error;
          const status = sdkStatusCode(error);
          if (status === undefined || status >= 500) {
            const reason = errorText(error);
            return toTextToolResult(
              `Not confirmed: QDash did not confirm the decision record (${reason}); it may or may not be stored, so do not report it as recorded. Check the session's decisions with qdash_get_agent_session_context or qdash_get_agent_session_audit before recording it again.`,
              { reason },
              { ...details, refused: true, decisionRecorded: false, decisionOutcome: "uncertain" },
            );
          }
          const reason = status === 404 || status === 405 ? "this QDash does not record decisions" : errorText(error);
          const full = status === 409 && QUOTA_FULL.test(reason);
          return toTextToolResult(
            `Not recorded: QDash refused the decision: ${reason}${full ? ". The session's audit holds no more decisions; report to the user instead." : ""}`,
            { reason },
            { ...details, refused: true, decisionRecorded: false, ...(full ? { auditFull: true } : {}) },
          );
        }
      }
      const snapshot = decision.evidence_snapshot as { actions?: Array<Record<string, unknown>> };
      const cited = (snapshot.actions ?? []).map(
        (item) =>
          `- ${String(item.action_id)}: ${String(item.task_name ?? item.action_type)} ${String(item.execution_status ?? "")}${item.task_id ? `, task ${String(item.task_id)}` : ""}`,
      );
      const text = [
        `${existing ? "Already recorded" : "Recorded"} decision ${decision.decision_id}: ${decision.assessment ?? "no assessment"}; next ${decision.next_action}${decision.next_detail ? ` (${decision.next_detail})` : ""}.`,
        ...(cited.length ? ["Evidence QDash froze with it:", ...cited] : []),
        "It changes no session state; read the timeline with qdash_get_agent_session_audit.",
        // Only while the session runs: a paused session already has its intervention.
        ...(decision.next_action === "request_human" && !decision.intervention_id && session.status === "active"
          ? [REQUEST_HUMAN_DECISION_NOTE]
          : []),
      ].join("\n");
      return toTextToolResult(text, decision, { ...details, decisionId: decision.decision_id });
    },
  });

  pi.registerTool({
    name: "qdash_commit_agent_session_update",
    label: "QDash Commit Agent Session Update",
    description:
      "Commit one accepted candidate of a completed measurement in a QDash agent session you created whose approval granted parameter updates (policy.parameter_updates), and write it to the backend when that approval also granted apply_backend. Runs without a per-call approval only for the session's creator, as QDash authenticates you, and only for the approved parameters, tasks, and qubits. It first records your pass assessment of exactly that measurement in the audit; QDash then refuses the update unless that pass, the candidate bounds, the session's quality gates, the task's completion checks, and the current session and calibration state all hold. QDash records the old and new value, the assessment, and the authority. Never use it for a failed, uncertain, rejected, or unexplained result: commit nothing and call qdash_request_agent_human.",
    promptSnippet: "Commit a passing candidate under the update authority the user approved with the session",
    promptGuidelines: [
      "Use qdash_commit_agent_session_update only when qdash_get_agent_session_context shows parameter updates granted for that parameter and task, the measurement completed, its candidate is accepted, and you judge the result a clear pass from the fit values, quality metrics, figures, and task knowledge.",
      "Commit the value a dependent step needs before running that step; QDash refuses the dependent step until the update is committed (and applied, when apply is granted).",
      "A failed, uncertain, rejected, or unexplained result is never committed: call qdash_request_agent_human, cite the action, and wait for the expert. Their guidance is evidence, not permission to commit that result.",
      "Sessions without granted updates keep the reviewed qdash_commit_agent_candidate and qdash_apply_agent_candidate_commit, which the user approves per call.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      sessionId: Type.String(),
      actionId: Type.String({ description: "The completed measurement whose candidate is committed." }),
      parameterName: Type.String({ description: "A parameter the session's approval grants updates of." }),
      interpretation: Type.String({
        description:
          "Why the result is a pass, citing the fit values, quality metrics, and figures you read (2000 characters). Recorded as your pass assessment.",
      }),
      evaluationIds: Type.Optional(
        Type.Array(Type.String(), { description: "qcal_evaluate evaluations of that result." }),
      ),
    }),
    async execute(
      toolCallId,
      params: ConnectionParams & {
        sessionId: string;
        actionId: string;
        parameterName: string;
        interpretation: string;
        evaluationIds?: string[];
      },
      signal,
      _onUpdate,
      ctx,
    ) {
      // The host's current model, recorded with the pass decision this update rests on.
      const model = hostModelIdentity(ctx);
      const client = await deps.makeClient(params);
      const details = {
        tool: "qdash_commit_agent_session_update",
        sessionId: params.sessionId,
        actionId: params.actionId,
      };
      const refuse = (reason: string, extra: Record<string, unknown> = {}) =>
        toTextToolResult(`Not committed: ${reason}`, { reason, ...extra }, { ...details, refused: true, ...extra });
      const ask = "Commit nothing; call qdash_request_agent_human citing the action, and wait for the expert.";

      const { context, actions, decisions, refusal } = await ownedSessionContext(client, params.sessionId, signal);
      if (refusal) return refuse(refusal, { createdBy: context.session.created_by });
      // A server that predates update authority returns no parameter_updates and would ignore
      // the autonomous flag, so only a grant QDash itself returned is used.
      const grant = context.session.scope.parameter_updates;
      if (!grant) {
        return refuse(
          `the approval of session ${params.sessionId} did not grant parameter updates, or this QDash does not support them. Use qdash_commit_agent_candidate, which the user approves per call, or ask the user to approve a session that grants updates.`,
        );
      }
      if (!["ready", "budget_exhausted"].includes(context.state) || !context.snapshot_consistent) {
        return refuse(context.next, { state: context.state });
      }
      const action = actions.find((item) => item.action_id === params.actionId);
      if (!action) return refuse(`${params.actionId} is not an action of session ${params.sessionId}.`);
      if (!grant.parameters.includes(params.parameterName)) {
        return refuse(
          `the approval grants updates of ${grant.parameters.join(", ")} only, not ${params.parameterName}. Its candidate stays staged for reference; it does not block committing a granted parameter of the same result, and the grant cannot be widened in this session.`,
        );
      }
      if (!action.task_name || !grant.tasks.includes(action.task_name)) {
        return refuse(
          `the approval grants updates from ${grant.tasks.join(", ")} only, not ${action.task_name ?? "this action"}.`,
        );
      }
      if (String(action.execution_status).toLowerCase() !== "completed") {
        return refuse(`action ${action.action_id} did not complete (${action.execution_status}). ${ask}`);
      }
      let candidates: AgentCandidateResponse[];
      try {
        candidates = await withAbort(
          client.listAgentActionCandidates(params.sessionId, params.actionId),
          signal,
          `Candidates of ${params.actionId}`,
        );
      } catch (error) {
        if (signal?.aborted) throw error;
        return refuse(`QDash could not read the candidates of ${params.actionId} (${errorText(error)}). ${ask}`);
      }
      const candidate = candidates.find((item) => item.parameter_name === params.parameterName);
      if (!candidate)
        return refuse(
          `the result of ${params.actionId} has no ${params.parameterName} candidate (missing evidence). ${ask}`,
        );
      if (!candidate.accepted)
        return refuse(
          `QDash's gate rejected ${params.parameterName} = ${candidate.value} (${candidate.reason}). ${ask}`,
        );

      const assessed = await recordCallDecision(
        client,
        params.sessionId,
        callIdempotencyKey("decision", params.sessionId, toolCallId),
        {
          assessment: "pass",
          interpretation: params.interpretation,
          nextAction: "propose_commit",
          nextDetail: `commit ${params.parameterName} = ${candidate.value}${candidate.unit ? ` ${candidate.unit}` : ""} from ${params.actionId}`,
          evidenceActionIds: [params.actionId],
          evaluationIds: params.evaluationIds,
          model,
        },
        decisions,
        signal,
        "assessment",
      );
      if (assessed.kind !== "recorded") {
        return refuse(
          `QDash did not record the pass assessment the update rests on (${assessed.reason}). Nothing was committed; call the tool again once QDash answers.`,
          { decisionRecorded: false },
        );
      }
      let commit: AgentCandidateCommitResponse;
      try {
        commit = await withAbort(
          client.commitAgentActionCandidate(params.sessionId, params.actionId, params.parameterName, {
            idempotencyKey: callIdempotencyKey("update", params.sessionId, toolCallId),
            // The version the assessment was recorded at, so a replay of this call sends the same request.
            expectedStateVersion: assessed.decision.session_state_version_at_record,
            taskId: candidate.task_id,
            autonomous: true,
            decisionId: assessed.decision.decision_id,
          }),
          signal,
          `Committing ${params.parameterName}`,
        );
      } catch (error) {
        const refused = refusedByQDash(error);
        if (refused === undefined) throw error;
        return refuse(`QDash refused the update: ${refused}. Nothing was committed.\n${assessed.line}`, {
          decisionId: assessed.decision.decision_id,
        });
      }
      if (commit.authority !== "session_policy") {
        return toTextToolResult(
          `QDash did not confirm that it committed commit ${commit.commit_id} under the session's update authority (authority ${commit.authority ?? "missing"}). Stop and tell the user; run no dependent step.`,
          commit,
          { ...details, refused: true, commitId: commit.commit_id },
        );
      }
      const before = (commit.before_snapshot as { value?: unknown } | null | undefined)?.value;
      const lines = [
        `Committed ${commit.parameter_name} = ${commit.value}${candidate.unit ? ` ${candidate.unit}` : ""} on ${commit.qid} (commit ${commit.commit_id}, was ${before ?? "unset"}) under the update authority the user approved with the session; QDash recorded the old and new value, your pass assessment, and its own gate checks.`,
        assessed.line,
      ];
      let applied: AgentCandidateCommitResponse | undefined;
      if (grant.apply_backend) {
        try {
          applied = await withAbort(
            client.applyAgentCandidateCommit(params.sessionId, commit.commit_id, {
              idempotencyKey: callIdempotencyKey("apply", params.sessionId, toolCallId),
              expectedStateVersion: commit.state_version_after,
              autonomous: true,
            }),
            signal,
            `Applying commit ${commit.commit_id}`,
          );
          lines.push(
            `Backend apply ${applied.backend_status}${applied.backend_operation_id ? ` (operation ${applied.backend_operation_id})` : ""}. Wait for it with qdash_wait_agent_candidate_apply before a dependent step; if it fails, call qdash_request_agent_human.`,
          );
        } catch (error) {
          const refused = refusedByQDash(error);
          if (refused === undefined) throw error;
          lines.push(
            `QDash refused the backend apply: ${refused}. The value is committed in QDash but not applied. ${ask}`,
          );
        }
      } else {
        lines.push("The approval did not grant backend apply: the value is in QDash's calibration state only.");
      }
      return toTextToolResult(
        lines.join("\n"),
        { commit, apply: applied ?? null },
        {
          ...details,
          commitId: commit.commit_id,
          committed: true,
          applied: applied?.backend_status ?? null,
          decisionId: assessed.decision.decision_id,
        },
      );
    },
  });
}
