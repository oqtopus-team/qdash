/**
 * The session plumbing of `QDashConnection` and its reads and writes of chips, task results,
 * source, projects, config files, flows, metric scripts, dashboards, and cryostats.
 */
import {
  QDashNotFoundError,
  type QDash,
  type QDashApi,
  type QDashCallOptions,
  type QDashConfig,
  type QDashFetchOptions,
  type QDashQueryValue,
} from "@oqtopus-team/qdash-sdk";

import { configSecrets } from "./connection-secrets.js";
import { qdashRequestSignal } from "./request-signal.js";
import {
  checkInteger,
  checkTaskHistory,
  checkTaskHistoryOptions,
  checkTaskResultPage,
  defined,
  isRecord,
  requireText,
  responseBody,
  TASK_RESULTS_PAGE_HINT,
} from "./qdash-connection-checks.js";
import {
  TASK_RESULTS_MAX_PAGE_SIZE,
  type ChipResponse,
  type CooldownResponse,
  type CouplingTaskHistoryOptions,
  type GetSourceFileOptions,
  type ListTaskResultsOptions,
  type PaginationOptions,
  type QubitTaskHistoryOptions,
  type SearchSourceOptions,
  type TaskHistoryResponse,
  type TaskResultListResponse,
  type TaskResultResponse,
  type TaskResultsTimeseriesOptions,
} from "./qdash-connection-options.js";

/** The base of `QDashConnection`: one SDK session and the catalog operations on it. */
export class QDashConnectionCore {
  /** The SDK session every request of this connection goes through. */
  readonly qdash: QDash;

  /** Credentials of the session beyond its config's: a password, and tokens a sign-in was issued. */
  protected readonly sessionSecrets: ReadonlySet<string>;

  constructor(qdash: QDash, sessionSecrets: ReadonlySet<string> = new Set()) {
    this.qdash = qdash;
    this.sessionSecrets = sessionSecrets;
  }

  /** The credentials this connection knows now, to keep out of text; read it at each use. */
  get secrets(): string[] {
    return [...configSecrets(this.config, {}), ...this.sessionSecrets];
  }

  /** The session's settings: base URL, project, timeout, read attempts; never sent anywhere else. */
  get config(): QDashConfig {
    return this.qdash.config;
  }

  /** The generated client of the whole API, with this connection's auth and project. */
  get api(): QDash["api"] {
    return this.qdash.api;
  }

  /**
   * A read through the session's read policy. `signal`, combined with the call's cancellation
   * (`runWithQDashAbortSignal`), aborts the request in flight and stops its retries.
   */
  protected read<T>(request: (options: QDashCallOptions) => Promise<T>, signal?: AbortSignal): Promise<T> {
    const effective = qdashRequestSignal(signal);
    return this.qdash.read(request, effective ? { signal: effective } : {});
  }

  /** A write, sent once; the call's cancellation aborts it while it is in flight. */
  protected send<T>(request: (options: QDashCallOptions) => Promise<T>): Promise<T> {
    const effective = qdashRequestSignal();
    return this.qdash.send(request, effective ? { signal: effective } : {});
  }

  /** `qdash.fetch` with the call's cancellation, combined with `options.signal` when given. */
  protected fetch(path: string, options: QDashFetchOptions = {}): Promise<Response> {
    const effective = qdashRequestSignal(options.signal);
    return this.qdash.fetch(path, { ...options, ...(effective ? { signal: effective } : {}) });
  }

  /**
   * A read-only GET of any API path, for routes the generated client does not model; the body
   * as JSON when it parses, else as text. Query values that are null or undefined are left out.
   */
  async rawGet<T = unknown>(path: string, query?: Readonly<Record<string, QDashQueryValue>>): Promise<T> {
    const response = await this.fetch(path, query ? { query } : {});
    return (await responseBody(response)) as T;
  }

  /** The agent tools the enabled QDash plugins contribute, with their input schemas. */
  listPluginAgentTools(): Promise<QDashApi.ListPluginAgentToolsResponse> {
    return this.read((o) => this.api.plugins.listPluginAgentTools(o));
  }

