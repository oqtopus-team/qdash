/**
 * The generic read-only QDash tools: `qdash_config_info`, `qdash_query`, the
 * explicit `qdash_raw_get` fallback, and the helper that registers a dedicated
 * tool for one `qdash_query` action.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type, type TSchema } from "typebox";

import { configProfiles, connectionSource } from "../lib/connection/connection.js";
import { errorText } from "../lib/connection/errors.js";
import { safeConfig, qdashWebBaseUrl, withQDashLinks } from "../lib/render/links.js";
import { applyQDashContext } from "../lib/context/qdash-context.js";
import { makeClient, rawGet } from "../lib/connection/qdash-client.js";
import {
  executeQuery,
  fileContentSourceMiss,
  filesTreeWithPath,
  querySchema,
  type QDashQueryParams,
} from "../lib/query/qdash-query.js";
import { isContractedAction, QUERY_CONTRACTS } from "../lib/query/query-contracts.js";
import { QUERY_OUTPUT_SCHEMAS } from "../lib/query/query-output-schemas.js";
import { toToolResult } from "../lib/query/results.js";
import { connectionParams } from "../lib/query/tool-params.js";

type RawGetParams = {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  path: string;
  query?: Record<string, string | number | boolean | null | undefined>;
};

function outputSchemaOf(action: QDashQueryParams["action"]): { outputSchema?: TSchema } {
  if (isContractedAction(action)) return { outputSchema: QUERY_CONTRACTS[action] };
  const declared = QUERY_OUTPUT_SCHEMAS[action];
  return declared ? { outputSchema: declared } : {};
}

/** Register a dedicated read-only tool for one `qdash_query` action. */
export function registerQueryTool(
  pi: Pick<ExtensionAPI, "registerTool">,
  tool: {
    name: string;
    label: string;
    description: string;
    promptSnippet: string;
    action: QDashQueryParams["action"];
    parameters: ReturnType<typeof Type.Object>;
  },
): void {
  pi.registerTool({
    name: tool.name,
    label: tool.label,
    description: tool.description,
    promptSnippet: tool.promptSnippet,
    // A script's declaration of the tool shows the response shape: the one pi-qdash checks, or
    // else the declared one.
    ...outputSchemaOf(tool.action),
    promptGuidelines: [
      `Prefer ${tool.name} for this specific read-only QDash operation instead of qdash_query or qdash_raw_get.`,
      "Never expose QDash tokens, passwords, or Cloudflare Access secrets.",
    ],
    parameters: tool.parameters,
    async execute(_toolCallId, params: Omit<QDashQueryParams, "action">) {
      const data = await executeQuery({ ...params, action: tool.action });
      const client = await makeClient(params);
      return toToolResult(withQDashLinks(client, data), {
        action: tool.action,
        tool: tool.name,
        webBaseUrl: qdashWebBaseUrl(client),
      });
    },
  });
}

export function registerQueryTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: "qdash_config_info",
    label: "QDash Config Info",
    description: "Show non-secret QDash client configuration and available local profiles.",
    promptSnippet: "Inspect QDash profile availability and non-secret connection settings",
    promptGuidelines: [
      "Use qdash_config_info before QDash queries when profile or configuration is unclear. Never expose QDash secrets.",
    ],
    parameters: Type.Object(connectionParams),
    async execute(_toolCallId, params: { profile?: string; configPath?: string; useEnv?: boolean }) {
      const profiles = configProfiles(params.configPath);
      try {
        const client = await makeClient(params);
        return toToolResult({ profiles, active: safeConfig(client, connectionSource(applyQDashContext(params))) });
      } catch (error) {
        return toToolResult({ profiles, error: errorText(error) });
      }
    },
  });

  pi.registerTool({
    name: "qdash_query",
    label: "QDash Query",
    description: "Run common read-only QDash queries via @oqtopus-team/qdash-sdk.",
    promptSnippet:
      "Query QDash chips, cryostats, cooldown wiring, metrics, tasks, files, flows, metric scripts, dashboards, executions, projects, forum posts, and provenance",
    promptGuidelines: [
      "Prefer dedicated QDash tools such as qdash_list_chips, qdash_get_chip_metrics, qdash_list_task_results, qdash_summarize_task_results, qdash_list_forum_posts, qdash_list_flows, and qdash_list_executions when they match the task.",
      "Use qdash_query for read-only QDash data access not covered by a dedicated tool, instead of curl or scraping the UI.",
      "The task_results, chip_metrics, and timeseries actions return the same data as qdash_list_task_results, qdash_get_chip_metrics, and qdash_get_timeseries; their descriptions give the shape. task_results takes limit 1 to 100 and pages with skip.",
      'files_tree and file_content cover only the calibration config directory; for QDash or qubex source code use qdash_list_source_roots, qdash_search_source and qdash_read_source (for example qdash_read_source {"path":"qdash/workflow/execution/task/runner.py"}).',
      "Ask for confirmation before using operational or write APIs; qdash_query intentionally exposes read-only operations only.",
      "Never expose QDash tokens, passwords, or Cloudflare Access secrets.",
    ],
    parameters: querySchema,
    async execute(_toolCallId, params: QDashQueryParams) {
      const misdirected = filesTreeWithPath(params);
      if (misdirected) return misdirected;
      let data: unknown;
      try {
        data = await executeQuery(params);
      } catch (error) {
        const guidance = fileContentSourceMiss(params, error);
        if (guidance) return guidance;
        throw error;
      }
      const client = await makeClient(params);
      return toToolResult(withQDashLinks(client, data), { action: params.action, webBaseUrl: qdashWebBaseUrl(client) });
    },
  });
}

export function registerRawGetTool(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: "qdash_raw_get",
    label: "QDash Raw GET",
    description:
      "Run a read-only raw GET request through the qdash-sdk session for endpoints not covered by qdash_query.",
    promptSnippet: "Call a read-only QDash GET endpoint through qdash-sdk",
    promptGuidelines: [
      "Use qdash_raw_get only for read-only QDash endpoints not covered by qdash_query. Do not use it for operationally sensitive endpoints without user confirmation.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      path: Type.String({ description: "API path, e.g. /task-results/timeseries" }),
      query: Type.Optional(Type.Record(Type.String(), Type.Any())),
    }),
    async execute(_toolCallId, params: RawGetParams) {
      if (!params.path.startsWith("/")) throw new Error("path must start with '/'");
      if (
        /\/files\/git\/(pull|push)|\/flows\/[^/]+\/execute|\/executions\/[^/]+\/re-execute|\/admin\b|\/auth\b/i.test(
          params.path,
        )
      ) {
        throw new Error(
          "This endpoint is operationally sensitive; ask the user for explicit confirmation and use an appropriate dedicated workflow.",
        );
      }
      const client = await makeClient(params);
      const data = await rawGet(client, params.path, params.query);
      return toToolResult(data, { path: params.path });
    },
  });
}
