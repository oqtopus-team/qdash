/**
 * The QDash operations pi-qdash tools call, on one `@oqtopus-team/qdash-sdk` session.
 *
 * Every request goes through the session: its generated client (`qdash.api`) for the routes it
 * models, and `qdash.fetch` for downloads and arbitrary GETs. The session carries the auth,
 * the project (`X-Project-Id`), the Cloudflare Access headers, the timeout and the fetch, so
 * all tools of one call share one sign-in and one project. Reads go through `qdash.read`
 * (sent again after a transient failure, up to the config's `readAttempts`); writes through
 * `qdash.send` (sent once). Failures are the SDK's errors: `QDashNotFoundError` for 404,
 * `QDashAuthError` for 401 and 403, and so on, each with `statusCode` and `payload`.
 *
 * The methods keep the names, arguments, checks and results the tools relied on, including
 * the polling loops of the waiting tools and the guarded creation of an agent session in a
 * calibration session.
 */
import { QDashNotFoundError, QDashTimeoutError, QDashValidationError, type QDashApi } from "@oqtopus-team/qdash-sdk";

import { QDashAgentSessionConnection } from "./qdash-connection-agent-sessions.js";
import {
  defined,
  EXECUTION_TERMINAL,
  executionListProblems,
  filenameFromPath,
  mediaTypeForPath,
  pollUntil,
  requireText,
} from "./qdash-connection-checks.js";
import type {
  DegradationTrendsOptions,
  DownloadedFile,
  ExecutionResponseDetail,
  ForumPostListOptions,
  ListExecutionsOptions,
  McpUsageSummaryOptions,
  PollOptions,
  RecalibrationRecommendationsOptions,
  RecentChangesOptions,
  TaskResultFigureOptions,
} from "./qdash-connection-options.js";

export { executionListProblems, isVisionImageType, mediaTypeForPath } from "./qdash-connection-checks.js";
export * from "./qdash-connection-options.js";

/**
 * The QDash operations of pi-qdash on one SDK session. Creating it sends no request.
 *
 * The session plumbing and catalog reads live in `QDashConnectionCore`, the agent-session
 * routes in `QDashAgentSessionConnection`; this class adds executions, forum, MCP usage,
 * provenance, and calibration sessions.
 */
export class QDashConnection extends QDashAgentSessionConnection {
  /** A connection to `projectId` with this session's fetch and sign-in; this one is unchanged. */
  withProject(projectId: string): QDashConnection {
    return new QDashConnection(this.qdash.withProject(projectId), this.sessionSecrets);
  }

  /**
   * One page of a chip's executions, newest first. A missing `chipId`, or any problem
   * `executionListProblems` reports, throws `QDashValidationError` before any request.
   */
  listExecutions(options: ListExecutionsOptions): Promise<QDashApi.ListExecutionsResponse> {
    requireText("chipId", options?.chipId, "list executions");
    const { chipId: _chipId, ...rest } = options;
    const problems = executionListProblems(rest);
    if (problems.length > 0) throw new QDashValidationError(`${problems.join("; ")}.`, { body: { problems } });
    return this.read((o) =>
      this.api.execution.listExecutions(
        defined({
          chip_id: options.chipId,
          skip: options.skip,
          limit: options.limit,
          date: options.date,
          timezone: options.timezone,
        }),
        o,
      ),
    );
  }

  getExecution(executionId: string, signal?: AbortSignal): Promise<ExecutionResponseDetail> {
    return this.read((o) => this.api.execution.getExecution({ execution_id: executionId }, o), signal);
  }

  getExecutionLockStatus(): Promise<QDashApi.ExecutionLockStatusResponse> {
    return this.read((o) => this.api.execution.getExecutionLockStatus(o));
  }

  /** A stored figure or artifact, as bytes, by its path. */
  async getExecutionFigure(path: string): Promise<DownloadedFile> {
    const response = await this.fetch("/executions/figure", { query: { path }, headers: { Accept: "*/*" } });
    return { data: await response.arrayBuffer(), mediaType: mediaTypeForPath(path), filename: filenameFromPath(path) };
  }

  /** A figure of a task result: the PNG at `index` (default 0), or its JSON with `preferJson`. */
  async getTaskResultFigure(
    taskId: string,
    options: TaskResultFigureOptions = {},
  ): Promise<DownloadedFile & { path: string; figurePaths: string[]; jsonFigurePaths: string[] }> {
    const task = await this.getTaskResult(taskId);
    const figurePaths = task.figure_path ?? [];
    const jsonFigurePaths = task.json_figure_path ?? [];
    const paths = options.preferJson && jsonFigurePaths.length > 0 ? jsonFigurePaths : figurePaths;
    const index = options.index ?? 0;
    const path = paths[index];
    if (!path) throw new QDashNotFoundError(`No figure at index ${index} for task result '${taskId}'`);
    const file = await this.getExecutionFigure(path);
    return { ...file, path, figurePaths, jsonFigurePaths };
  }

