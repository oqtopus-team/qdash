/** The option and response types of `QDashConnection`, shared by its operation modules. */
import type { QDashApi } from "@oqtopus-team/qdash-sdk";

export type JsonObject = Record<string, unknown>;

export type AgentActionResponse = QDashApi.AgentActionResponse;
export type AgentActionType = QDashApi.AgentActionType;
export type AgentCandidateCommitResponse = QDashApi.AgentCandidateCommitResponse;
export type AgentCandidateReference = QDashApi.AgentCandidateReference;
export type AgentCandidateResponse = QDashApi.AgentCandidateResponse;
export type AgentCandidateSetCommitResponse = QDashApi.AgentCandidateSetCommitResponse;
export type AgentDecisionAssessment = QDashApi.AgentDecisionAssessment;
export type AgentDecisionNextAction = QDashApi.AgentDecisionNextAction;
export type AgentDecisionResponse = QDashApi.AgentDecisionResponse;
export type AgentInterventionAttempt = QDashApi.AgentInterventionAttempt;
export type AgentInterventionReason = QDashApi.AgentInterventionReason;
export type AgentInterventionResponse = QDashApi.AgentInterventionResponse;
export type AgentModelIdentity = QDashApi.AgentModelIdentity;
export type AgentSessionAuditResponse = QDashApi.AgentSessionAuditResponse;
export type AgentSessionPolicy = QDashApi.AgentSessionPolicy;
export type AgentSessionResponse = QDashApi.AgentSessionResponse;
export type AgentSessionStatus = QDashApi.AgentSessionStatus;
export type ChipResponse = QDashApi.ChipResponse;
export type CooldownResponse = QDashApi.CooldownResponse;
export type ExecutionComparisonResponse = QDashApi.ExecutionComparisonResponse;
export type ExecutionResponseDetail = QDashApi.ExecutionResponseDetail;
export type ForumPostResponse = QDashApi.ForumPostResponse;
export type StopAgentSessionResponse = QDashApi.StopAgentSessionResponse;
export type TaskHistoryResponse = QDashApi.TaskHistoryResponse;
export type TaskResultListResponse = QDashApi.TaskResultListResponse;
export type TaskResultResponse = QDashApi.TaskResultResponse;

/** Most rows one `GET /task-results` request returns; the API rejects a larger `limit`. */
export const TASK_RESULTS_MAX_PAGE_SIZE = 100;
/** Most executions `GET /executions` returns per request. */
export const EXECUTIONS_MAX_PAGE_SIZE = 100;

export interface PaginationOptions {
  limit?: number;
  offset?: number;
}

export interface TaskResultsTimeseriesOptions {
  chipId: string;
  parameter: string;
  startAt: string;
  endAt: string;
  tag?: string;
  qid?: string;
}

export interface SearchSourceOptions {
  query: string;
  root?: string;
  pathPrefix?: string;
  mode?: "content" | "path";
  caseSensitive?: boolean;
  limit?: number;
}

export interface GetSourceFileOptions {
  path: string;
  root?: string;
  startLine?: number;
  endLine?: number;
}

/** Filters and one page of `GET /task-results`, newest first. */
export interface ListTaskResultsOptions {
  chipId?: string;
  taskName?: string;
  /** Exact qubit (`"6"`) or coupling (`"6-7"`) ID as QDash stores it; not normalized. */
  qid?: string;
  executionId?: string;
  username?: string;
  status?: string;
  startFrom?: string;
  startTo?: string;
  messageContains?: string;
  stepId?: string;
  callId?: string;
  /** Rows in this page: an integer from 1 to 100. The server default is 50. */
  limit?: number;
  /** Rows to skip before this page: an integer of 0 or more. */
  skip?: number;
  /** Cancels the request. */
  signal?: AbortSignal;
}

/** Options of `listExecutions`: one chip's executions by page and start day. */
export interface ListExecutionsOptions {
  chipId: string;
  skip?: number;
  limit?: number;
  /** Only executions started on this calendar day, YYYYMMDD. */
  date?: string;
  /** IANA time zone that defines the day for `date` (the API default is UTC). */
  timezone?: string;
}

