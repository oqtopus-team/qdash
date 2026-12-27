/** The agent-loop tools that dispatch a step or ask for a person: `qdash_run_agent_session_step` and `qdash_request_agent_human`. */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import { withAbort } from "../lib/connection/abort.js";
import { hostModelIdentity } from "../lib/connection/host-model.js";
import { qdashWebUrl } from "../lib/render/links.js";
import type {
  AgentActionResponse,
  AgentDecisionAssessment,
  AgentDecisionResponse,
  AgentInterventionReason,
} from "../lib/connection/qdash-connection.js";
import {
  actionOfCall,
  callIdempotencyKey,
  decideAgentStep,
  nextActionOfStep,
  SETTLED_EXECUTION_STATUSES,
  type AgentLoopContext,
} from "../lib/session/agent-loop.js";
import {
  actionSummary,
  ASSESSMENTS,
  connectionParams,
  INTERVENTION_REASONS,
  listDecisions,
  ownedSessionContext,
  recordCallDecision,
  refusedByQDash,
  undispatchedText,
  UNVERIFIED_SERVER,
  type AgentLoopDependencies,
  type ConnectionParams,
  type DecisionOutcome,
} from "../lib/session/agent-loop-calls.js";
import { toTextToolResult } from "../lib/query/results.js";

