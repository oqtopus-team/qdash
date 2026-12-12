/** The read-only `qdash_query` actions: their parameters, schema, checks and dispatch. */

import { Type } from "typebox";

import { executionListProblems } from "../connection/qdash-connection.js";
import { errorText } from "../connection/errors.js";
import { applyQDashContext } from "../context/qdash-context.js";
import { defaultChipId, makeClient, requireValue } from "../connection/qdash-client.js";
import {
  checkQueryResponse,
  isContractedAction,
  targetHistoryProblem,
  taskResultPageProblem,
} from "./query-contracts.js";
import { toTextToolResult } from "./results.js";
import {
  errorStatus,
  fileContentSourceGuidance,
  filesTreeSourceGuidance,
  looksLikeSourcePath,
} from "../guidance/source-guidance.js";
import { connectionParams } from "./tool-params.js";
import {
  isMetricScriptQueryAction,
  metricScriptQuery,
  type MetricScriptQueryAction,
} from "../../tools/metric-scripts.js";

export type QDashQueryParams = {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  action:
    | "chips"
    | "default_chip"
    | "metrics_config"
    | "chip_metrics"
    | "chip_qubits"
    | "chip_qubit"
    | "chip_couplings"
    | "chip_coupling"
    | "cryostats"
    | "cryostat"
    | "cooldowns"
    | "cooldown"
    | "cooldown_wiring_events"
    | "timeseries"
    | "task_results"
    | "task_result"
    | "task_note"
    | "qubit_latest"
    | "qubit_history"
    | "coupling_latest"
    | "coupling_history"
    | "tasks"
    | "task_knowledge"
    | "task_knowledge_markdown"
    | "projects"
    | "project"
    | "files_tree"
    | "file_content"
    | "git_status"
    | "flows"
    | "flow"
    | "flow_templates"
    | "flow_template"
    | "flow_helper_files"
    | "flow_helper_file"
    | MetricScriptQueryAction
    | "executions"
    | "execution"
    | "forum_posts"
    | "provenance_stats"
    | "provenance_history"
    | "provenance_changes"
    | "provenance_lineage"
    | "provenance_activity_lineage"
    | "provenance_impact";
  chipId?: string;
  qid?: string;
  couplingId?: string;
  cryoId?: string;
  cooldownId?: string;
  taskId?: string;
  taskName?: string;
  task?: string;
  projectId?: string;
  path?: string;
  flowName?: string;
  templateId?: string;
  scriptId?: string;
  dashboardId?: string;
  filename?: string;
  executionId?: string;
  entityId?: string;
  parameter?: string;
  parameterName?: string;
  tag?: string;
  date?: string;
  timezone?: string;
  backend?: string;
  status?: string;
  username?: string;
  messageContains?: string;
  startAt?: string;
  endAt?: string;
  startFrom?: string;
  startTo?: string;
  withinHours?: number;
  limit?: number;
  skip?: number;
  offset?: number;
};

const QueryAction = Type.Union([
  Type.Literal("chips"),
  Type.Literal("default_chip"),
  Type.Literal("metrics_config"),
  Type.Literal("chip_metrics"),
  Type.Literal("chip_qubits"),
  Type.Literal("chip_qubit"),
  Type.Literal("chip_couplings"),
  Type.Literal("chip_coupling"),
  Type.Literal("cryostats"),
  Type.Literal("cryostat"),
  Type.Literal("cooldowns"),
  Type.Literal("cooldown"),
  Type.Literal("cooldown_wiring_events"),
  Type.Literal("timeseries"),
  Type.Literal("task_results"),
  Type.Literal("task_result"),
  Type.Literal("task_note"),
  Type.Literal("qubit_latest"),
  Type.Literal("qubit_history"),
  Type.Literal("coupling_latest"),
  Type.Literal("coupling_history"),
  Type.Literal("tasks"),
  Type.Literal("task_knowledge"),
  Type.Literal("task_knowledge_markdown"),
  Type.Literal("projects"),
  Type.Literal("project"),
  Type.Literal("files_tree"),
  Type.Literal("file_content"),
  Type.Literal("git_status"),
  Type.Literal("flows"),
  Type.Literal("flow"),
  Type.Literal("flow_templates"),
  Type.Literal("flow_template"),
  Type.Literal("flow_helper_files"),
  Type.Literal("flow_helper_file"),
  Type.Literal("metric_scripts"),
  Type.Literal("metric_script"),
  Type.Literal("metric_script_templates"),
  Type.Literal("metric_script_template"),
  Type.Literal("metric_script_catalog"),
  Type.Literal("dashboards"),
  Type.Literal("dashboard"),
  Type.Literal("dashboard_templates"),
  Type.Literal("dashboard_template"),
  Type.Literal("executions"),
  Type.Literal("execution"),
  Type.Literal("forum_posts"),
  Type.Literal("provenance_stats"),
  Type.Literal("provenance_history"),
  Type.Literal("provenance_changes"),
  Type.Literal("provenance_lineage"),
  Type.Literal("provenance_activity_lineage"),
  Type.Literal("provenance_impact"),
]);

