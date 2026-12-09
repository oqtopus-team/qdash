/**
 * Session reads, decision records, and shared parameters of the agent-loop tools
 * (`extensions/tools/agent-loop*.ts`); see `registerAgentLoopTools` for the loop itself.
 */
import { Type } from "typebox";

import { withAbort } from "../connection/abort.js";
import { CONFIG_PATH_DESCRIPTION, PROFILE_DESCRIPTION } from "../connection/connection.js";
import { errorText, sdkStatusCode } from "../connection/errors.js";
import type {
  AgentActionResponse,
  AgentCandidateResponse,
  AgentDecisionAssessment,
  AgentDecisionNextAction,
  AgentDecisionResponse,
  AgentModelIdentity,
  QDashConnection,
} from "../connection/qdash-connection.js";
import { qdashWebUrl } from "../render/links.js";
import { buildAgentLoopContext, candidateActionIds, sessionOwnerRefusal, type AgentLoopContext } from "./agent-loop.js";

export type ConnectionParams = { profile?: string; configPath?: string; useEnv?: boolean };

export type AgentLoopDependencies = {
  makeClient(params: ConnectionParams): Promise<QDashConnection>;
};

export const connectionParams = {
  profile: Type.Optional(Type.String({ description: PROFILE_DESCRIPTION })),
  configPath: Type.Optional(Type.String({ description: CONFIG_PATH_DESCRIPTION })),
  useEnv: Type.Optional(Type.Boolean({ description: "Force QDASH_* environment variables instead of a profile." })),
};

export const SESSION_STATUSES = ["active", "waiting_for_human", "completed", "cancelled", "expired"] as const;
export type SessionStatus = (typeof SESSION_STATUSES)[number];

export const INTERVENTION_REASONS = [
  "unknown_outcome",
  "recovery_exhausted",
  "evaluation_failed",
  "platform_error",
  "policy_limit",
  "agent_request",
] as const;

export const ASSESSMENTS = ["pass", "fail", "inconclusive"] as const;
export const NEXT_ACTIONS = [
  "next_task",
  "repeat",
  "adjust_and_retry",
  "rollback",
  "propose_commit",
  "request_human",
  "skip_target",
  "complete",
  "stop",
] as const;

/** Most reads of a session's history while its state version keeps changing. */
export const SNAPSHOT_ATTEMPTS = 3;

/** Said after a decision, in an active session, whose next step is request_human but which names no intervention. */
export const REQUEST_HUMAN_DECISION_NOTE =
  "This decision opened no intervention and the session is not paused: it only records that a person should decide. To ask an expert through QDash, call qdash_request_agent_human; if you are asking the user in this conversation instead, say so in your answer.";

/**
 * The loop context of a session, read from QDash; candidates only when asked for.
 *
 * The history is read between two reads of the session. When both show the
 * same state version, no submission, commit, pause, or answer happened in
 * between, so the history holds every action that version counted (QDash
 * writes an action's record before any later read returns its version). When
 * the version keeps changing for `SNAPSHOT_ATTEMPTS` reads, the context says
 * so and allows no step. Dispatch progress does not change the version; QDash
 * checks running measurements itself when an autonomous step is submitted and
 * dispatched.
 */
export async function loadAgentLoopContext(
  client: QDashConnection,
  sessionId: string,
  options: { withCandidates?: boolean; signal?: AbortSignal } = {},
): Promise<{
  context: AgentLoopContext;
  actions: AgentActionResponse[];
  decisions: AgentDecisionResponse[] | null;
  decisionsUnavailable: DecisionsUnavailable | null;
}> {
  const read = <T>(promise: Promise<T>, what: string) => withAbort(promise, options.signal, what);
  let session = await read(client.getAgentSession(sessionId), `Agent session ${sessionId}`);
  let actions: AgentActionResponse[] = [];
  let interventions: Awaited<ReturnType<QDashConnection["listAgentInterventions"]>> = [];
  let listed: DecisionList = { items: null, unavailable: { unsupported: false, reason: "not read" } };
  let consistent = false;
  for (let attempt = 0; attempt < SNAPSHOT_ATTEMPTS && !consistent; attempt++) {
    [actions, interventions, listed] = await Promise.all([
      read(client.listAgentActions(sessionId), `Agent actions of ${sessionId}`),
      read(client.listAgentInterventions(sessionId), `Interventions of ${sessionId}`),
      listDecisions(client, sessionId, options.signal),
    ]);
    const after = await read(client.getAgentSession(sessionId), `Agent session ${sessionId}`);
    consistent = after.state_version === session.state_version;
    session = after;
  }
  const candidates = new Map<string, AgentCandidateResponse[] | { error: string }>();
  if (options.withCandidates) {
    await Promise.all(
      candidateActionIds(actions).map(async (actionId) => {
        try {
          candidates.set(
            actionId,
            await read(client.listAgentActionCandidates(sessionId, actionId), `Candidates of ${actionId}`),
          );
        } catch (error) {
          if (options.signal?.aborted) throw error;
          candidates.set(actionId, { error: errorText(error) });
        }
      }),
    );
  }
  const decisions = listed.items;
  return {
    context: buildAgentLoopContext({
      session,
      actions,
      interventions,
      candidates,
      snapshotConsistent: consistent,
      decisions,
    }),
    actions,
    decisions,
    decisionsUnavailable: listed.items === null ? listed.unavailable : null,
  };
}