/** Registers registerAgentStepTools; see `registerAgentLoopTools`. */
export function registerAgentStepTools(pi: Pick<ExtensionAPI, "registerTool">, deps: AgentLoopDependencies): void {
  pi.registerTool({
    name: "qdash_run_agent_session_step",
    label: "QDash Run Agent Session Step",
    description:
      "Run one measurement in a QDash agent session you created and approved with autonomy auto: propose the task on one qubit with optional overrides, then dispatch it on the current calibration state with outputs staged as candidates. Runs without a per-call approval only inside that approved session and only for its creator, as QDash authenticates you; it refuses another user's session, and when the session is paused, expired, ended, out of budget, busy with a running action, or the step leaves its scope, and when it would repeat a finished identical measurement without repeatOfActionId. Commits nothing.",
    promptSnippet: "Run the next measurement inside an approved autonomous QDash agent session",
    promptGuidelines: [
      "Use qdash_run_agent_session_step only after qdash_get_agent_session_context reports may_run_step; give the evidence for the choice in rationale.",
      "After it dispatches, wait with qdash_wait_agent_action (waitForExecution true) and qdash_wait_execution, then read the result, figures, candidates, and task knowledge before choosing the next step.",
      "When the next step is unclear, the result has no documented recovery, or recovery failed, call qdash_request_agent_human instead of guessing.",
      "When the step follows a result, say how you judged it in assessment (pass, fail, inconclusive) and interpretation, citing the fit values and quality metrics you read; the tool records that, or your rationale, as the audit decision on the finished results no decision covers yet (or on evidenceActionIds).",
    ],
    parameters: Type.Object({
      ...connectionParams,
      sessionId: Type.String(),
      taskName: Type.String({ description: "A task the session allows." }),
      qid: Type.String({ description: "One qubit the session allows." }),
      parameterOverrides: Type.Optional(
        Type.Record(Type.String(), Type.Number(), {
          description:
            "Task inputs within the override bounds the session holds. A session qdash_create_agent_session created holds none, so leave this out there.",
        }),
      ),
      rationale: Type.String({
        description: "Why this step, citing the evidence (results, evaluation, task knowledge, expert guidance).",
      }),
      reconfigure: Type.Optional(
        Type.Boolean({ description: "Reconfigure the hardware before measuring; only when the session allows it." }),
      ),
      sourceExecutionId: Type.Optional(
        Type.String({ description: "Execution the step was decided from, recorded for provenance." }),
      ),
      repeatOfActionId: Type.Optional(
        Type.String({
          description: "The finished action this step deliberately measures again with identical settings.",
        }),
      ),
      assessment: Type.Optional(
        Type.Union(
          ASSESSMENTS.map((value) => Type.Literal(value)),
          {
            description:
              "How you judged the result this step follows: pass, fail, or inconclusive. Omit when you did not judge one.",
          },
        ),
      ),
      interpretation: Type.Optional(
        Type.String({
          description: "Your concise reading of that result for the audit (2000 characters); defaults to rationale.",
        }),
      ),
      evidenceActionIds: Type.Optional(
        Type.Array(Type.String(), {
          description:
            "Actions of this session whose results the decision reads; defaults to the finished results no decision covers yet.",
        }),
      ),
      evaluationIds: Type.Optional(
        Type.Array(Type.String(), { description: "qcal_evaluate evaluations of those results." }),
      ),
    }),
    async execute(
      toolCallId,
      params: ConnectionParams & {
        sessionId: string;
        taskName: string;
        qid: string;
        parameterOverrides?: Record<string, number>;
        rationale: string;
        reconfigure?: boolean;
        sourceExecutionId?: string;
        repeatOfActionId?: string;
        assessment?: AgentDecisionAssessment;
        interpretation?: string;
        evidenceActionIds?: string[];
        evaluationIds?: string[];
      },
      signal,
      _onUpdate,
      ctx,
    ) {
      // The host's current model, recorded with every record this call writes.
      const model = hostModelIdentity(ctx);
      const client = await deps.makeClient(params);
      const key = callIdempotencyKey("step", params.sessionId, toolCallId);
      const decisionKey = callIdempotencyKey("decision", params.sessionId, toolCallId);
      const details = { tool: "qdash_run_agent_session_step", sessionId: params.sessionId };
      const refuse = (reason: string, extra: Record<string, unknown> = {}) =>
        toTextToolResult(`Not run: ${reason}`, { reason, ...extra }, { ...details, refused: true, ...extra });
      let actionsById: (ids: string[]) => AgentActionResponse[] = () => [];
      // The decision on the results this step follows, linked to the action that carries it
      // out. It is recorded before the dispatch, and the dispatch waits for QDash to confirm
      // it, so no measurement runs without its decision in the audit. Null when the step
      // follows no result and carries no assessment.
      const audit = async (
        action: AgentActionResponse,
        evidence: string[],
        known: AgentDecisionResponse[] | null,
      ): Promise<DecisionOutcome | null> => {
        if (!evidence.length && !params.evaluationIds?.length && !params.interpretation && !params.assessment)
          return null;
        const evidenceActions = actionsById(evidence);
        return recordCallDecision(
          client,
          params.sessionId,
          decisionKey,
          {
            assessment: params.assessment,
            interpretation: params.interpretation?.trim() || params.rationale,
            nextAction: nextActionOfStep(evidenceActions, params),
            nextDetail: `${params.taskName} on ${params.qid}${Object.keys(params.parameterOverrides ?? {}).length ? ` with ${JSON.stringify(params.parameterOverrides)}` : ""}${action.decision === "authorized" ? "" : " (rejected by QDash, not executed)"}`,
            evidenceActionIds: evidence,
            evaluationIds: params.evaluationIds,
            nextActionId: action.action_id,
            model,
          },
          known,
          signal,
        );
      };
      const auditDetails = (outcome: DecisionOutcome | null) =>
        outcome === null
          ? {}
          : outcome.kind === "recorded"
            ? { decisionRecorded: true, decisionId: outcome.decision.decision_id }
            : {
                decisionRecorded: false,
                decisionOutcome: outcome.kind,
                ...(outcome.quotaFull ? { auditFull: true } : {}),
              };
      const dispatch = async (action: AgentActionResponse, how: string, outcome: DecisionOutcome | null) => {
        // Only a server that checks autonomous steps itself gets one dispatched.
        if (typeof action.autonomous !== "boolean") return refuse(UNVERIFIED_SERVER, { actionId: action.action_id });
        if (outcome !== null && outcome.kind !== "recorded") {
          const text = undispatchedText(outcome, action);
          return toTextToolResult(
            text,
            { reason: text, ...actionSummary(action) },
            { ...details, refused: true, actionId: action.action_id, ...auditDetails(outcome) },
          );
        }
        let executed: AgentActionResponse;
        try {
          executed = await withAbort(
            client.executeAgentAction(params.sessionId, action.action_id, {
              sourceExecutionId: params.sourceExecutionId,
              reconfigure: params.reconfigure ?? false,
              autonomous: true,
            }),
            signal,
            `Dispatching agent action ${action.action_id}`,
          );
        } catch (error) {
          const refusal = refusedByQDash(error);
          if (refusal === undefined) throw error;
          return refuse(
            `QDash refused to dispatch action ${action.action_id}: ${refusal}. Nothing was dispatched; the action stays authorized. Read qdash_get_agent_session_context before the next step.${outcome ? `\n${outcome.line}` : ""}`,
            { actionId: action.action_id, ...auditDetails(outcome) },
          );
        }
        const text = [
          `${how} action ${executed.action_id}: ${executed.task_name} on ${executed.qids.join(", ")}; execution ${executed.execution_status}${executed.execution_id ? ` ${executed.execution_id}` : ""}${executed.operation_id ? ` (operation ${executed.operation_id})` : ""}.`,
          "Outputs stay staged as candidates; nothing was committed.",
          ...(outcome ? [outcome.line] : []),
          `Next: qdash_wait_agent_action with sessionId ${params.sessionId}, actionId ${executed.action_id}, waitForExecution true; then qdash_wait_execution, and read the result before choosing another step.`,
        ].join("\n");
        return toTextToolResult(text, actionSummary(executed), {
          ...details,
          actionId: executed.action_id,
          dispatched: true,
          ...auditDetails(outcome),
        });
      };
      const rejectedText = (action: AgentActionResponse, lead: string, outcome: DecisionOutcome | null) =>
        toTextToolResult(`${lead}${outcome ? `\n${outcome.line}` : ""}`, actionSummary(action), {
          ...details,
          refused: true,
          actionId: action.action_id,
          ...auditDetails(outcome),
        });

      // The grant belongs to the user who approved the session, as QDash authenticates them.
      const { context, actions, decisions, decisionsUnavailable, refusal } = await ownedSessionContext(
        client,
        params.sessionId,
        signal,
      );
      if (refusal) return refuse(refusal, { state: context.state, createdBy: context.session.created_by });
      const byId = new Map(actions.map((action) => [action.action_id, action]));
      actionsById = (ids) => ids.flatMap((id) => (byId.has(id) ? [byId.get(id)!] : []));
      const unknownEvidence = (params.evidenceActionIds ?? []).filter((id) => !byId.has(id));
      if (unknownEvidence.length) {
        return refuse(
          `${unknownEvidence.join(", ")} ${unknownEvidence.length === 1 ? "is not an action" : "are not actions"} of session ${params.sessionId}; nothing was proposed.`,
          { unknown: unknownEvidence },
        );
      }
      // Without the session's decisions, the step cannot tell which results still need one.
      // It runs only when it follows no result and states no assessment, so nothing it would
      // record is lost; otherwise it stops before proposing, so no budget is used.
      if (decisionsUnavailable) {
        const followsResult = actions.some(
          (action) =>
            action.action_type === "run_task" &&
            action.decision === "authorized" &&
            SETTLED_EXECUTION_STATUSES.has(String(action.execution_status).toLowerCase()),
        );
        if (followsResult || params.evidenceActionIds?.length || params.interpretation || params.assessment) {
          const reason = decisionsUnavailable.unsupported
            ? "this QDash does not record audit decisions, and a step that follows a result needs its decision recorded first. Nothing was proposed or dispatched. Use the reviewed tools (qdash_submit_agent_action, qdash_execute_agent_action) with per-call approval, or a QDash release that records decisions."
            : `QDash did not list the session's audit decisions (${decisionsUnavailable.reason}), so the step cannot record the decision on the results it follows. Nothing was proposed or dispatched; try again once QDash answers.`;
          return refuse(reason, { state: context.state, decisionRecorded: false });
        }
      }
      const evidence = params.evidenceActionIds ?? (decisions === null ? [] : context.undecided_results);

      // A replay of this call (the host was interrupted) continues the action it created.
      const replayed = actionOfCall(actions, key);
      if (replayed) {
        const outcome = await audit(replayed, evidence, decisions);
        if (replayed.decision !== "authorized")
          return rejectedText(replayed, `Not run: QDash rejected this step earlier: ${replayed.reason}`, outcome);
        return dispatch(replayed, "Continued", outcome);
      }

      const decision = decideAgentStep(context, actions, params);
      if (decision.kind === "refuse") {
        return toTextToolResult(
          `Not run: ${decision.reason}`,
          { state: context.state, reason: decision.reason, next: context.next },
          { ...details, refused: true, state: context.state },
        );
      }
      if (decision.kind === "reuse") {
        const action = actions.find((item) => item.action_id === decision.actionId)!;
        return dispatch(action, "Dispatched the earlier authorized", await audit(action, evidence, decisions));
      }
      let proposed: AgentActionResponse;
      try {
        proposed = await withAbort(
          client.submitAgentAction(params.sessionId, {
            idempotencyKey: key,
            expectedStateVersion: context.session.state_version,
            actionType: "run_task",
            taskName: params.taskName,
            qids: [params.qid],
            parameterOverrides: params.parameterOverrides,
            diagnosis: params.rationale,
            autonomous: true,
            repeatOfActionId: params.repeatOfActionId,
            model,
          }),
          signal,
          "Proposing agent action",
        );
      } catch (error) {
        const refusal = refusedByQDash(error);
        if (refusal === undefined) throw error;
        return refuse(
          `QDash refused the step: ${refusal}. Nothing was recorded and no action budget was used. Read qdash_get_agent_session_context before choosing again.`,
          { state: context.state },
        );
      }
      if (proposed.decision === "authorized" && proposed.autonomous !== true) {
        return refuse(UNVERIFIED_SERVER, { actionId: proposed.action_id });
      }
      byId.set(proposed.action_id, proposed);
      const outcome = await audit(proposed, evidence, decisions);
      if (proposed.decision !== "authorized") {
        return rejectedText(
          proposed,
          `Not run: QDash rejected the step: ${proposed.reason}. The proposal used one action of the session budget; it was not executed.`,
          outcome,
        );
      }
      return dispatch(proposed, "Dispatched", outcome);
    },
  });

  pi.registerTool({
    name: "qdash_request_agent_human",
    label: "QDash Request Human",
    description:
      "Stop an autonomous QDash agent session you created and approved for a person: record an intervention with the reason, a short summary, the question for the expert, and the actions tried. QDash pauses the session (no new measurement, commit, or apply starts in it) and announces the intervention to its plugin hooks, such as the Slack plugin when installed; the expert answers on the QDash intervention page. Uses no action budget.",
    promptSnippet: "Pause an autonomous QDash agent session and ask an expert",
    promptGuidelines: [
      "Use qdash_request_agent_human when a result has no documented next step, recovery is exhausted or failed, the evaluation is unreliable, QDash reports an error, or the next step would leave the session's scope.",
      "Ask one concrete question and list the actions you tried in attemptActionIds, so the expert sees the executions and results.",
      "Afterwards start nothing in the session: wait with qdash_wait_agent_intervention or tell the user, and continue only after qdash_get_agent_session_context shows the expert's answer.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      sessionId: Type.String(),
      reason: Type.Union(
        INTERVENTION_REASONS.map((reason) => Type.Literal(reason)),
        {
          description:
            "unknown_outcome, recovery_exhausted, evaluation_failed, platform_error, policy_limit, or agent_request.",
        },
      ),
      summary: Type.String({ description: "What happened, in at most a few sentences (2000 characters)." }),
      question: Type.String({ description: "The concrete question for the expert (2000 characters)." }),
      taskName: Type.Optional(Type.String()),
      qids: Type.Optional(Type.Array(Type.String())),
      attemptActionIds: Type.Optional(
        Type.Array(Type.String(), { description: "Actions of this session the expert should look at, at most 20." }),
      ),
      assessment: Type.Optional(
        Type.Union(
          ASSESSMENTS.map((value) => Type.Literal(value)),
          {
            description:
              "How you judged the latest result: pass, fail, or inconclusive. Omit when you did not judge one.",
          },
        ),
      ),
    }),
    async execute(
      toolCallId,
      params: ConnectionParams & {
        sessionId: string;
        reason: AgentInterventionReason;
        summary: string;
        question: string;
        taskName?: string;
        qids?: string[];
        attemptActionIds?: string[];
        assessment?: AgentDecisionAssessment;
      },
      signal,
      _onUpdate,
      ctx,
    ) {
      // The host's current model, recorded with every record this call writes.
      const model = hostModelIdentity(ctx);
      const client = await deps.makeClient(params);
      const key = callIdempotencyKey("human", params.sessionId, toolCallId);
      const decisionKey = callIdempotencyKey("decision", params.sessionId, toolCallId);
      const details = { tool: "qdash_request_agent_human", sessionId: params.sessionId };
      const existing = (await withAbort(client.listAgentInterventions(params.sessionId), signal, "Interventions")).find(
        (item) => item.idempotency_key === key,
      );
      let context: AgentLoopContext | undefined;
      let actions: AgentActionResponse[] = [];
      let decisions: AgentDecisionResponse[] | null = null;
      if (!existing) {
        let refusal: string | null;
        ({ context, actions, decisions, refusal } = await ownedSessionContext(client, params.sessionId, signal));
        if (refusal) {
          return toTextToolResult(
            `Not recorded: ${refusal}`,
            { state: context.state, reason: refusal },
            { ...details, refused: true, state: context.state },
          );
        }
        if (!context.may_request_human) {
          const reason =
            context.state === "confirm_each"
              ? "This session was approved with autonomy confirm_each; ask for a person with qdash_submit_agent_action (request_human), which the user approves."
              : context.state === "in_flight"
                ? `${context.next} Then record the intervention with the finished result.`
                : context.next;
          return toTextToolResult(
            `Not recorded: ${reason}`,
            { state: context.state, reason },
            { ...details, refused: true, state: context.state },
          );
        }
      }
      const byId = new Map(actions.map((action) => [action.action_id, action]));
      const unknown = (params.attemptActionIds ?? []).filter((id) => !existing && !byId.has(id));
      if (unknown.length) {
        return toTextToolResult(
          `Not recorded: ${unknown.join(", ")} ${unknown.length === 1 ? "is not an action" : "are not actions"} of session ${params.sessionId}.`,
          { unknown },
          { ...details, refused: true },
        );
      }
      const attempts = (params.attemptActionIds ?? []).slice(0, 20).flatMap((id) => {
        const action = byId.get(id);
        if (!action) return [];
        return [
          {
            action_id: action.action_id,
            task_name: action.task_name ?? "",
            qid: action.qids[0] ?? "",
            status: String(action.execution_status).slice(0, 200),
            reason: (action.diagnosis || action.reason || "").slice(0, 1000),
            ...(action.execution_id ? { execution_id: action.execution_id } : {}),
          },
        ];
      });
      let intervention = existing;
      if (!intervention) {
        try {
          intervention = await withAbort(
            client.createAgentIntervention(params.sessionId, {
              idempotencyKey: key,
              reason: params.reason,
              summary: params.summary.slice(0, 2000),
              question: params.question.slice(0, 2000),
              taskName: params.taskName,
              qids: params.qids,
              attempts,
              autonomous: true,
              model,
            }),
            signal,
            "Recording intervention",
          );
        } catch (error) {
          const refusal = refusedByQDash(error);
          if (refusal === undefined) throw error;
          return toTextToolResult(
            `Not recorded: QDash refused the intervention: ${refusal}`,
            { reason: refusal },
            { ...details, refused: true },
          );
        }
      }
      // The escalation is a decision too: recorded after the intervention, so the session is
      // already paused and the expert asked whatever becomes of the decision, and linked to
      // it. Recording changes no session state. A decision QDash did not store (a full audit,
      // a refusal, no answer) is reported as missing, never as recorded.
      if (existing) decisions = (await listDecisions(client, params.sessionId, signal)).items;
      const evidence = params.attemptActionIds?.length ? params.attemptActionIds : (context?.undecided_results ?? []);
      const recorded = await recordCallDecision(
        client,
        params.sessionId,
        decisionKey,
        {
          assessment: params.assessment,
          interpretation: params.summary,
          nextAction: "request_human",
          nextDetail: params.question,
          evidenceActionIds: evidence,
          interventionId: intervention.intervention_id,
          model,
        },
        decisions,
        signal,
        "escalation decision",
      );
      const auditLine =
        recorded.kind === "recorded"
          ? recorded.line
          : `${recorded.line} The intervention is recorded regardless and holds the summary and the question; the audit shows this escalation without a decision.`;
      const page = qdashWebUrl(client, intervention.page_path);
      const paused = intervention.pauses_session && intervention.session_status === "waiting_for_human";
      const text = [
        `Recorded intervention ${intervention.intervention_id} (${intervention.reason}). ${paused ? "The session is paused until an expert answers in QDash." : `The session is ${intervention.session_status}; the record cannot resume it.`}`,
        `Question: ${intervention.question}`,
        `Intervention page: ${page}`,
        auditLine,
        "Start no measurement, commit, apply, flow, or calibration run for this session now. Wait with qdash_wait_agent_intervention or tell the user; continue only after qdash_get_agent_session_context shows the expert's answer.",
      ].join("\n");
      const decisionDetails =
        recorded.kind === "recorded"
          ? { decisionRecorded: true, decisionId: recorded.decision.decision_id }
          : {
              decisionRecorded: false,
              decisionOutcome: recorded.kind,
              ...(recorded.quotaFull ? { auditFull: true } : {}),
            };
      return toTextToolResult(text, intervention, {
        ...details,
        interventionId: intervention.intervention_id,
        paused,
        pageUrl: page,
        ...decisionDetails,
      });
    },
  });
}