  /**
   * Run one plugin agent tool with `args`; QDash checks them against the tool's input schema.
   * With `requireReadOnly`, QDash refuses (409) to run an instance that changes state.
   */
  invokePluginAgentTool(
    pluginId: string,
    toolName: string,
    args: Record<string, unknown>,
    { requireReadOnly = false }: { requireReadOnly?: boolean } = {},
  ): Promise<QDashApi.InvokePluginAgentToolResponse> {
    return this.send((o) =>
      this.api.plugins.invokePluginAgentTool(
        { plugin_id: pluginId, tool_name: toolName, arguments: args, require_read_only: requireReadOnly },
        o,
      ),
    );
  }

  /** The user QDash authenticated for this connection's credentials. */
  getCurrentUser(): Promise<QDashApi.User> {
    return this.read((o) => this.api.auth.getCurrentUser(o));
  }

  listChips(): Promise<QDashApi.ListChipsResponse> {
    return this.read((o) => this.api.chip.listChips(o));
  }

  /** The newest installed active chip, else the newest chip; `QDashNotFoundError` without chips. */
  async getDefaultChip(): Promise<ChipResponse> {
    const { chips } = await this.listChips();
    if (!chips || chips.length === 0) throw new QDashNotFoundError("No chips are available");
    const active = chips.filter((chip) => chip.activity_status === "active");
    const candidates = active.length > 0 ? active : chips;
    return candidates.reduce((latest, chip) => {
      const latestTime = latest.installed_at ? Date.parse(latest.installed_at) : 0;
      const chipTime = chip.installed_at ? Date.parse(chip.installed_at) : 0;
      return chipTime > latestTime ? chip : latest;
    });
  }

  async getDefaultChipId(): Promise<string> {
    return (await this.getDefaultChip()).chip_id;
  }

  getChipMetrics(chipId: string): Promise<QDashApi.ChipMetricsResponse> {
    return this.read((o) => this.api.metrics.getChipMetrics({ chip_id: chipId }, o));
  }

  getMetricsConfig(): Promise<QDashApi.MetricsConfig> {
    return this.read((o) => this.api.metrics.getMetricsConfig(o));
  }

  listChipQubits(chipId: string, options: PaginationOptions = {}): Promise<QDashApi.ListQubitsResponse> {
    return this.read((o) =>
      this.api.chip.listChipQubits(defined({ chip_id: chipId, limit: options.limit, offset: options.offset }), o),
    );
  }

  getChipQubit(chipId: string, qid: string): Promise<QDashApi.QubitResponse> {
    return this.read((o) => this.api.chip.getChipQubit({ chip_id: chipId, qid }, o));
  }

  /**
   * Re-run CheckResonatorSpectroscopy's analysis on a stored result. QDash only previews it:
   * nothing is stored and no hardware is used, so it is sent as a read.
   */
  reanalyzeResonatorSpectroscopy(
    chipId: string,
    qid: string,
    body: Omit<QDashApi.ReanalyzeResonatorSpectroscopyRequest, "chip_id" | "qid">,
    signal?: AbortSignal,
  ): Promise<QDashApi.ReanalyzeResponse> {
    return this.read((o) => this.api.chip.reanalyzeResonatorSpectroscopy({ ...body, chip_id: chipId, qid }, o), signal);
  }

  /**
   * Re-run CheckQubitSpectroscopy's analysis on a stored result. QDash only previews it:
   * nothing is stored and no hardware is used, so it is sent as a read.
   */
  reanalyzeQubitSpectroscopy(
    chipId: string,
    qid: string,
    body: Omit<QDashApi.ReanalyzeQubitSpectroscopyRequest, "chip_id" | "qid">,
    signal?: AbortSignal,
  ): Promise<QDashApi.ReanalyzeResponse> {
    return this.read((o) => this.api.chip.reanalyzeQubitSpectroscopy({ ...body, chip_id: chipId, qid }, o), signal);
  }

  listChipCouplings(chipId: string, options: PaginationOptions = {}): Promise<QDashApi.ListCouplingsResponse> {
    return this.read((o) =>
      this.api.chip.listChipCouplings(defined({ chip_id: chipId, limit: options.limit, offset: options.offset }), o),
    );
  }

  getChipCoupling(chipId: string, couplingId: string): Promise<QDashApi.CouplingResponse> {
    return this.read((o) => this.api.chip.getChipCoupling({ chip_id: chipId, coupling_id: couplingId }, o));
  }