  /**
   * Poll an execution until it, or with `wholeRun` (default true) its whole calibration run,
   * reaches a terminal status; the run is never cancelled. `QDashTimeoutError` after
   * `timeoutSeconds` (default 600), polling every `pollIntervalSeconds` (default 0.5).
   */
  waitForExecution(executionId: string, options: PollOptions = {}): Promise<ExecutionResponseDetail> {
    const wholeRun = options.wholeRun ?? true;
    return pollUntil(
      options,
      600,
      async () => {
        try {
          return await this.getExecution(executionId, options.signal);
        } catch (error) {
          if (options.notFoundAsPending && error instanceof QDashNotFoundError) return undefined;
          throw error;
        }
      },
      (execution) => {
        // A step's own execution completes long before the run does.
        const status = wholeRun && execution.run_progress ? execution.run_progress.status : execution.status;
        return EXECUTION_TERMINAL.has(String(status).toLowerCase());
      },
      (timeoutSeconds) =>
        new QDashTimeoutError(
          `Execution '${executionId}' did not reach a terminal state within ${timeoutSeconds} seconds`,
        ),
    );
  }
  async listForumCategories(): Promise<QDashApi.ForumCategoryResponse[]> {
    const { categories } = await this.read((o) => this.api.forum.listForumCategories({}, o));
    return categories.filter((category) => !category.is_archived);
  }

  async listForumLabels(): Promise<QDashApi.ForumLabelResponse[]> {
    const { labels } = await this.read((o) => this.api.forum.listForumLabels(o));
    return labels;
  }

  listForumPosts(options: ForumPostListOptions = {}): Promise<QDashApi.ListForumPostsResponse> {
    return this.read((o) =>
      this.api.forum.listForumPosts(
        defined({
          category: options.category,
          status: options.status,
          source: options.source,
          label: options.label,
          q: options.q,
          chip_id: options.chipId,
          target_type: options.targetType,
          target_id: options.targetId,
          skip: options.skip,
          limit: options.limit,
        }) as QDashApi.ListForumPostsRequest,
        o,
      ),
    );
  }

  createForumPost(request: QDashApi.ForumPostCreate): Promise<QDashApi.ForumPostResponse> {
    return this.send((o) => this.api.forum.createForumPost(request, o));
  }

  /**
   * Whether this user's agents may post feedback in the project. Asked once, within
   * `timeoutSeconds`: feedback never keeps an agent waiting for retries.
   */
  getAgentFeedbackPolicy(timeoutSeconds: number): Promise<QDashApi.AgentFeedbackPolicyResponse> {
    const timeoutInSeconds = Math.min(timeoutSeconds, this.config.timeoutSec);
    return this.send((o) => this.api.forum.getAgentFeedbackPolicy({ ...o, timeoutInSeconds }));
  }

  /** Record an agent's product feedback; `timeoutSeconds` shortens the session's own timeout. */
  createAgentFeedback(
    request: QDashApi.AgentFeedbackCreate,
    timeoutSeconds: number,
  ): Promise<QDashApi.AgentFeedbackResponse> {
    const timeoutInSeconds = Math.min(timeoutSeconds, this.config.timeoutSec);
    return this.send((o) => this.api.forum.createAgentFeedback(request, { ...o, timeoutInSeconds }));
  }

  getForumPost(postId: string): Promise<QDashApi.ForumPostResponse> {
    return this.read((o) => this.api.forum.getForumPost({ post_id: postId }, o));
  }

  updateForumPost(
    postId: string,
    request: Omit<QDashApi.ForumPostUpdate, "post_id">,
  ): Promise<QDashApi.ForumPostResponse> {
    return this.send((o) => this.api.forum.updateForumPost({ ...request, post_id: postId }, o));
  }

  getForumPostReplies(postId: string): Promise<QDashApi.ForumPostResponse[]> {
    return this.read((o) => this.api.forum.getForumPostReplies({ post_id: postId }, o));
  }

  /** The project's MCP tool calls by tool, source, and server version; its owners only (403). */
  getMcpUsageSummary(options: McpUsageSummaryOptions = {}): Promise<QDashApi.McpUsageSummaryResponse> {
    return this.read((o) =>
      this.api.mcpUsage.getMcpUsageSummary(
        defined({
          days: options.days,
          source: options.source,
          mcp_version: options.mcpVersion,
          tool: options.tool,
          sort_by: options.sortBy,
          limit: options.limit,
        }),
        o,
      ),
    );
  }

  /** Admin filters travel in the query. The SDK keeps the signed-in user's credentials and project header. */
  getAdminMcpUsageSummary(request: QDashApi.GetAdminMcpUsageSummaryRequest): Promise<QDashApi.McpUsageSummaryResponse> {
    return this.read((o) => this.api.admin.getAdminMcpUsageSummary(request, o));
  }

  getAdminMcpUsageTimeseries(
    request: QDashApi.GetAdminMcpUsageTimeseriesRequest,
  ): Promise<QDashApi.McpUsageTimeseriesResponse> {
    return this.read((o) => this.api.admin.getAdminMcpUsageTimeseries(request, o));
  }

