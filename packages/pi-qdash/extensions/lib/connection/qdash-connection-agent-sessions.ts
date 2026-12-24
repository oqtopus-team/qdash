/** The agent-session operations of `QDashConnection`: sessions, actions, interventions, decisions, and candidates. */
import { QDashResultUnknownError } from "@oqtopus-team/qdash-sdk";

import { defined, isRecord, pollUntil } from "./qdash-connection-checks.js";
import { QDashConnectionCore } from "./qdash-connection-core.js";
import type {
  AgentActionResponse,
  AgentCandidateCommitResponse,
  AgentCandidateReference,
  AgentCandidateResponse,
  AgentCandidateSetCommitResponse,
  AgentDecisionResponse,
  AgentInterventionResponse,
  AgentSessionAuditPageOptions,
  AgentSessionAuditResponse,
  AgentSessionResponse,
  CreateAgentInterventionOptions,
  CreateAgentSessionOptions,
  ListAgentSessionsOptions,
  PollOptions,
  RecordAgentDecisionOptions,
  StopAgentSessionOptions,
  StopAgentSessionResponse,
  SubmitAgentActionOptions,
} from "./qdash-connection-options.js";

/** `QDashConnectionCore` with the agent-session routes; `QDashConnection` builds on it. */
export class QDashAgentSessionConnection extends QDashConnectionCore {
  /**
   * Create an agent session. With `calibrationSessionId`, the calibration session is first
   * checked to be the user's on the chip (`QDashPreflightError`, nothing created otherwise), and
   * an answer that does not show the session admitted into it throws
   * `QDashResultUnknownError`: a session may exist without its admission, so reconcile it
   * instead of creating another.
   */
  async createAgentSession(options: CreateAgentSessionOptions): Promise<AgentSessionResponse> {
    const calibrationSessionId = options.calibrationSessionId;
    if (calibrationSessionId !== undefined) {
      await this.qdash.preflightCalibrationSession(calibrationSessionId, options.chipId);
    }
    const result = await this.send((o) =>
      this.api.agentSession.createAgentSession(
        {
          chip_id: options.chipId,
          policy: options.policy,
          expires_in_seconds: options.expiresInSeconds ?? 21_600,
          skill_name: options.skillName ?? "",
          skill_version: options.skillVersion ?? "",
          skill_hash: options.skillHash ?? "",
          ...(options.model ? { model: options.model } : {}),
          ...(calibrationSessionId !== undefined ? { calibration_session_id: calibrationSessionId } : {}),
        },
        o,
      ),
    );
    if (
      calibrationSessionId !== undefined &&
      (!isRecord(result) ||
        result.calibration_session_id !== calibrationSessionId ||
        result.calibration_admission !== "admitted")
    ) {
      throw new QDashResultUnknownError(
        "Agent session creation result unknown: a session may exist without its requested admission. Do not retry automatically or run actions; reconcile the session first.",
        { body: result },
      );
    }
    return result;
  }

  /** The project's agent sessions, newest first, with expiry applied before filtering. */
  async listAgentSessions(options: ListAgentSessionsOptions = {}): Promise<AgentSessionResponse[]> {
    const payload = await this.read((o) =>
      this.api.agentSession.listAgentSessions(
        defined({ chip_id: options.chipId, status: options.statuses, mine: options.mine, limit: options.limit }),
        o,
      ),
    );
    return payload.items;
  }

  getAgentSession(sessionId: string, signal?: AbortSignal): Promise<AgentSessionResponse> {
    return this.read((o) => this.api.agentSession.getAgentSession({ session_id: sessionId }, o), signal);
  }

  /** End an active or paused session's authority on a person's request; QDash cancels nothing running. */
  stopAgentSession(sessionId: string, options: StopAgentSessionOptions): Promise<StopAgentSessionResponse> {
    return this.send((o) =>
      this.api.agentSession.stopAgentSession(
        { session_id: sessionId, idempotency_key: options.idempotencyKey, reason: options.reason },
        o,
      ),
    );
  }

  submitAgentAction(sessionId: string, options: SubmitAgentActionOptions): Promise<AgentActionResponse> {
    return this.send((o) =>
      this.api.agentSession.submitAgentAction(
        {
          session_id: sessionId,
          idempotency_key: options.idempotencyKey,
          expected_state_version: options.expectedStateVersion,
          action_type: options.actionType,
          task_name: options.taskName ?? null,
          qids: options.qids ?? [],
          parameter_overrides: options.parameterOverrides ?? {},
          diagnosis: options.diagnosis ?? "",
          ...(options.autonomous ? { autonomous: true } : {}),
          ...(options.repeatOfActionId ? { repeat_of_action_id: options.repeatOfActionId } : {}),
          ...(options.model ? { model: options.model } : {}),
        },
        o,
      ),
    );
  }