  getTaskResultsTimeseries(options: TaskResultsTimeseriesOptions): Promise<QDashApi.TimeSeriesData> {
    return this.read((o) =>
      this.api.taskResult.getTimeseriesTaskResults(
        defined({
          chip_id: options.chipId,
          parameter: options.parameter,
          start_at: options.startAt,
          end_at: options.endAt,
          tag: options.tag,
          qid: options.qid,
        }),
        o,
      ),
    );
  }

  /**
   * One page of task results. `limit` must be an integer from 1 to 100 and `skip` an integer
   * of 0 or more; other values throw `QDashValidationError` before any request. A body without
   * `items` and an integer `total` throws `QDashApiError`.
   */
  async listTaskResults(options: ListTaskResultsOptions = {}): Promise<TaskResultListResponse> {
    checkInteger("limit", options.limit, 1, TASK_RESULTS_MAX_PAGE_SIZE, TASK_RESULTS_PAGE_HINT);
    checkInteger("skip", options.skip, 0, undefined);
    const payload = await this.read(
      (o) =>
        this.api.taskResult.listTaskResults(
          defined({
            chip_id: options.chipId,
            task_name: options.taskName,
            qid: options.qid,
            execution_id: options.executionId,
            username: options.username,
            status: options.status,
            start_from: options.startFrom,
            start_to: options.startTo,
            message_contains: options.messageContains,
            step_id: options.stepId,
            call_id: options.callId,
            limit: options.limit,
            skip: options.skip,
          }),
          o,
        ),
      options.signal,
    );
    return checkTaskResultPage(payload);
  }

  /**
   * Every result of `task` for one qubit, newest first, keyed by task ID. A missing argument,
   * or a supplied `date` or other option, throws `QDashValidationError` before any request.
   */
  async getQubitTaskHistory(options: QubitTaskHistoryOptions): Promise<TaskHistoryResponse> {
    const chipId = requireText("chipId", options?.chipId, "read a task history");
    const qid = requireText("qid", options.qid, "read a qubit task history");
    const task = requireText("task", options.task, "read a task history");
    checkTaskHistoryOptions({ ...options }, "qid");
    const payload = await this.read((o) => this.api.taskResult.getQubitTaskHistory({ qid, chip_id: chipId, task }, o));
    return checkTaskHistory(payload, `/task-results/qubits/${encodeURIComponent(qid)}/history`);
  }

  /** Every result of `task` for one coupling, with the same checks as `getQubitTaskHistory`. */
  async getCouplingTaskHistory(options: CouplingTaskHistoryOptions): Promise<TaskHistoryResponse> {
    const chipId = requireText("chipId", options?.chipId, "read a task history");
    const couplingId = requireText("couplingId", options.couplingId, "read a coupling task history");
    const task = requireText("task", options.task, "read a task history");
    checkTaskHistoryOptions({ ...options }, "couplingId");
    const payload = await this.read((o) =>
      this.api.taskResult.getCouplingTaskHistory({ coupling_id: couplingId, chip_id: chipId, task }, o),
    );
    return checkTaskHistory(payload, `/task-results/couplings/${encodeURIComponent(couplingId)}/history`);
  }

  getLatestQubitTaskResults(chipId: string, task: string): Promise<QDashApi.LatestTaskResultResponse> {
    return this.read((o) => this.api.taskResult.getLatestQubitTaskResults({ chip_id: chipId, task }, o));
  }

  getLatestCouplingTaskResults(chipId: string, task: string): Promise<QDashApi.LatestTaskResultResponse> {
    return this.read((o) => this.api.taskResult.getLatestCouplingTaskResults({ chip_id: chipId, task }, o));
  }

  getTaskResult(taskId: string): Promise<TaskResultResponse> {
    return this.read((o) => this.api.task.getTaskResult({ task_id: taskId }, o));
  }

  getTaskNote(taskId: string): Promise<QDashApi.NoteModel> {
    return this.read((o) => this.api.note.getTaskNote({ task_id: taskId }, o));
  }

  listTasks(backend?: string): Promise<QDashApi.ListTaskResponse> {
    return this.read((o) => this.api.task.listTasks(defined({ backend }), o));
  }

  listTaskKnowledge(): Promise<QDashApi.ListTaskKnowledgeResponse> {
    return this.read((o) => this.api.task.listTaskKnowledge(o));
  }

