/** Project-owner and system-admin reads of MCP usage. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { QDashApi } from "@oqtopus-team/qdash-sdk";
import { Type } from "typebox";

import { sdkStatusCode } from "../lib/connection/errors.js";
import type { McpUsageSummaryOptions } from "../lib/connection/qdash-connection-options.js";
import { makeClient } from "../lib/connection/qdash-client.js";
import { toTextToolResult } from "../lib/query/results.js";
import { connectionParams } from "../lib/query/tool-params.js";
import { textComponent } from "../lib/render/render.js";

const NAME = "qdash_get_mcp_usage_summary";
const SOURCES = ["all", "mcp", "code_mode"] as const;
const MAX_LIMIT = 100;
const SORTS = ["errors", "truncation", "oversized", "calls", "max_response_bytes"] as const;

/** `4/20 (20.0%)`: a count never goes without its denominator. */
export function countOf(count: number, of: number): string {
  return `${count}/${of} (${of > 0 ? `${((100 * count) / of).toFixed(1)}%` : "n/a"})`;
}

function byteText(bytes: number | null): string {
  if (bytes === null) return "n/a";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kib = bytes / 1024;
  return kib < 1024 ? `${kib.toFixed(1)} KiB` : `${(kib / 1024).toFixed(1)} MiB`;
}

const millisecondText = (value: number | null) => (value === null ? "n/a" : `${Math.round(value)} ms`);

function countLines(counts: QDashApi.McpUsageTotals, oversizedBytes: number): string[] {
  const { call_count: calls, truncation_known_count: known } = counts;
  const codes = Object.entries(counts.error_counts)
    .sort(([a, x], [b, y]) => y - x || a.localeCompare(b))
    .map(([code, count]) => `${code} ${count}`);
  return [
    `errors: ${countOf(counts.error_count, calls)}${codes.length > 0 ? `: ${codes.join(", ")}` : ""}`,
    `truncated: ${countOf(counts.truncated_count, known)}${known < calls ? `, unknown for ${calls - known} of ${calls} calls` : ""}`,
    `oversized (${byteText(oversizedBytes)} or more): ${countOf(counts.oversized_count, calls)}`,
    `retries: ${countOf(counts.retry_count, calls)}`,
    `response: avg ${byteText(counts.avg_response_bytes)}, max ${byteText(counts.max_response_bytes)}`,
    `duration: avg ${millisecondText(counts.avg_duration_ms)}, max ${millisecondText(counts.max_duration_ms)}`,
  ];
}

export function mcpUsageLines(summary: QDashApi.McpUsageSummaryResponse, sortBy: string = SORTS[0]): string[] {
  const { items, totals, oversized_threshold_bytes: oversizedBytes } = summary;
  // At the largest limit, only a narrower question shows the rest.
  const more = items.length < MAX_LIMIT ? "raise limit" : "narrow tool, mcpVersion, source, or days";
  const indent = (line: string) => `   ${line}`;
  return [
    `QDash MCP usage from ${summary.window_start} to ${summary.window_end}`,
    `Total calls: ${totals.call_count}`,
    ...countLines(totals, oversizedBytes).map(indent),
    "",
    items.length > 0
      ? `Tools by ${sortBy} (${items.length} of ${summary.total_items}${summary.has_more ? `; ${more} for the rest` : ""})`
      : "No tool calls in this window.",
    ...items.flatMap((item, index) => [
      `${index + 1}. ${item.tool} | source ${item.source} | version ${item.mcp_version} | calls ${item.call_count}`,
      ...countLines(item, oversizedBytes).map(indent),
      indent(`clients: ${item.client_names.length > 0 ? item.client_names.join(", ") : "unknown"}`),
    ]),
  ];
}

const summaryFilters = {
  days: Type.Optional(Type.Integer({ minimum: 1, maximum: 90, description: "Days up to now (default 7)." })),
  source: Type.Optional(
    Type.Union(
      SOURCES.map((source) => Type.Literal(source)),
      { description: "mcp for calls of clients, code_mode for calls of scripts, all (default) for both." },
    ),
  ),
  mcpVersion: Type.Optional(Type.String({ maxLength: 64, description: "Only this MCP server version." })),
  tool: Type.Optional(
    Type.String({ maxLength: 64, description: "Only this tool; (refused) for names no server offers." }),
  ),
  sortBy: Type.Optional(
    Type.Union(
      SORTS.map((sort) => Type.Literal(sort)),
      { description: "What ranks the tools, largest first (default errors)." },
    ),
  ),
  limit: Type.Optional(Type.Integer({ minimum: 1, maximum: MAX_LIMIT, description: "Most rows (default 50)." })),
};