  uploadForumImage(image: Blob, filename: string): Promise<QDashApi.ForumImageUploadResponse> {
    return this.send((o) =>
      this.api.forum.uploadForumImage(
        { file: { data: image, filename, ...(image.type ? { contentType: image.type } : {}) } },
        o,
      ),
    );
  }

  getProvenanceLineage(entityId: string): Promise<QDashApi.LineageResponse> {
    return this.read((o) => this.api.provenance.getProvenanceLineage({ entity_id: entityId }, o));
  }

  /** The lineage of one task run from its activity: the parameters it used and the tasks that produced them. */
  getProvenanceActivityLineage(options: {
    executionId: string;
    taskId: string;
    maxDepth?: number;
  }): Promise<QDashApi.LineageResponse> {
    return this.read((o) =>
      this.api.provenance.getProvenanceActivityLineage(
        defined({ execution_id: options.executionId, task_id: options.taskId, max_depth: options.maxDepth }),
        o,
      ),
    );
  }

  getProvenanceImpact(entityId: string): Promise<QDashApi.ImpactResponse> {
    return this.read((o) => this.api.provenance.getProvenanceImpact({ entity_id: entityId }, o));
  }

  getProvenanceStats(): Promise<QDashApi.ProvenanceStatsResponse> {
    return this.read((o) => this.api.provenance.getProvenanceStats(o));
  }

  /** Versions of one parameter on one target, newest first; `chipId` keeps only that chip's versions. */
  getParameterHistory(options: {
    parameterName: string;
    qid: string;
    chipId?: string;
    limit?: number;
  }): Promise<QDashApi.ParameterHistoryResponse> {
    return this.read((o) =>
      this.api.provenance.getParameterHistory(
        defined({
          parameter_name: options.parameterName,
          qid: options.qid,
          chip_id: options.chipId,
          limit: options.limit,
        }),
        o,
      ),
    );
  }

  compareExecutions(
    executionIdBefore: string,
    executionIdAfter: string,
  ): Promise<QDashApi.ExecutionComparisonResponse> {
    return this.read((o) =>
      this.api.provenance.compareExecutions(
        { execution_id_before: executionIdBefore, execution_id_after: executionIdAfter },
        o,
      ),
    );
  }

  getRecentChanges(options: RecentChangesOptions = {}): Promise<QDashApi.RecentChangesResponse> {
    return this.read((o) =>
      this.api.provenance.getRecentChanges(
        defined({ parameter_names: options.parameterNames, within_hours: options.withinHours, limit: options.limit }),
        o,
      ),
    );
  }

  getDegradationTrends(options: DegradationTrendsOptions = {}): Promise<QDashApi.DegradationTrendsResponse> {
    return this.read((o) =>
      this.api.provenance.getDegradationTrends(
        defined({ min_streak: options.minStreak, limit: options.limit, parameter_names: options.parameterNames }),
        o,
      ),
    );
  }

  getRecalibrationRecommendations(
    entityId: string,
    options: RecalibrationRecommendationsOptions = {},
  ): Promise<QDashApi.RecalibrationRecommendationResponse> {
    return this.read((o) =>
      this.api.provenance.getRecalibrationRecommendations(
        defined({ entity_id: entityId, max_depth: options.maxDepth }),
        o,
      ),
    );
  }

  listCalibrationSessions(
    request: QDashApi.ListCalibrationSessionsRequest = {},
  ): Promise<QDashApi.ListCalibrationSessionsResponse> {
    return this.read((o) =>
      this.api.calibrationSession.listCalibrationSessions(
        defined({
          chip_id: request.chip_id,
          status: request.status,
          origin: request.origin,
          mine: request.mine,
          limit: request.limit,
          skip: request.skip,
        }),
        o,
      ),
    );
  }

  createCalibrationSession(
    request: QDashApi.CreateCalibrationSessionRequest,
  ): Promise<QDashApi.CalibrationSessionResponse> {
    return this.send((o) => this.api.calibrationSession.createCalibrationSession(request, o));
  }

  /** A calibration session with its runs; reading an ended automatic session's detail closes it. */
  getCalibrationSession(calibrationSessionId: string): Promise<QDashApi.CalibrationSessionDetailResponse> {
    return this.read((o) =>
      this.api.calibrationSession.getCalibrationSession({ calibration_session_id: calibrationSessionId }, o),
    );
  }

  recordCalibrationDecision(
    calibrationSessionId: string,
    request: Omit<QDashApi.RecordCalibrationDecisionRequest, "calibration_session_id">,
  ): Promise<QDashApi.CalibrationDecisionResponse> {
    return this.send((o) =>
      this.api.calibrationSession.recordCalibrationDecision(
        { ...request, calibration_session_id: calibrationSessionId },
        o,
      ),
    );
  }

  getCalibrationSessionAudit(
    calibrationSessionId: string,
    options: { cursor?: string; limit?: number } = {},
  ): Promise<QDashApi.CalibrationSessionAuditResponse> {
    return this.read((o) =>
      this.api.calibrationSession.getCalibrationSessionAudit(
        defined({ calibration_session_id: calibrationSessionId, cursor: options.cursor, limit: options.limit }),
        o,
      ),
    );
  }
}