/** Why the session's decisions could not be listed: an older release (404/405) or a failed read. */
type DecisionsUnavailable = { unsupported: boolean; reason: string };
type DecisionList =
  | { items: AgentDecisionResponse[]; unavailable?: undefined }
  | { items: null; unavailable: DecisionsUnavailable };

/** The session's decisions, or why QDash did not list them. */
export async function listDecisions(
  client: QDashConnection,
  sessionId: string,
  signal: AbortSignal | undefined,
): Promise<DecisionList> {
  try {
    return { items: await withAbort(client.listAgentDecisions(sessionId), signal, `Decisions of ${sessionId}`) };
  } catch (error) {
    if (signal?.aborted) throw error;
    const status = sdkStatusCode(error);
    return { items: null, unavailable: { unsupported: status === 404 || status === 405, reason: errorText(error) } };
  }
}

type DecisionFields = {
  assessment?: AgentDecisionAssessment;
  interpretation: string;
  nextAction: AgentDecisionNextAction;
  nextDetail?: string;
  evidenceActionIds?: string[];
  evaluationIds?: string[];
  nextActionId?: string;
  interventionId?: string;
  /** The host's model (`hostModelIdentity`), never a tool argument. */
  model?: AgentModelIdentity;
};

/**
 * What became of the decision a tool call records:
 *
 * - `recorded`: QDash stored it, now or in an earlier run of the call.
 * - `unsupported`: this QDash records no decisions (404/405).
 * - `refused`: QDash answered with another 4xx and stored nothing; `quotaFull` when the
 *   session's audit holds every decision it may.
 * - `uncertain`: no answer, or a 5xx; QDash may or may not have stored it. A retry with
 *   the same idempotency key records it at most once.
 */
export type DecisionOutcome =
  | { kind: "recorded"; line: string; decision: AgentDecisionResponse }
  | { kind: "unsupported" | "refused" | "uncertain"; line: string; reason: string; quotaFull?: boolean };

/** Matches QDash's refusal of a decision when the session's audit is full. */
export const QUOTA_FULL = /audit is full|already holds \d+ decisions/i;

/**
 * Record one decision with the idempotency key of the tool call, unless a run of
 * the same call already recorded it, or (`linkedActionId`) an earlier call
 * already recorded the decision of the step that action carries out. Never
 * throws for a failed write, so the caller decides what may still run.
 */
export async function recordCallDecision(
  client: QDashConnection,
  sessionId: string,
  key: string,
  fields: DecisionFields,
  known: readonly AgentDecisionResponse[] | null,
  signal: AbortSignal | undefined,
  what = "decision",
): Promise<DecisionOutcome> {
  const existing =
    known?.find((item) => item.idempotency_key === key) ??
    (fields.nextActionId ? known?.find((item) => item.next_action_id === fields.nextActionId) : undefined);
  if (existing)
    return {
      kind: "recorded",
      line: `Audit: ${what} ${existing.decision_id} was already recorded for this step.`,
      decision: existing,
    };
  try {
    const decision = await withAbort(
      client.recordAgentDecision(sessionId, {
        idempotencyKey: key,
        ...fields,
        interpretation: fields.interpretation.slice(0, 2000),
        nextDetail: fields.nextDetail?.slice(0, 500),
        evidenceActionIds: fields.evidenceActionIds?.slice(0, 20),
        evaluationIds: fields.evaluationIds?.slice(0, 20),
      }),
      signal,
      "Recording the decision",
    );
    const cited = decision.evidence_action_ids.length ? ` on ${decision.evidence_action_ids.join(", ")}` : "";
    return {
      kind: "recorded",
      line: `Audit: recorded ${what} ${decision.decision_id}${cited} (next ${decision.next_action}).`,
      decision,
    };
  } catch (error) {
    if (signal?.aborted) throw error;
    const status = sdkStatusCode(error);
    const reason = errorText(error);
    if (status === 404 || status === 405) {
      return {
        kind: "unsupported",
        line: `Audit: the ${what} was NOT recorded: this QDash does not record decisions.`,
        reason: "this QDash does not record decisions",
      };
    }
    if (status !== undefined && status >= 400 && status < 500) {
      const quotaFull = status === 409 && QUOTA_FULL.test(reason);
      return {
        kind: "refused",
        line: `Audit: the ${what} was NOT recorded: QDash refused it (${reason}).`,
        reason,
        quotaFull,
      };
    }
    return {
      kind: "uncertain",
      line: `Audit: QDash did not confirm the ${what} record (${reason}); it may not be stored, so it is not counted as recorded.`,
      reason,
    };
  }
}