  /** Dispatch one authorized agent action; `sourceExecutionId` only records what it was decided from. */
  executeAgentAction(
    sessionId: string,
    actionId: string,
    options: { sourceExecutionId?: string; updateParams?: boolean; reconfigure?: boolean; autonomous?: boolean } = {},
  ): Promise<AgentActionResponse> {
    return this.send((o) =>
      this.api.agentSession.executeAgentAction(
        {
          session_id: sessionId,
          action_id: actionId,
          ...(options.sourceExecutionId ? { source_execution_id: options.sourceExecutionId } : {}),
          update_params: options.updateParams ?? false,
          reconfigure: options.reconfigure ?? false,
          ...(options.autonomous ? { autonomous: true } : {}),
        },
        o,
      ),
    );
  }

  getAgentAction(sessionId: string, actionId: string, signal?: AbortSignal): Promise<AgentActionResponse> {
    return this.read(
      (o) => this.api.agentSession.getAgentAction({ session_id: sessionId, action_id: actionId }, o),
      signal,
    );
  }

  /** A session's interventions, newest first. */
  async listAgentInterventions(sessionId: string, signal?: AbortSignal): Promise<AgentInterventionResponse[]> {
    const payload = await this.read(
      (o) => this.api.agentSession.listAgentInterventions({ session_id: sessionId }, o),
      signal,
    );
    return payload.items;
  }

  /** Record that the agent stopped and needs a person; a repeated key returns the same record. */
  createAgentIntervention(
    sessionId: string,
    options: CreateAgentInterventionOptions,
  ): Promise<AgentInterventionResponse> {
    return this.send((o) =>
      this.api.agentSession.createAgentIntervention(
        {
          session_id: sessionId,
          idempotency_key: options.idempotencyKey,
          reason: options.reason,
          summary: options.summary,
          question: options.question,
          ...(options.taskName ? { task_name: options.taskName } : {}),
          qids: options.qids ?? [],
          attempts: options.attempts ?? [],
          ...(options.previousInterventionId ? { previous_intervention_id: options.previousInterventionId } : {}),
          ...(options.autonomous ? { autonomous: true } : {}),
          ...(options.model ? { model: options.model } : {}),
        },
        o,
      ),
    );
  }

  getAgentIntervention(
    sessionId: string,
    interventionId: string,
    signal?: AbortSignal,
  ): Promise<AgentInterventionResponse> {
    return this.read(
      (o) => this.api.agentSession.getAgentIntervention({ session_id: sessionId, intervention_id: interventionId }, o),
      signal,
    );
  }

  /** Append the agent's reading of a result and its next step to the session's audit. */
  recordAgentDecision(sessionId: string, options: RecordAgentDecisionOptions): Promise<AgentDecisionResponse> {
    return this.send((o) =>
      this.api.agentSession.recordAgentDecision(
        {
          session_id: sessionId,
          idempotency_key: options.idempotencyKey,
          ...(options.assessment ? { assessment: options.assessment } : {}),
          interpretation: options.interpretation,
          next_action: options.nextAction,
          next_detail: options.nextDetail ?? "",
          evidence_action_ids: options.evidenceActionIds ?? [],
          evaluation_ids: options.evaluationIds ?? [],
          ...(options.nextActionId ? { next_action_id: options.nextActionId } : {}),
          ...(options.interventionId ? { intervention_id: options.interventionId } : {}),
          ...(options.supersedesDecisionId ? { supersedes_decision_id: options.supersedesDecisionId } : {}),
          ...(options.model ? { model: options.model } : {}),
        },
        o,
      ),
    );
  }

  /** A session's recorded decisions, oldest first. */
  async listAgentDecisions(sessionId: string, signal?: AbortSignal): Promise<AgentDecisionResponse[]> {
    const payload = await this.read(
      (o) => this.api.agentSession.listAgentDecisions({ session_id: sessionId }, o),
      signal,
    );
    return payload.items;
  }

  /** One page of a session's chronological audit; follow `next_cursor` until `complete`. */
  getAgentSessionAudit(
    sessionId: string,
    options: AgentSessionAuditPageOptions = {},
  ): Promise<AgentSessionAuditResponse> {
    return this.read((o) =>
      this.api.agentSession.getAgentSessionAudit(
        defined({ session_id: sessionId, cursor: options.cursor, limit: options.limit }),
        o,
      ),
    );
  }