export function registerMcpUsageTool(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: NAME,
    label: "QDash Get MCP Usage Summary",
    description: [
      "Rank the QDash MCP tools of the project by failed calls, cut results (truncation), oversized responses, calls, or largest response, by tool, source, and server version. Every count comes with its denominator.",
      "For the project's owners who maintain QDash or its tools: QDash refuses anyone else (403). It holds counts per hour of the last 90 days, never arguments, results, or who called.",
      "source code_mode counts calls of qdash_execute scripts, which happen within that tool's own mcp call: do not add the two up as round trips.",
    ].join(" "),
    promptSnippet: "Rank QDash MCP tools by errors, truncation, or response size",
    promptGuidelines: [
      "When you report qdash_get_mcp_usage_summary results, give each count with its denominator, as in 4/20, and say how many calls have unknown truncation.",
    ],
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    parameters: Type.Object({
      ...connectionParams,
      ...summaryFilters,
    }),
    async execute(
      _toolCallId,
      params: { profile?: string; configPath?: string; useEnv?: boolean } & McpUsageSummaryOptions,
    ) {
      const client = await makeClient(params);
      let summary: QDashApi.McpUsageSummaryResponse;
      try {
        summary = await client.getMcpUsageSummary(params);
      } catch (error) {
        if (sdkStatusCode(error) !== 403) throw error;
        throw new Error("Only an owner of the QDash project can read its MCP usage (403).", { cause: error });
      }
      return toTextToolResult(mcpUsageLines(summary, params.sortBy).join("\n"), summary, { tool: NAME });
    },
    renderResult(result, _options, theme) {
      const text = result.content.map((block) => (block.type === "text" ? block.text : "")).join("\n");
      return textComponent(text.split("\n"), theme, true);
    },
  });
  registerAdminUsageTools(pi);
}

const ADMIN_SUMMARY = "qdash_get_admin_mcp_usage_summary";
const ADMIN_SERIES = "qdash_get_admin_mcp_usage_timeseries";
const adminWindow = {
  projectId: Type.String({
    minLength: 1,
    description: 'One project ID, or "all" only for an explicitly requested cross-project aggregate.',
  }),
  since: Type.Optional(Type.String({ description: "ISO 8601 start, UTC if no offset. Retention is 90 days." })),
  until: Type.Optional(Type.String({ description: "Exclusive ISO 8601 end, defaults to now." })),
};

interface AdminWindow {
  projectId: string;
  since?: string;
  until?: string;
}

function usageScope({ projectId, since, until }: AdminWindow) {
  if (!projectId?.trim() || projectId !== projectId.trim()) throw new Error('Specify a project ID or "all".');
  return { project_id: projectId === "all" ? undefined : projectId, since, until };
}

interface ComparisonParams {
  baselineVersion?: string;
  mcpVersion?: string;
  tool?: string;
  source?: string;
}

/** The versions to compare, or `undefined` when no baseline is given. */
function comparedVersions({ baselineVersion: baseline, mcpVersion: current, tool, source }: ComparisonParams) {
  if (baseline === undefined) return undefined;
  if (
    !baseline.trim() ||
    !current?.trim() ||
    baseline.trim() === current.trim() ||
    baseline !== baseline.trim() ||
    current !== current.trim() ||
    !tool?.trim() ||
    tool !== tool.trim() ||
    (source !== "mcp" && source !== "code_mode")
  )
    throw new Error(
      "Compare two distinct versions with mcpVersion, baselineVersion, tool and source (mcp or code_mode).",
    );
  return { baseline, current };
}

async function adminRead<T>(read: () => Promise<T>): Promise<T> {
  try {
    return await read();
  } catch (error) {
    if (sdkStatusCode(error) !== 403) throw error;
    throw new Error("Only a QDash system administrator can read admin MCP usage (403).", { cause: error });
  }
}

const adminGuidance =
  "For system administrators only (403 otherwise). Choose a project ID or explicitly request all projects combined. Client calls (mcp) include the outer call of code_mode scripts. Count them separately when measuring round trips.";

function compareTotals(before: QDashApi.McpUsageTotals, after: QDashApi.McpUsageTotals) {
  const rateChange = (x: number, y: number, n = before.call_count, m = after.call_count) =>
    n && m ? 100 * (y / m - x / n) : null;
  const percentChange = (x: number | null, y: number | null) => (x && y !== null ? 100 * ((y - x) / x) : null);
  return {
    errorsPp: rateChange(before.error_count, after.error_count),
    truncatedPp: rateChange(
      before.truncated_count,
      after.truncated_count,
      before.truncation_known_count,
      after.truncation_known_count,
    ),
    oversizedPp: rateChange(before.oversized_count, after.oversized_count),
    retriesPp: rateChange(before.retry_count, after.retry_count),
    meanBytesPercent: percentChange(before.avg_response_bytes, after.avg_response_bytes),
    meanMsPercent: percentChange(before.avg_duration_ms, after.avg_duration_ms),
  };
}

function registerAdminUsageTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: ADMIN_SUMMARY,
    label: "QDash Admin MCP Usage Summary",
    description:
      "Rank MCP tools by errors, truncation, oversized responses, calls or response size. An explicit since overrides days. Compare mcpVersion against baselineVersion for one tool and source. " +
      adminGuidance,
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    parameters: Type.Object({
      ...connectionParams,
      ...summaryFilters,
      ...adminWindow,
      baselineVersion: Type.Optional(
        Type.String({
          minLength: 1,
          maxLength: 64,
          description:
            "Compare totals against this earlier version. Requires a distinct mcpVersion, tool and source (mcp or code_mode). Both versions use the same window, ending at the last complete UTC hour by default.",
        }),
      ),
    }),
    async execute(_id, params) {
      const scope = usageScope(params);
      const comparison = comparedVersions(params);
      const client = await makeClient(params);
      const request = {
        ...scope,
        days: params.days,
        source: params.source,
        tool: params.tool,
        mcp_version: params.mcpVersion,
        sort_by: params.sortBy,
        limit: params.limit,
      };
      if (comparison) {
        const { baseline, current } = comparison;
        // The API rounds the end up to an hour and clips it to server time. An open
        // hour would have different end times on the two reads.
        const hour = new Date();
        hour.setUTCMinutes(0, 0, 0);
        const until = params.until ?? hour.toISOString();
        const read = (version: string) =>
          adminRead(() =>
            client.getAdminMcpUsageSummary({
              ...request,
              until,
              mcp_version: version,
              limit: 1,
            }),
          );
        const before = await read(baseline);
        const after = await read(current);
        if (
          before.window_start !== after.window_start ||
          before.window_end !== after.window_end ||
          before.oversized_threshold_bytes !== after.oversized_threshold_bytes
        )
          throw new Error(
            "Cannot compare different usage windows or response size thresholds. Use completed UTC hours.",
          );
        const delta = compareTotals(before.totals, after.totals);
        const change = (value: number | null, unit = " pp") =>
          value === null ? "n/a" : `${value > 0 ? "+" : ""}${value.toFixed(2)}${unit}`;
        const lines = [
          `Project: ${scope.project_id ?? "all projects combined"} | Source: ${params.source} | Tool: ${params.tool}`,
          `MCP usage from ${before.window_start} to ${before.window_end}`,
          `Baseline ${baseline}: ${before.totals.call_count} calls`,
          ...countLines(before.totals, before.oversized_threshold_bytes),
          `Current ${current}: ${after.totals.call_count} calls`,
          ...countLines(after.totals, after.oversized_threshold_bytes),
          `Current minus baseline: errors ${change(delta.errorsPp)}, truncated ${change(delta.truncatedPp)}, oversized ${change(delta.oversizedPp)}, retries ${change(delta.retriesPp)}`,
          `Relative change: mean bytes ${change(delta.meanBytesPercent, "%")}, mean ms ${change(delta.meanMsPercent, "%")}`,
        ];
        return toTextToolResult(
          lines.join("\n"),
          { baselineVersion: baseline, mcpVersion: current, before, after, delta },
          { tool: ADMIN_SUMMARY },
        );
      }
      const summary = await adminRead(() => client.getAdminMcpUsageSummary(request));
      const title = `Project: ${scope.project_id ?? "all projects combined"} | Source: ${params.source ?? "all"}`;
      return toTextToolResult([title, ...mcpUsageLines(summary, params.sortBy)].join("\n"), summary, {
        tool: ADMIN_SUMMARY,
      });
    },
  });

  pi.registerTool({
    name: ADMIN_SERIES,
    label: "QDash Admin MCP Usage Timeseries",
    description:
      "Inspect UTC hourly or daily MCP usage counts, including empty buckets. Defaults to the last seven days. " +
      adminGuidance,
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    parameters: Type.Object({
      ...connectionParams,
      ...adminWindow,
      tool: summaryFilters.tool,
      source: summaryFilters.source,
      granularity: Type.Optional(
        Type.Union([Type.Literal("hour"), Type.Literal("day")], {
          description: "Hourly for at most 14 days. Defaults to hour through 48 hours and day thereafter.",
        }),
      ),
    }),
    async execute(_id, params) {
      const scope = usageScope(params);
      const client = await makeClient(params);
      const series = await adminRead(() =>
        client.getAdminMcpUsageTimeseries({
          ...scope,
          tool: params.tool,
          source: params.source === "all" ? undefined : params.source,
          granularity: params.granularity,
        }),
      );
      const lines = [
        `Project: ${scope.project_id ?? "all projects combined"} | Source: ${params.source ?? "all"} | Tool: ${params.tool ?? "all"}`,
        `MCP usage per UTC ${series.granularity} from ${series.window.start} to ${series.window.end}`,
        "UTC start | calls | errors | truncated/checked | unknown | oversized | retries | mean ms | max bytes",
        ...series.points.map((p) =>
          [
            p.bucket_start,
            p.calls,
            p.errors,
            `${p.truncated}/${p.truncation_checked}`,
            p.calls - p.truncation_checked,
            p.oversized,
            p.retry_count,
            p.mean_duration_ms ?? "n/a",
            p.max_response_bytes,
          ].join(" | "),
        ),
      ];
      if (!series.points.length) lines.push("No buckets in this window.");
      return toTextToolResult(lines.join("\n"), series, { tool: ADMIN_SERIES });
    },
  });
}