/** Why a step whose decision was not recorded was not dispatched, and how to continue. */
export function undispatchedText(
  outcome: Exclude<DecisionOutcome, { kind: "recorded" }>,
  action: AgentActionResponse,
): string {
  const kept = `Action ${action.action_id} is authorized but was not dispatched; nothing ran.`;
  const again = `Call qdash_run_agent_session_step again with the same task, qubit, and overrides: it reuses action ${action.action_id} without using more of the action budget, and dispatches only once the decision is recorded.`;
  if (outcome.kind === "uncertain") {
    return `Not dispatched: QDash did not confirm the audit decision this step follows (${outcome.reason}); it may or may not be stored. ${kept} ${again} A decision QDash did store for this action is found and not recorded twice.`;
  }
  if (outcome.quotaFull) {
    return `Not dispatched: the session's audit is full (${outcome.reason}), so the decision this step follows cannot be recorded. ${kept} No further autonomous step can run in this session: report the results to the user, or ask for a person with qdash_request_agent_human.`;
  }
  if (outcome.kind === "unsupported") {
    return `Not dispatched: this QDash does not record audit decisions, and a step that follows a result needs its decision recorded first. ${kept} Use the reviewed tools (qdash_submit_agent_action, qdash_execute_agent_action) with per-call approval, or a QDash release that records decisions.`;
  }
  return `Not dispatched: QDash refused the audit decision this step follows (${outcome.reason}). ${kept} Correct what QDash named (evidenceActionIds, evaluationIds, assessment, interpretation); then ${again.charAt(0).toLowerCase()}${again.slice(1)}`;
}

/** The user QDash authenticated this client as, or undefined when QDash cannot say. */
export async function signedInUser(
  client: QDashConnection,
  signal: AbortSignal | undefined,
): Promise<string | undefined> {
  try {
    const user = await withAbort(client.getCurrentUser(), signal, "Signed-in user");
    return typeof user?.username === "string" && user.username ? user.username : undefined;
  } catch (error) {
    if (signal?.aborted) throw error;
    return undefined;
  }
}

/**
 * The context of a session for a session-granted write, or why the write must
 * not run for the signed-in user (see `sessionOwnerRefusal`).
 */
export async function ownedSessionContext(
  client: QDashConnection,
  sessionId: string,
  signal: AbortSignal | undefined,
): Promise<{
  context: AgentLoopContext;
  actions: AgentActionResponse[];
  decisions: AgentDecisionResponse[] | null;
  decisionsUnavailable: DecisionsUnavailable | null;
  refusal: string | null;
}> {
  const [loaded, username] = await Promise.all([
    loadAgentLoopContext(client, sessionId, { signal }),
    signedInUser(client, signal),
  ]);
  return { ...loaded, refusal: sessionOwnerRefusal(loaded.context.session, username) };
}

/** QDash's refusal of an autonomous write (403 or 409), as text; other errors propagate. */
export function refusedByQDash(error: unknown): string | undefined {
  const status = sdkStatusCode(error);
  return status === 403 || status === 409 ? errorText(error) : undefined;
}

export const UNVERIFIED_SERVER =
  "This QDash server did not confirm that it checks autonomous steps (the action has no `autonomous` field), so nothing was dispatched. Session-granted steps need a QDash release that checks the session creator, running measurements, rounds, and repeats itself; until then use the reviewed tools with per-call approval.";

export function contextLinks(client: QDashConnection, context: AgentLoopContext) {
  return {
    sessionUrl: qdashWebUrl(client, `/agent-sessions/${encodeURIComponent(context.session.session_id)}`),
    interventionUrl: context.intervention ? qdashWebUrl(client, context.intervention.page_path) : undefined,
  };
}

export function actionSummary(action: AgentActionResponse): Record<string, unknown> {
  return {
    action_id: action.action_id,
    task_name: action.task_name,
    qids: action.qids,
    parameter_overrides: action.parameter_overrides,
    decision: action.decision,
    reason: action.reason,
    execution_status: action.execution_status,
    operation_id: action.operation_id ?? null,
    execution_id: action.execution_id ?? null,
    state_version_after: action.state_version_after,
  };
}