  async listAgentActions(sessionId: string, signal?: AbortSignal): Promise<AgentActionResponse[]> {
    const payload = await this.read(
      (o) => this.api.agentSession.listAgentActions({ session_id: sessionId }, o),
      signal,
    );
    return payload.items;
  }

  /** Poll an action until it has an operation ID or failed (default 120 s). */
  waitForAgentAction(sessionId: string, actionId: string, options: PollOptions = {}): Promise<AgentActionResponse> {
    return this.pollAgentAction(sessionId, actionId, "operation_id", {
      ...options,
      timeoutSeconds: options.timeoutSeconds ?? 120,
    });
  }

  /** Poll an action until it has an execution ID or failed (default 600 s). */
  waitForAgentActionExecution(
    sessionId: string,
    actionId: string,
    options: PollOptions = {},
  ): Promise<AgentActionResponse> {
    return this.pollAgentAction(sessionId, actionId, "execution_id", {
      ...options,
      timeoutSeconds: options.timeoutSeconds ?? 600,
    });
  }

  async listAgentActionCandidates(sessionId: string, actionId: string): Promise<AgentCandidateResponse[]> {
    const payload = await this.read((o) =>
      this.api.agentSession.listAgentActionCandidates({ session_id: sessionId, action_id: actionId }, o),
    );
    return payload.items;
  }

  commitAgentActionCandidate(
    sessionId: string,
    actionId: string,
    parameterName: string,
    options: {
      idempotencyKey: string;
      expectedStateVersion: number;
      taskId: string;
      autonomous?: boolean;
      decisionId?: string;
    },
  ): Promise<AgentCandidateCommitResponse> {
    return this.send((o) =>
      this.api.agentSession.commitAgentActionCandidate(
        {
          session_id: sessionId,
          action_id: actionId,
          parameter_name: parameterName,
          idempotency_key: options.idempotencyKey,
          expected_state_version: options.expectedStateVersion,
          task_id: options.taskId,
          // Sent only when set, so a reviewed request keeps its earlier shape.
          ...(options.autonomous ? { autonomous: true, decision_id: options.decisionId ?? null } : {}),
        },
        o,
      ),
    );
  }

  commitAgentCandidateSet(
    sessionId: string,
    candidates: AgentCandidateReference[],
    options: { idempotencyKey: string; expectedStateVersion: number },
  ): Promise<AgentCandidateSetCommitResponse> {
    return this.send((o) =>
      this.api.agentSession.commitAgentCandidateSet(
        {
          session_id: sessionId,
          idempotency_key: options.idempotencyKey,
          expected_state_version: options.expectedStateVersion,
          candidates,
        },
        o,
      ),
    );
  }

  getAgentCandidateCommit(sessionId: string, commitId: string): Promise<AgentCandidateCommitResponse> {
    return this.read((o) =>
      this.api.agentSession.getAgentCandidateCommit({ session_id: sessionId, commit_id: commitId }, o),
    );
  }

  applyAgentCandidateCommit(
    sessionId: string,
    commitId: string,
    options: { idempotencyKey: string; expectedStateVersion: number; pushToGithub?: boolean; autonomous?: boolean },
  ): Promise<AgentCandidateCommitResponse> {
    return this.send((o) =>
      this.api.agentSession.applyAgentCandidateCommit(
        {
          session_id: sessionId,
          commit_id: commitId,
          idempotency_key: options.idempotencyKey,
          expected_state_version: options.expectedStateVersion,
          push_to_github: options.pushToGithub ?? false,
          ...(options.autonomous ? { autonomous: true } : {}),
        },
        o,
      ),
    );
  }

  /** Poll a candidate commit until its backend apply is `applied` or `failed` (default 300 s). */
  waitForAgentCandidateApply(
    sessionId: string,
    commitId: string,
    options: PollOptions = {},
  ): Promise<AgentCandidateCommitResponse> {
    return pollUntil(
      options,
      300,
      () => this.getAgentCandidateCommit(sessionId, commitId),
      (commit) => commit.backend_status === "applied" || commit.backend_status === "failed",
      (timeoutSeconds) =>
        new Error(`Agent candidate commit '${commitId}' was not applied within ${timeoutSeconds} seconds`),
    );
  }

  private async pollAgentAction(
    sessionId: string,
    actionId: string,
    field: "operation_id" | "execution_id",
    options: PollOptions,
  ): Promise<AgentActionResponse> {
    return pollUntil(
      options,
      120,
      () => this.getAgentAction(sessionId, actionId, options.signal),
      (action) => action.execution_status === "failed" || action[field] != null,
      (timeoutSeconds) =>
        new Error(`Agent action '${actionId}' did not produce ${field} within ${timeoutSeconds} seconds`),
    );
  }
}
