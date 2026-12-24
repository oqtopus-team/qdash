/** The compact QDash status dashboard shown by `qdash_dashboard` and the dashboard commands. */

import type { Theme } from "@earendil-works/pi-coding-agent";
import { truncateToWidth } from "@earendil-works/pi-tui";

import { applyQDashContext, qdashContext } from "../context/qdash-context.js";
import { defaultChipId, makeClient } from "../connection/qdash-client.js";
import { arrayFromPayload, compactItems, formatItem, payloadTotal, shortId } from "../render/payload.js";
import { ansi, boxed } from "../render/render.js";

export async function buildDashboard(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  limit?: number;
}) {
  params = applyQDashContext(params);
  const limit = params.limit ?? 5;
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const [chips, openThreads, recentExecutions, failedTaskResults, provenanceStats] = await Promise.allSettled([
    client.listChips(),
    client.listForumPosts({ chipId, status: "open", limit }),
    client.listExecutions({ chipId, limit }),
    client.listTaskResults({ chipId, status: "failed", limit }),
    client.getProvenanceStats(),
  ]);
  const value = <T>(result: PromiseSettledResult<T>): T | { error: string } =>
    result.status === "fulfilled"
      ? result.value
      : { error: result.reason instanceof Error ? result.reason.message : String(result.reason) };
  const threadsPayload = value(openThreads);
  const executionsPayload = value(recentExecutions);
  const failedTasksPayload = value(failedTaskResults);
  return {
    context: { ...qdashContext(), profile: params.profile ?? qdashContext().profile, chipId },
    chips: value(chips),
    openThreads: {
      count: payloadTotal(threadsPayload),
      shown: arrayFromPayload(threadsPayload).length,
      items: compactItems(
        threadsPayload,
        ["number", "title", "category", "target_type", "target_id", "created_at"],
        limit,
      ),
      raw: threadsPayload,
    },
    recentExecutions: {
      count: payloadTotal(executionsPayload),
      shown: arrayFromPayload(executionsPayload).length,
      items: compactItems(
        executionsPayload,
        ["execution_id", "flow_run_id", "flow_name", "status", "created_at", "started_at", "finished_at"],
        limit,
      ),
      raw: executionsPayload,
    },
    failedTaskResults: {
      count: payloadTotal(failedTasksPayload),
      shown: arrayFromPayload(failedTasksPayload).length,
      items: compactItems(
        failedTasksPayload,
        ["task_id", "task_name", "invocation", "status", "qid", "coupling_id", "start_at", "created_at"],
        limit,
      ),
      raw: failedTasksPayload,
    },
    provenanceStats: value(provenanceStats),
  };
}

export function dashboardLines(dashboard: Awaited<ReturnType<typeof buildDashboard>>, color = false): string[] {
  const chips = arrayFromPayload(dashboard.chips);
  const profile = dashboard.context.profile ?? "env/default";
  const session = dashboard.context.agentSessionId ? shortId(dashboard.context.agentSessionId) : "none";
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const dim = (text: string) => (color ? ansi("2", text) : text);
  const success = (text: string) => (color ? ansi("32", text) : text);
  const warning = (text: string) => (color ? ansi("33", text) : text);
  const error = (text: string) => (color ? ansi("31", text) : text);
  const threadCount =
    dashboard.openThreads.count > 0
      ? warning(String(dashboard.openThreads.count))
      : success(String(dashboard.openThreads.count));
  const failedCount =
    dashboard.failedTaskResults.count > 0
      ? error(`${dashboard.failedTaskResults.shown}/${dashboard.failedTaskResults.count}`)
      : success(`${dashboard.failedTaskResults.shown}/${dashboard.failedTaskResults.count}`);
  return boxed(
    "QDash Harness",
    [
      `${muted("profile")} ${accent(profile)}   ${muted("chip")} ${accent(dashboard.context.chipId)}   ${muted("session")} ${dim(session)}`,
      `${muted("chips")} ${success(String(chips.length))}   ${muted("open threads")} ${threadCount}   ${muted("executions")} ${accent(`${dashboard.recentExecutions.shown}/${dashboard.recentExecutions.count}`)}   ${muted("failed tasks")} ${failedCount}`,
      "",
      accent("Open Forum threads"),
      ...(dashboard.openThreads.items.length > 0
        ? dashboard.openThreads.items.map((item, index) => `  ${warning(formatItem(item, `thread-${index + 1}`))}`)
        : [`  ${dim("none")}`]),
      "",
      accent("Recent executions"),
      ...(dashboard.recentExecutions.items.length > 0
        ? dashboard.recentExecutions.items.map((item, index) => `  ${muted(formatItem(item, `exec-${index + 1}`))}`)
        : [`  ${dim("none")}`]),
      "",
      accent("Failed task results"),
      ...(dashboard.failedTaskResults.items.length > 0
        ? dashboard.failedTaskResults.items.map((item, index) => `  ${error(formatItem(item, `task-${index + 1}`))}`)
        : [`  ${dim("none")}`]),
    ],
    color,
  );
}