export const querySchema = Type.Object({
  ...connectionParams,
  action: QueryAction,
  chipId: Type.Optional(
    Type.String({ description: "Chip ID. Defaults to the active/default chip for chip-scoped actions when omitted." }),
  ),
  qid: Type.Optional(Type.String()),
  couplingId: Type.Optional(Type.String()),
  cryoId: Type.Optional(Type.String()),
  cooldownId: Type.Optional(Type.String()),
  taskId: Type.Optional(Type.String()),
  taskName: Type.Optional(Type.String()),
  task: Type.Optional(
    Type.String({
      description:
        "Task name for qubit_latest, coupling_latest, qubit_history and coupling_history (taskName is accepted too).",
    }),
  ),
  projectId: Type.Optional(Type.String()),
  path: Type.Optional(
    Type.String({
      description:
        "file_content only: a file path relative to the calibration config directory. Not source code; read QDash or qubex source with qdash_read_source. files_tree takes no path.",
    }),
  ),
  flowName: Type.Optional(Type.String()),
  templateId: Type.Optional(
    Type.String({ description: "flow_template, metric_script_template or dashboard_template: the template ID." }),
  ),
  scriptId: Type.Optional(Type.String({ description: "metric_script: the script ID (ms_…)." })),
  dashboardId: Type.Optional(Type.String({ description: "dashboard: the dashboard ID." })),
  filename: Type.Optional(Type.String()),
  executionId: Type.Optional(Type.String()),
  entityId: Type.Optional(Type.String()),
  parameter: Type.Optional(Type.String({ description: "Metric/parameter name for timeseries." })),
  parameterName: Type.Optional(Type.String()),
  tag: Type.Optional(Type.String()),
  date: Type.Optional(
    Type.String({
      description:
        "executions only: only executions started on this day, YYYYMMDD. qubit_history and coupling_history take no date and return the whole history.",
    }),
  ),
  timezone: Type.Optional(
    Type.String({ description: "executions only: IANA time zone that defines the day for date. Defaults to UTC." }),
  ),
  backend: Type.Optional(Type.String()),
  status: Type.Optional(
    Type.String({ description: "task_results or forum_posts status filter. executions has no status filter." }),
  ),
  username: Type.Optional(Type.String()),
  messageContains: Type.Optional(Type.String()),
  startAt: Type.Optional(Type.String()),
  endAt: Type.Optional(Type.String()),
  startFrom: Type.Optional(Type.String()),
  startTo: Type.Optional(Type.String()),
  withinHours: Type.Optional(Type.Number()),
  limit: Type.Optional(
    Type.Number({ description: "Page size. task_results and executions: an integer from 1 to 100." }),
  ),
  skip: Type.Optional(
    Type.Number({ description: "Rows to skip. task_results and executions: an integer of 0 or more." }),
  ),
  offset: Type.Optional(Type.Number()),
});

/**
 * The `qid` filter of a task-result query: the API filters qubits and
 * couplings by one exact ID, so `couplingId` is sent as `qid`.
 */
function taskResultTarget(params: { qid?: string; couplingId?: string }): string | undefined {
  if (params.qid !== undefined && params.couplingId !== undefined && params.qid !== params.couplingId) {
    throw new Error(
      "task_results: give qid or couplingId, not both; QDash filters task results by one exact target ID.",
    );
  }
  return params.qid ?? params.couplingId;
}