  getTaskKnowledge(taskName: string): Promise<QDashApi.TaskKnowledgeResponse> {
    return this.read((o) => this.api.task.getTaskKnowledge({ task_name: taskName }, o));
  }

  /** The task's knowledge as Markdown text, exactly as QDash serves it. */
  getTaskKnowledgeMarkdown(taskName: string): Promise<string> {
    return this.read((o) => this.api.task.getTaskKnowledgeMarkdown({ task_name: taskName }, o));
  }

  /** Source trees the Agent may read, with the revision of each when it is known. */
  listSourceRoots(): Promise<QDashApi.ListSourceRootsResponse> {
    return this.read((o) => this.api.agent.listAgentSourceRoots(o));
  }

  /** Literal search in source contents (`content`) or file paths (`path`). */
  searchSource(options: SearchSourceOptions): Promise<QDashApi.SearchSourceResponse> {
    return this.read((o) =>
      this.api.agent.searchAgentSource(
        defined({
          query: options.query,
          root: options.root,
          path_prefix: options.pathPrefix,
          mode: options.mode,
          case_sensitive: options.caseSensitive,
          limit: options.limit,
        }),
        o,
      ),
    );
  }

  /** A numbered line range of one source file; without `root`, a traceback path is mapped. */
  getSourceFile(options: GetSourceFileOptions): Promise<QDashApi.SourceFileResponse> {
    return this.read((o) =>
      this.api.agent.getAgentSourceFile(
        defined({ path: options.path, root: options.root, start_line: options.startLine, end_line: options.endLine }),
        o,
      ),
    );
  }

  listProjects(): Promise<QDashApi.QdashApiSchemasProjectProjectListResponse> {
    return this.read((o) => this.api.projects.listProjects(o));
  }

  getProject(projectId: string): Promise<QDashApi.ProjectResponse> {
    return this.read((o) => this.api.projects.getProject({ project_id: projectId }, o));
  }

  /** The config file tree (`GET /config/files/tree`). */
  async getFilesTree(): Promise<QDashApi.FileTreeNode[]> {
    const payload: unknown = await this.read((o) => this.api.file.getFileTree(undefined, o));
    if (Array.isArray(payload)) return payload as QDashApi.FileTreeNode[];
    const tree = isRecord(payload) ? payload.tree : undefined;
    return Array.isArray(tree) ? (tree as QDashApi.FileTreeNode[]) : [];
  }

  /** One config file (`GET /config/files/content`). */
  getFileContent(path: string): Promise<QDashApi.FileContentResponse> {
    return this.read((o) => this.api.file.getFileContent({ path }, o));
  }

  /** The config repository's git status (`GET /config/files/git/status`). */
  getGitStatus(): Promise<QDashApi.GitStatusResponse> {
    return this.read((o) => this.api.file.getGitStatus(undefined, o));
  }

  listFlows(): Promise<QDashApi.ListFlowsResponse> {
    return this.read((o) => this.api.flow.listFlows({}, o));
  }

  getFlow(name: string): Promise<QDashApi.GetFlowResponse> {
    return this.read((o) => this.api.flow.getFlow({ name }, o));
  }

  listFlowTemplates(backend?: string): Promise<QDashApi.FlowTemplate[]> {
    return this.read((o) => this.api.flow.listFlowTemplates(defined({ backend }), o));
  }

  getFlowTemplate(templateId: string): Promise<QDashApi.FlowTemplateWithCode> {
    return this.read((o) => this.api.flow.getFlowTemplate({ template_id: templateId }, o));
  }

  listFlowHelperFiles(): Promise<string[]> {
    return this.read((o) => this.api.flow.listFlowHelperFiles(o));
  }

  getFlowHelperFile(filename: string): Promise<string> {
    return this.read((o) => this.api.flow.getFlowHelperFile({ filename }, o));
  }

  saveFlow(request: QDashApi.SaveFlowRequest): Promise<QDashApi.SaveFlowResponse> {
    return this.send((o) => this.api.flow.saveFlow(request, o));
  }

  listMetricScripts(): Promise<QDashApi.ListMetricScriptsResponse> {
    return this.read((o) => this.api.metricScript.listMetricScripts(o));
  }