export interface QubitTaskHistoryOptions {
  chipId: string;
  qid: string;
  task: string;
}

export interface CouplingTaskHistoryOptions {
  chipId: string;
  couplingId: string;
  task: string;
}

export interface CreateAgentSessionOptions {
  chipId: string;
  policy: AgentSessionPolicy;
  expiresInSeconds?: number;
  skillName?: string;
  skillVersion?: string;
  skillHash?: string;
  /** The provider and model the host ran the agent with, from the host's own runtime. */
  model?: AgentModelIdentity;
  /** Create the session in this calibration session (open, on the same chip, of the user). */
  calibrationSessionId?: string;
}

export interface SubmitAgentActionOptions {
  idempotencyKey: string;
  expectedStateVersion: number;
  actionType: AgentActionType;
  taskName?: string | null;
  qids?: string[];
  parameterOverrides?: Record<string, number>;
  diagnosis?: string;
  autonomous?: boolean;
  repeatOfActionId?: string;
  model?: AgentModelIdentity;
}

export interface ListAgentSessionsOptions {
  chipId?: string;
  statuses?: AgentSessionStatus[];
  mine?: boolean;
  limit?: number;
}

export interface CreateAgentInterventionOptions {
  idempotencyKey: string;
  reason: AgentInterventionReason;
  summary: string;
  question: string;
  taskName?: string;
  qids?: string[];
  attempts?: AgentInterventionAttempt[];
  previousInterventionId?: string;
  autonomous?: boolean;
  model?: AgentModelIdentity;
}

export interface StopAgentSessionOptions {
  idempotencyKey: string;
  reason: string;
}

export interface RecordAgentDecisionOptions {
  idempotencyKey: string;
  assessment?: AgentDecisionAssessment;
  interpretation: string;
  nextAction: AgentDecisionNextAction;
  nextDetail?: string;
  evidenceActionIds?: string[];
  evaluationIds?: string[];
  nextActionId?: string;
  interventionId?: string;
  supersedesDecisionId?: string;
  model?: AgentModelIdentity;
}

export interface AgentSessionAuditPageOptions {
  cursor?: string;
  limit?: number;
}

export interface PollOptions {
  timeoutSeconds?: number;
  pollIntervalSeconds?: number;
  /**
   * For an execution that is one step of a calibration run, wait for the whole run rather than
   * that step (default true).
   */
  wholeRun?: boolean;
  /** Poll again while the execution is not listed yet (404) instead of throwing (default false). */
  notFoundAsPending?: boolean;
  /** Stops the wait between polls and cancels a read in flight; rejects with the signal's reason. */
  signal?: AbortSignal;
}

export interface DownloadedFile {
  data: ArrayBuffer;
  mediaType: string;
  filename?: string;
}

export interface TaskResultFigureOptions {
  index?: number;
  preferJson?: boolean;
}

export interface RecentChangesOptions {
  parameterNames?: string[];
  withinHours?: number;
  limit?: number;
}

export interface DegradationTrendsOptions {
  minStreak?: number;
  limit?: number;
  parameterNames?: string[];
}

export interface RecalibrationRecommendationsOptions {
  maxDepth?: number;
}

export interface ForumPostListOptions {
  category?: string;
  /** A workflow status, or `all`; the API lists open threads by default. */
  status?: string;
  /** Only threads opened by this source: `agent_feedback` for agents' reports about QDash. */
  source?: "agent_feedback";
  label?: string;
  /** Text to search for in the title, content, number, target, assignee, or status. */
  q?: string;
  chipId?: string;
  targetType?: string;
  targetId?: string;
  skip?: number;
  limit?: number;
}

/** Window, filters, and ranking of `GET /mcp-usage/summary`. */
export interface McpUsageSummaryOptions {
  days?: number;
  source?: QDashApi.GetMcpUsageSummaryRequestSource;
  mcpVersion?: string;
  tool?: string;
  sortBy?: QDashApi.GetMcpUsageSummaryRequestSortBy;
  limit?: number;
}