/**
 * Run a read-only query. Task-result paging is checked before any request,
 * and the response of an action with a contract (query-contracts.ts) is
 * checked against it, so a script never reads a malformed response as empty.
 */
export async function executeQuery(params: QDashQueryParams) {
  if (params.action === "task_results") {
    const problem = taskResultPageProblem(params);
    if (problem) throw new Error(`task_results: ${problem}`);
  }
  if (params.action === "executions") {
    // The client's own check, run before the default chip is resolved so a bad call sends nothing.
    const { flowName, status, skip, limit, date, timezone } = params;
    const problems = executionListProblems({ flowName, status, skip, limit, date, timezone });
    if (problems.length > 0) throw new Error(`executions: ${problems.join("; ")}. No request was sent.`);
  }
  if (params.action === "qubit_history" || params.action === "coupling_history") {
    const problem = targetHistoryProblem({ action: params.action, date: params.date });
    if (problem) throw new Error(`${params.action}: ${problem}`);
  }
  const data = await dispatchQuery(params);
  return isContractedAction(params.action) ? checkQueryResponse(params.action, data) : data;
}

async function dispatchQuery(params: QDashQueryParams) {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  if (isMetricScriptQueryAction(params.action)) return metricScriptQuery(client, params.action, params);
  switch (params.action) {
    case "chips":
      return client.listChips();
    case "default_chip":
      return client.getDefaultChip();
    case "metrics_config":
      return client.getMetricsConfig();
    case "chip_metrics":
      return client.getChipMetrics(await defaultChipId(client, params.chipId));
    case "chip_qubits":
      return client.listChipQubits(await defaultChipId(client, params.chipId), {
        limit: params.limit,
        offset: params.offset,
      });
    case "chip_qubit":
      return client.getChipQubit(await defaultChipId(client, params.chipId), requireValue(params.qid, "qid"));
    case "chip_couplings":
      return client.listChipCouplings(await defaultChipId(client, params.chipId), {
        limit: params.limit,
        offset: params.offset,
      });
    case "chip_coupling":
      return client.getChipCoupling(
        await defaultChipId(client, params.chipId),
        requireValue(params.couplingId, "couplingId"),
      );
    case "cryostats":
      return client.listCryostats();
    case "cryostat":
      return client.getCryostat(requireValue(params.cryoId, "cryoId"));
    case "cooldowns":
      return client.listCooldowns({ cryoId: params.cryoId, chipId: params.chipId });
    case "cooldown":
      return client.getCooldown(requireValue(params.cooldownId, "cooldownId"));
    case "cooldown_wiring_events":
      return client.listCooldownWiringEvents(requireValue(params.cooldownId, "cooldownId"), {
        limit: params.limit,
        skip: params.skip,
      });
    case "timeseries":
      return client.getTaskResultsTimeseries({
        chipId: await defaultChipId(client, params.chipId),
        parameter: requireValue(params.parameter, "parameter"),
        tag: params.tag,
        qid: params.qid,
        startAt: requireValue(params.startAt, "startAt"),
        endAt: requireValue(params.endAt, "endAt"),
      });
    case "task_results":
      return client.listTaskResults({
        chipId: params.chipId,
        taskName: params.taskName,
        qid: taskResultTarget(params),
        executionId: params.executionId,
        username: params.username,
        status: params.status,
        startFrom: params.startFrom ?? params.startAt,
        startTo: params.startTo ?? params.endAt,
        messageContains: params.messageContains,
        limit: params.limit,
        skip: params.skip,
      });
    case "task_result":
      return client.getTaskResult(requireValue(params.taskId, "taskId"));
    case "task_note":
      return client.getTaskNote(requireValue(params.taskId, "taskId"));
    case "qubit_latest":
      return client.getLatestQubitTaskResults(
        await defaultChipId(client, params.chipId),
        requireValue(params.task ?? params.taskName, "task"),
      );
    case "qubit_history":
      return client.getQubitTaskHistory({
        chipId: await defaultChipId(client, params.chipId),
        qid: requireValue(params.qid, "qid"),
        task: requireValue(params.task ?? params.taskName, "task"),
      });
    case "coupling_latest":
      return client.getLatestCouplingTaskResults(
        await defaultChipId(client, params.chipId),
        requireValue(params.task ?? params.taskName, "task"),
      );
    case "coupling_history":
      return client.getCouplingTaskHistory({
        chipId: await defaultChipId(client, params.chipId),
        couplingId: requireValue(params.couplingId, "couplingId"),
        task: requireValue(params.task ?? params.taskName, "task"),
      });
    case "tasks":
      return client.listTasks(params.backend);
    case "task_knowledge":
      return params.taskName ? client.getTaskKnowledge(params.taskName) : client.listTaskKnowledge();
    case "task_knowledge_markdown":
      return client.getTaskKnowledgeMarkdown(requireValue(params.taskName, "taskName"));
    case "projects":
      return client.listProjects();
    case "project":
      return client.getProject(requireValue(params.projectId, "projectId"));
    case "files_tree":
      return client.getFilesTree();
    case "file_content":
      return client.getFileContent(requireValue(params.path, "path"));
    case "git_status":
      return client.getGitStatus();
    case "flows":
      return client.listFlows();
    case "flow":
      return client.getFlow(requireValue(params.flowName, "flowName"));
    case "flow_templates":
      return client.listFlowTemplates();
    case "flow_template":
      return client.getFlowTemplate(requireValue(params.templateId, "templateId"));
    case "flow_helper_files":
      return client.listFlowHelperFiles();
    case "flow_helper_file":
      return client.getFlowHelperFile(requireValue(params.filename, "filename"));
    case "executions":
      return client.listExecutions({
        chipId: await defaultChipId(client, params.chipId),
        skip: params.skip,
        limit: params.limit,
        date: params.date,
        timezone: params.timezone,
      });
    case "execution":
      return client.getExecution(requireValue(params.executionId, "executionId"));
    case "forum_posts":
      return client.listForumPosts({
        status: params.status,
        chipId: params.chipId,
        limit: params.limit,
        skip: params.skip,
      });
    case "provenance_stats":
      return client.getProvenanceStats();
    // chipId is the given or context chip; with neither, the history spans every chip (no default-chip lookup).
    case "provenance_history":
      return client.getParameterHistory({
        parameterName: requireValue(params.parameterName ?? params.parameter, "parameterName"),
        qid: requireValue(params.qid, "qid"),
        chipId: params.chipId,
        limit: params.limit,
      });
    case "provenance_changes": {
      const parameterName = params.parameterName ?? params.parameter;
      return client.getRecentChanges({
        parameterNames: parameterName ? [parameterName] : undefined,
        withinHours: params.withinHours,
        limit: params.limit,
      });
    }
    case "provenance_lineage":
      return client.getProvenanceLineage(requireValue(params.entityId, "entityId"));
    // From a task run's activity: works for a failed task that generated no parameter.
    case "provenance_activity_lineage":
      return client.getProvenanceActivityLineage({
        executionId: requireValue(params.executionId, "executionId"),
        taskId: requireValue(params.taskId, "taskId"),
      });
    case "provenance_impact":
      return client.getProvenanceImpact(requireValue(params.entityId, "entityId"));
  }
}

/**
 * A source-code request sent to the config file actions, answered with the source
 * tool call to make instead. files_tree takes no path, so a path is never ignored
 * silently; file_content keeps its config semantics and only a config miss (400 or
 * 404) on a source-looking path becomes guidance. Other errors propagate.
 */
export function filesTreeWithPath(params: QDashQueryParams) {
  const path = params.path?.trim();
  if (params.action !== "files_tree" || !path) return undefined;
  return toTextToolResult(
    filesTreeSourceGuidance(path),
    { error: "files_tree takes no path" },
    { action: params.action, path, misdirected: true },
  );
}

export function fileContentSourceMiss(params: QDashQueryParams, error: unknown) {
  const path = params.path?.trim();
  if (params.action !== "file_content" || !path || !looksLikeSourcePath(path)) return undefined;
  const status = errorStatus(error);
  if (status !== 400 && status !== 404) return undefined;
  const reason = `config file API: ${errorText(error)}`;
  return toTextToolResult(
    fileContentSourceGuidance(path, reason),
    { error: reason },
    { action: params.action, path, misdirected: true },
  );
}