  getMetricScript(scriptId: string): Promise<QDashApi.MetricScriptResponse> {
    return this.read((o) => this.api.metricScript.getMetricScript({ script_id: scriptId }, o));
  }

  listMetricScriptTemplates(): Promise<QDashApi.ListMetricScriptTemplatesResponse> {
    return this.read((o) => this.api.metricScript.listMetricScriptTemplates(o));
  }

  getMetricScriptCatalog(): Promise<QDashApi.MetricScriptCatalogResponse> {
    return this.read((o) => this.api.metricScript.getMetricScriptCatalog(o));
  }

  /** Compile metric script source in a worker; nothing is saved. */
  validateMetricScript(source: string): Promise<QDashApi.MetricScriptValidateResponse> {
    return this.send((o) => this.api.metricScript.validateMetricScript({ source }, o));
  }

  /** Evaluate one metric of unsaved source on a chip; nothing is saved. */
  evaluateMetricScriptDraft(
    request: QDashApi.MetricScriptDraftEvaluateRequest,
  ): Promise<QDashApi.MetricScriptEvaluateResponse> {
    return this.send((o) => this.api.metricScript.evaluateMetricScriptDraft(request, o));
  }

  /** Evaluate one metric of a saved script's validated revision (the active one by default). */
  evaluateMetricScript(
    scriptId: string,
    request: Omit<QDashApi.MetricScriptEvaluateRequest, "script_id">,
  ): Promise<QDashApi.MetricScriptEvaluateResponse> {
    return this.send((o) => this.api.metricScript.evaluateMetricScript({ ...request, script_id: scriptId }, o));
  }

  listDashboards(): Promise<QDashApi.ListDashboardsResponse> {
    return this.read((o) => this.api.dashboard.listDashboards(o));
  }

  getDashboard(dashboardId: string): Promise<QDashApi.DashboardResponse> {
    return this.read((o) => this.api.dashboard.getDashboard({ dashboard_id: dashboardId }, o));
  }

  listDashboardTemplates(): Promise<QDashApi.ListDashboardTemplatesResponse> {
    return this.read((o) => this.api.dashboard.listDashboardTemplates(o));
  }

  /** What a dashboard created from a template now would hold. Writes nothing. */
  previewDashboardTemplate(templateId: string): Promise<QDashApi.DashboardTemplatePreviewResponse> {
    return this.read((o) => this.api.dashboard.previewDashboardTemplate({ template_id: templateId }, o));
  }

  createDashboard(request: QDashApi.DashboardCreateRequest): Promise<QDashApi.DashboardResponse> {
    return this.send((o) => this.api.dashboard.createDashboard(request, o));
  }

  /** Update a dashboard; a provided `panels` list replaces the previous one. */
  updateDashboard(
    dashboardId: string,
    request: Omit<QDashApi.DashboardUpdateRequest, "dashboard_id">,
  ): Promise<QDashApi.DashboardResponse> {
    return this.send((o) => this.api.dashboard.updateDashboard({ ...request, dashboard_id: dashboardId }, o));
  }

  listCryostats(): Promise<QDashApi.ListCryostatsResponse> {
    return this.read((o) => this.api.cryostat.listCryostats(o));
  }

  getCryostat(cryoId: string): Promise<QDashApi.CryostatResponse> {
    return this.read((o) => this.api.cryostat.getCryostat({ cryo_id: cryoId }, o));
  }

  listCooldowns(options: { cryoId?: string; chipId?: string } = {}): Promise<QDashApi.ListCooldownsResponse> {
    return this.read((o) =>
      this.api.cooldown.listCooldowns(defined({ cryo_id: options.cryoId, chip_id: options.chipId }), o),
    );
  }

  getCooldown(cooldownId: string): Promise<CooldownResponse> {
    return this.read((o) => this.api.cooldown.getCooldown({ cooldown_id: cooldownId }, o));
  }

  listCooldownWiringEvents(
    cooldownId: string,
    options: { limit?: number; skip?: number } = {},
  ): Promise<QDashApi.ListCooldownWiringEventsResponse> {
    return this.read((o) =>
      this.api.cooldownWiring.listCooldownWiringEvents(
        defined({ cooldown_id: cooldownId, limit: options.limit, skip: options.skip }),
        o,
      ),
    );
  }
}
