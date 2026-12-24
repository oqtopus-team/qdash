/** QDash timeseries, task-result, flow and execution tools. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import { withAbort } from "../lib/connection/abort.js";
import { qdashWebBaseUrl } from "../lib/render/links.js";
import { EXECUTIONS_MAX_PAGE_SIZE } from "../lib/connection/qdash-connection.js";
import { qdashContext } from "../lib/context/qdash-context.js";
import { defaultChipId, makeClient } from "../lib/connection/qdash-client.js";
import { boxed } from "../lib/render/render.js";
import { toTextToolResult } from "../lib/query/results.js";
import { chipScopedParams, connectionParams } from "../lib/query/tool-params.js";
import { WAIT_EXECUTION } from "../lib/session/waits.js";
import { registerQueryTool } from "./query.js";
import { registerTimeseriesComparisonTool } from "./timeseries.js";

export function registerExecutionAndResultTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  registerQueryTool(pi, {
    name: "qdash_get_timeseries",
    label: "QDash Timeseries",
    description:
      'Get the values of one output parameter over a time range. parameter is the exact output parameter name as tasks store it (for example from metrics_config or a task result), with no aliases. Returns { data }, where data[qid] is an array of { value, error, unit, calibrated_at, execution_id, task_id } oldest first, e.g. data["6"]. data is an object keyed by target ID even when qid is set; a target with no points in the window is absent.',
    promptSnippet: "Get QDash task-result timeseries for a parameter over a time range",
    action: "timeseries",
    parameters: Type.Object({
      ...connectionParams,
      ...chipScopedParams,
      parameter: Type.String(),
      startAt: Type.String({ description: "Start timestamp, preferably UTC ISO with Z." }),
      endAt: Type.String({ description: "End timestamp, preferably UTC ISO with Z." }),
      qid: Type.Optional(Type.String()),
      tag: Type.Optional(Type.String()),
    }),
  });

  registerTimeseriesComparisonTool(pi, {
    makeClient,
    defaultChipId,
    investigationContext: () => qdashContext().investigation,
  });

  registerQueryTool(pi, {
    name: "qdash_list_task_results",
    label: "QDash List Task Results",
    description:
      'List one page of task results, newest first. Returns { items, total, skip, limit, status_counts }; items have task_id, task_name, qid, status, execution_id, message, start_at, end_at but no output parameters. limit is 1 to 100 (default 50): for more rows call again with skip increased by the rows already read until skip >= total. To count results across pages by status, task, or day, use qdash_summarize_task_results instead. qid and couplingId match one stored ID exactly ("6", "6-7").',
    promptSnippet: "List QDash task results with filters such as chip, task, status, qubit, coupling, or time range",
    action: "task_results",
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      taskName: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String()),
      couplingId: Type.Optional(Type.String()),
      executionId: Type.Optional(Type.String()),
      username: Type.Optional(Type.String()),
      status: Type.Optional(Type.String()),
      startAt: Type.Optional(Type.String({ description: "Same as startFrom." })),
      endAt: Type.Optional(Type.String({ description: "Same as startTo." })),
      startFrom: Type.Optional(Type.String({ description: "Inclusive lower bound on the task start time, ISO 8601." })),
      startTo: Type.Optional(Type.String({ description: "Inclusive upper bound on the task start time, ISO 8601." })),
      messageContains: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 100, description: "Rows in this page." })),
      skip: Type.Optional(Type.Integer({ minimum: 0, description: "Rows to skip before this page." })),
    }),
  });

  registerQueryTool(pi, {
    name: "qdash_get_task_result",
    label: "QDash Task Result",
    description:
      "Get a single task result by taskId, as QDash stores it. To diagnose it with its execution, target, and cooldown context, use qdash_get_task_result_evidence.",
    promptSnippet: "Get a QDash task result by task ID",
    action: "task_result",
    parameters: Type.Object({ ...connectionParams, taskId: Type.String() }),
  });

  registerQueryTool(pi, {
    name: "qdash_list_flows",
    label: "QDash List Flows",
    description: "List QDash flows.",
    promptSnippet: "List QDash flows",
    action: "flows",
    parameters: Type.Object(connectionParams),
  });

  registerQueryTool(pi, {
    name: "qdash_get_flow",
    label: "QDash Get Flow",
    description: "Get a QDash flow by name.",
    promptSnippet: "Get a QDash flow definition by name",
    action: "flow",
    parameters: Type.Object({ ...connectionParams, flowName: Type.String() }),
  });

  registerQueryTool(pi, {
    name: "qdash_list_executions",
    label: "QDash List Executions",
    description:
      "List one chip's QDash executions, newest first, as { executions, total }. chipId defaults to the active/default chip. Filters are page (skip, limit) and start day (date, timezone) only; there is no flow or status filter, so filter the returned rows by flow_name or status.",
    promptSnippet: "List a chip's QDash executions",
    action: "executions",
    parameters: Type.Object({
      ...connectionParams,
      ...chipScopedParams,
      limit: Type.Optional(
        Type.Integer({
          minimum: 1,
          maximum: EXECUTIONS_MAX_PAGE_SIZE,
          description: `Rows to return, from 1 to ${EXECUTIONS_MAX_PAGE_SIZE}. Defaults to 20.`,
        }),
      ),
      skip: Type.Optional(Type.Integer({ minimum: 0, description: "Rows to skip before this page." })),
      date: Type.Optional(
        Type.String({ pattern: "^\\d{8}$", description: "Only executions started on this day, YYYYMMDD." }),
      ),
      timezone: Type.Optional(
        Type.String({ description: "IANA time zone that defines the day for date. Defaults to UTC." }),
      ),
    }),
  });

  pi.registerTool({
    name: "qdash_wait_execution",
    label: "QDash Wait Execution",
    description:
      "Poll a QDash execution until it reaches a terminal state. This is read-only and does not start, cancel, or modify execution.",
    promptSnippet: "Wait for a QDash calibration execution to finish and inspect its final state",
    promptGuidelines: [
      "Use qdash_wait_execution after a confirmed calibration action when the user wants completion polling.",
      "After completion, use qdash_validate_calibration before committing or applying any candidates.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      executionId: Type.String(),
      timeoutSeconds: Type.Optional(Type.Number()),
      pollIntervalSeconds: Type.Optional(Type.Number()),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        executionId: string;
        timeoutSeconds?: number;
        pollIntervalSeconds?: number;
      },
      signal,
    ) {
      const client = await makeClient(params);
      const data = await withAbort(
        client.waitForExecution(params.executionId, {
          timeoutSeconds: params.timeoutSeconds,
          pollIntervalSeconds: params.pollIntervalSeconds,
          signal,
        }),
        signal,
        `Waiting for execution ${params.executionId}`,
      );
      return WAIT_EXECUTION.result(client, params, data);
    },
  });

  pi.registerTool({
    name: "qdash_compare_executions",
    label: "QDash Compare Executions",
    description: "Compare calibration parameter values between two QDash executions. Read-only.",
    promptSnippet: "Compare QDash calibration parameters before and after an execution",
    promptGuidelines: [
      "Use qdash_compare_executions when validating the effect of a calibration execution.",
      "A parameter difference is evidence only; require explicit review before commit or apply.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      executionIdBefore: Type.String(),
      executionIdAfter: Type.String(),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        executionIdBefore: string;
        executionIdAfter: string;
        color?: boolean;
      },
    ) {
      const client = await makeClient(params);
      const data = await client.compareExecutions(params.executionIdBefore, params.executionIdAfter);
      const changed = data.changed_parameters.length;
      const added = data.added_parameters.length;
      const removed = data.removed_parameters.length;
      const text = boxed(
        "QDash Execution Comparison",
        [
          `before ${params.executionIdBefore}`,
          `after  ${params.executionIdAfter}`,
          "",
          `changed ${changed}  added ${added}  removed ${removed}`,
          `unchanged ${data.unchanged_count}`,
          "",
          "Read-only comparison. Review changed parameters and validation figures before committing or applying candidates.",
        ],
        params.color,
      ).join("\\n");
      return toTextToolResult(text, data, { tool: "qdash_compare_executions", webBaseUrl: qdashWebBaseUrl(client) });
    },
  });

  registerQueryTool(pi, {
    name: "qdash_get_execution",
    label: "QDash Get Execution",
    description: "Get a QDash execution by executionId.",
    promptSnippet: "Get QDash execution details by execution ID",
    action: "execution",
    parameters: Type.Object({ ...connectionParams, executionId: Type.String() }),
  });
}