function styledDashboardLines(dashboard: Awaited<ReturnType<typeof buildDashboard>>, theme: Theme): string[] {
  const chips = arrayFromPayload(dashboard.chips);
  const profile = dashboard.context.profile ?? "env/default";
  const session = dashboard.context.agentSessionId ? shortId(dashboard.context.agentSessionId) : "none";
  const threadColor = dashboard.openThreads.count > 0 ? "warning" : "success";
  const failedColor = dashboard.failedTaskResults.count > 0 ? "error" : "success";
  return [
    theme.fg("accent", theme.bold("QDash Harness")),
    `${theme.fg("muted", "profile")} ${theme.fg("accent", profile)}  ${theme.fg("muted", "chip")} ${theme.fg("accent", dashboard.context.chipId)}  ${theme.fg("muted", "session")} ${theme.fg("dim", session)}`,
    "",
    [
      `${theme.fg("muted", "chips")} ${theme.fg("success", String(chips.length))}`,
      `${theme.fg("muted", "open threads")} ${theme.fg(threadColor, String(dashboard.openThreads.count))}`,
      `${theme.fg("muted", "executions")} ${theme.fg("accent", `${dashboard.recentExecutions.shown}/${dashboard.recentExecutions.count}`)}`,
      `${theme.fg("muted", "failed tasks")} ${theme.fg(failedColor, `${dashboard.failedTaskResults.shown}/${dashboard.failedTaskResults.count}`)}`,
    ].join("   "),
    "",
    theme.fg("borderAccent", "Open Forum threads"),
    ...(dashboard.openThreads.items.length > 0
      ? dashboard.openThreads.items.map(
          (item, index) => `  ${theme.fg("warning", formatItem(item, `thread-${index + 1}`))}`,
        )
      : [`  ${theme.fg("dim", "none")}`]),
    "",
    theme.fg("borderAccent", "Recent executions"),
    ...(dashboard.recentExecutions.items.length > 0
      ? dashboard.recentExecutions.items.map(
          (item, index) => `  ${theme.fg("muted", formatItem(item, `exec-${index + 1}`))}`,
        )
      : [`  ${theme.fg("dim", "none")}`]),
    "",
    theme.fg("borderAccent", "Failed task results"),
    ...(dashboard.failedTaskResults.items.length > 0
      ? dashboard.failedTaskResults.items.map(
          (item, index) => `  ${theme.fg("error", formatItem(item, `task-${index + 1}`))}`,
        )
      : [`  ${theme.fg("dim", "none")}`]),
  ];
}

export function dashboardComponent(dashboard: Awaited<ReturnType<typeof buildDashboard>>, theme: Theme) {
  return {
    render(width: number) {
      const border = theme.fg("borderMuted", "─".repeat(Math.max(0, Math.min(width, 80))));
      return [border, ...styledDashboardLines(dashboard, theme), border].map((line) => truncateToWidth(line, width));
    },
    invalidate() {},
  };
}
