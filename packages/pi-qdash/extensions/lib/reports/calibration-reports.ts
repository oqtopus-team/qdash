/**
 * Read-only calibration reports: recent outcomes, comparisons, target reports,
 * dry-run plans, degradation, validation, recommendations and dashboard insights.
 */

import type { Theme } from "@earendil-works/pi-coding-agent";
import { truncateToWidth } from "@earendil-works/pi-tui";
import type { TaskResultComparison } from "@oqtopus-team/qdash-sdk";

import type {
  ExecutionComparisonResponse,
  QDashConnection,
  TaskResultResponse,
} from "../connection/qdash-connection.js";
import { applyQDashContext, qdashContext } from "../context/qdash-context.js";
import { defaultChipId, makeClient } from "../connection/qdash-client.js";
import { taskFigurePaths } from "../figures/figures.js";
import { forumPostTitle, forumPostsFromPayload } from "../forum/forum-render.js";
import { qdashObjectLinks, qdashWebBaseUrl } from "../render/links.js";
import { arrayFromPayload, firstString, shortId, statusIcon } from "../render/payload.js";
import { TASK_RESULTS_PAGE_LIMIT } from "../query/query-contracts.js";
import { ansi, boxed, formatNumber } from "../render/render.js";
import { sdkSession } from "../connection/sdk-session.js";

export type RecentCalibrationSummary = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  items: Record<string, unknown>[];
  groups: Array<{
    target: string;
    status: string;
    summary: string;
    latest: Record<string, unknown>;
    links: Record<string, string>;
  }>;
};

function calibrationTarget(item: Record<string, unknown>): string {
  const qid = firstString(item, ["qid"]);
  if (qid) return `q${qid}`;
  const coupling = firstString(item, ["coupling_id", "couplingId"]);
  if (coupling) return `c${coupling}`;
  return "global";
}

function calibrationSummaryForTarget(items: Record<string, unknown>[]): {
  status: string;
  summary: string;
  latest: Record<string, unknown>;
} {
  const latest = items[0] ?? {};
  const latestTask = firstString(latest, ["task_name", "name"]) ?? "task";
  const latestStatus = firstString(latest, ["status"]) ?? "unknown";
  const latestMessage = firstString(latest, ["message"]);
  const hadFailedRabi = items.some(
    (item) => firstString(item, ["task_name", "name"]) === "CheckRabi" && firstString(item, ["status"]) === "failed",
  );
  const hasConfigure = items.some(
    (item) => firstString(item, ["task_name", "name"]) === "Configure" && firstString(item, ["status"]) === "completed",
  );
  const latestIsSuccessfulRabi = latestTask === "CheckRabi" && latestStatus === "completed";
  if (latestIsSuccessfulRabi && (hadFailedRabi || hasConfigure)) {
    return { status: "recovered", summary: "CheckRabi completed after recovery sequence", latest };
  }
  if (latestStatus === "failed" && ["CheckChevron", "CheckQubitSpectroscopy"].includes(latestTask)) {
    return {
      status: "blocked",
      summary: latestMessage ?? `${latestTask} failed; stop and review figures/settings`,
      latest,
    };
  }
  if (latestStatus === "failed") return { status: "failed", summary: latestMessage ?? `${latestTask} failed`, latest };
  if (latestStatus === "completed") return { status: "ok", summary: `${latestTask} completed`, latest };
  return { status: latestStatus, summary: `${latestTask} ${latestStatus}`, latest };
}

export async function buildRecentCalibrationSummary(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  limit?: number;
  withinHours?: number;
}): Promise<RecentCalibrationSummary> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const end = new Date();
  const start = new Date(end.getTime() - (params.withinHours ?? 24) * 3600_000);
  const payload = await client.listTaskResults({
    chipId,
    startFrom: start.toISOString(),
    startTo: end.toISOString(),
    limit: params.limit ?? 30,
  });
  const items = arrayFromPayload(payload).filter(
    (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
  );
  const byTarget = new Map<string, Record<string, unknown>[]>();
  for (const item of items) {
    const target = calibrationTarget(item);
    byTarget.set(target, [...(byTarget.get(target) ?? []), item]);
  }
  const groups = [...byTarget.entries()].map(([target, targetItems]) => {
    const result = calibrationSummaryForTarget(targetItems);
    return { target, ...result, links: qdashObjectLinks(client, result.latest) };
  });
  return {
    context: { profile: params.profile ?? qdashContext().profile, chipId, webBaseUrl: qdashWebBaseUrl(client) },
    items,
    groups,
  };
}

export function recentCalibrationSummaryLines(summary: RecentCalibrationSummary, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const statusMark = (status: string) =>
    status === "recovered" || status === "ok" ? "✓" : status === "blocked" || status === "failed" ? "✗" : "•";
  const body = [
    `${muted("profile")} ${accent(summary.context.profile ?? "env/default")}  ${muted("chip")} ${accent(summary.context.chipId)}`,
    `${muted("url")} ${summary.context.webBaseUrl}`,
    "",
    ...(summary.groups.length > 0
      ? summary.groups.map((group) => {
          const task = firstString(group.latest, ["task_name", "name"]);
          const exec = firstString(group.latest, ["execution_id"]);
          const taskUrl = group.links.task_result;
          const execUrl = group.links.execution;
          return [
            `${statusMark(group.status)} ${accent(group.target)} ${muted(`[${group.status}]`)} ${task ? `${task}: ` : ""}${group.summary}`,
            taskUrl ? `    ${muted("task")} ${taskUrl}` : undefined,
            execUrl ? `    ${muted("exec")} ${execUrl}` : exec ? `    ${muted("exec")} ${exec}` : undefined,
          ]
            .filter(Boolean)
            .join("\n");
        })
      : [muted("no recent calibration task results")]),
  ];
  return boxed(
    "QDash Recent Calibration",
    body.flatMap((line) => line.split("\n")),
    color,
  );
}

export function recentCalibrationSummaryComponent(summary: RecentCalibrationSummary, _theme: Theme) {
  return {
    render(width: number) {
      return recentCalibrationSummaryLines(summary).map((line) => truncateToWidth(line, width));
    },
    invalidate() {},
  };
}

export type CalibrationComparison = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  target: { kind: "qubit" | "coupling"; id: string; label: string };
  /** List rows read, and how many matched in total. */
  rows: { read: number; total: number };
} & Pick<TaskResultComparison, "compared" | "insufficient">;

export async function buildCalibrationComparison(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  qid?: string;
  couplingId?: string;
  limit?: number;
  withinHours?: number;
}): Promise<CalibrationComparison> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const qid = params.qid ?? (params.couplingId ? undefined : qdashContext().qid);
  const couplingId = params.couplingId ?? (params.qid ? undefined : qdashContext().couplingId);
  if (!qid && !couplingId) throw new Error("qid or couplingId is required");
  const kind = qid ? "qubit" : "coupling";
  const id = (qid ?? couplingId) as string;
  const limit = Math.max(2, Math.min(TASK_RESULTS_PAGE_LIMIT, Math.trunc(params.limit ?? 20)));
  // The SDK selects, reads and compares the results; this tool adapts arguments and presents them.
  const { rows, compared, insufficient } = await sdkSession(client).taskResults.compareLatest({
    chipId,
    qid: id,
    limit,
  });
  return {
    context: { profile: params.profile ?? qdashContext().profile, chipId, webBaseUrl: qdashWebBaseUrl(client) },
    target: { kind, id, label: kind === "qubit" ? `q${id}` : `c${id}` },
    rows,
    compared,
    insufficient,
  };
}

export function calibrationComparisonLines(comparison: CalibrationComparison, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const lines = [
    `profile ${comparison.context.profile ?? "env/default"}  chip ${comparison.context.chipId}`,
    `target ${comparison.target.label}`,
    "",
  ];
  if (comparison.compared.length === 0)
    lines.push(
      muted(
        `Not enough repeated task results to compare among the ${comparison.rows.read} newest of ${comparison.rows.total}.`,
      ),
    );
  for (const item of comparison.compared) {
    lines.push(accent(item.task));
    lines.push(`  before ${shortId(item.before.task_id, 18)}  after ${shortId(item.after.task_id, 18)}`);
    if (item.status !== "compared" || !item.changes) {
      lines.push(`  comparison unavailable: ${item.error ?? "the results could not be read"}`);
      continue;
    }
    const changes = Object.entries(item.changes);
    if (changes.length === 0) lines.push(`  ${muted("no output-parameter changes")}`);
    else
      for (const [name, change] of changes)
        lines.push(`  ${name}: ${JSON.stringify(change.before)} → ${JSON.stringify(change.after)}`);
  }
  if (comparison.insufficient.length > 0) {
    lines.push(muted(`single result, not compared: ${comparison.insufficient.map((entry) => entry.task).join(", ")}`));
  }
  return boxed("QDash Calibration Comparison", lines, color);
}

export type InvestigationReport = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  recent: RecentCalibrationSummary;
  target?: TargetOperationsReport;
  insights?: DashboardInsightsResult;
};

export async function buildInvestigationReport(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  qid?: string;
  couplingId?: string;
  limit?: number;
  withinHours?: number;
}): Promise<InvestigationReport> {
  params = applyQDashContext(params);
  const recent = await buildRecentCalibrationSummary(params);
  const qid = params.qid ?? qdashContext().qid;
  const couplingId = params.couplingId ?? qdashContext().couplingId;
  if (qid || couplingId) {
    const target = await buildTargetOperationsReport({ ...params, qid, couplingId });
    return { context: recent.context, recent, target };
  }
  const insights = await buildDashboardInsights(params);
  return { context: recent.context, recent, insights };
}

export function investigationLines(report: InvestigationReport, color = false): string[] {
  const sections = boxed(
    "QDash Investigation",
    [
      `profile ${report.context.profile ?? "env/default"}  chip ${report.context.chipId}`,
      "",
      "Recent calibration",
      ...recentCalibrationSummaryLines(report.recent, color).slice(2, -1),
      ...(report.target ? ["", ...targetOperationsReportLines(report.target, color).slice(2, -1)] : []),
      ...(report.insights ? ["", ...dashboardInsightLines(report.insights, color).slice(2, -1)] : []),
      "",
      "read-only investigation; no task execution or parameter changes",
    ],
    color,
  );
  return sections;
}

export type TargetOperationsReport = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  target: { kind: "qubit" | "coupling"; id: string; label: string };
  latestTarget: unknown;
  recentResults: Record<string, unknown>[];
  failures: Record<string, unknown>[];
  forumPosts: Record<string, unknown>[];
  recommendation: RecommendedNextAction | null;
};

export type RecommendedNextAction = {
  target: string;
  recommendation: string;
  reason: string;
  status: string;
  links: Record<string, string>;
  latest?: Record<string, unknown>;
};

export function recommendFromCalibrationSummary(
  summary: RecentCalibrationSummary,
  requestedTarget?: string,
): RecommendedNextAction[] {
  const groups = requestedTarget
    ? summary.groups.filter(
        (group) =>
          group.target === requestedTarget ||
          group.target === `q${requestedTarget}` ||
          group.target === `c${requestedTarget}`,
      )
    : summary.groups;
  return groups.map((group) => {
    const task = firstString(group.latest, ["task_name", "name"]);
    const message = firstString(group.latest, ["message"]) ?? group.summary;
    if (group.status === "recovered") {
      return {
        target: group.target,
        status: "done",
        recommendation:
          "Inspect candidates; commit/apply only after explicit confirmation if this result should become authoritative.",
        reason: group.summary,
        links: group.links,
        latest: group.latest,
      };
    }
    if (task === "CheckRabi" && group.status === "failed" && /non-finite|nan|R²|R2/i.test(message)) {
      return {
        target: group.target,
        status: "next",
        recommendation: "Run CheckChevron. If it succeeds, run Configure, then validate with CheckRabi.",
        reason: message,
        links: group.links,
        latest: group.latest,
      };
    }
    if (task === "CheckChevron" && group.status === "blocked") {
      return {
        target: group.target,
        status: "stop",
        recommendation:
          "Stop automatic recovery; inspect figures and run/inspect CheckQubitSpectroscopy before Configure or Rabi retry.",
        reason: message,
        links: group.links,
        latest: group.latest,
      };
    }
    if (task === "CheckQubitSpectroscopy" && group.status === "blocked") {
      return {
        target: group.target,
        status: "human",
        recommendation:
          "Request human review; frequency detection is outside operating range and candidates are unsafe.",
        reason: message,
        links: group.links,
        latest: group.latest,
      };
    }
    if (group.status === "blocked" || group.status === "failed") {
      return {
        target: group.target,
        status: "review",
        recommendation: "Inspect task figures and recent history before another operational action.",
        reason: message,
        links: group.links,
        latest: group.latest,
      };
    }
    return {
      target: group.target,
      status: "ok",
      recommendation: "No immediate recovery action suggested.",
      reason: group.summary,
      links: group.links,
      latest: group.latest,
    };
  });
}

export async function buildTargetOperationsReport(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  qid?: string;
  couplingId?: string;
  limit?: number;
  withinHours?: number;
}): Promise<TargetOperationsReport> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const qid = params.qid ?? (params.couplingId ? undefined : qdashContext().qid);
  const couplingId = params.couplingId ?? (params.qid ? undefined : qdashContext().couplingId);
  if (!qid && !couplingId) throw new Error("qid or couplingId is required");
  const kind = qid ? "qubit" : "coupling";
  const id = qid ?? (couplingId as string);
  const label = kind === "qubit" ? `q${id}` : `c${id}`;
  const end = new Date();
  const start = new Date(end.getTime() - (params.withinHours ?? 168) * 3600_000);
  const limit = Math.max(1, Math.min(100, params.limit ?? 10));
  const [latestTarget, results, forumPosts] = await Promise.all([
    kind === "qubit" ? client.getChipQubit(chipId, id) : client.getChipCoupling(chipId, id),
    client.listTaskResults({ chipId, qid: id, startFrom: start.toISOString(), startTo: end.toISOString(), limit }),
    client.listForumPosts({ chipId, status: "open", targetType: kind, targetId: id, limit }),
  ]);
  const recentResults = arrayFromPayload(results).filter(
    (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
  );
  const summary: RecentCalibrationSummary = {
    context: { profile: params.profile ?? qdashContext().profile, chipId, webBaseUrl: qdashWebBaseUrl(client) },
    items: recentResults,
    groups: [],
  };
  const groups = new Map<string, Record<string, unknown>[]>();
  groups.set(label, recentResults);
  summary.groups = [...groups.entries()].map(([target, items]) => ({
    target,
    ...calibrationSummaryForTarget(items),
    links: qdashObjectLinks(client, items[0] ?? {}),
  }));
  const recommendation = recommendFromCalibrationSummary(summary, label)[0] ?? null;
  return {
    context: summary.context,
    target: { kind, id, label },
    latestTarget,
    recentResults,
    failures: recentResults.filter((item) => firstString(item, ["status"])?.toLowerCase() === "failed"),
    forumPosts: forumPostsFromPayload(forumPosts),
    recommendation,
  };
}

export function targetOperationsReportLines(report: TargetOperationsReport, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const warn = (text: string) => (color ? ansi("33", text) : text);
  const error = (text: string) => (color ? ansi("31", text) : text);
  const resultLine = (item: Record<string, unknown>) => {
    const task = firstString(item, ["task_name", "name"]) ?? "task";
    const status = firstString(item, ["status"]) ?? "unknown";
    const id = firstString(item, ["task_id", "taskId"]) ?? "";
    return `${statusIcon(status)} ${task} [${status}]${id ? ` ${shortId(id, 16)}` : ""}`;
  };
  return boxed(
    `QDash Target Report ${report.target.label}`,
    [
      `${muted("profile")} ${accent(report.context.profile ?? "env/default")}  ${muted("chip")} ${accent(report.context.chipId)}`,
      `${muted("results")} ${report.recentResults.length}  ${muted("failures")} ${report.failures.length ? error(String(report.failures.length)) : "0"}  ${muted("forum")} ${report.forumPosts.length ? warn(String(report.forumPosts.length)) : "0"}`,
      "",
      accent("Recent results"),
      ...(report.recentResults.length ? report.recentResults.slice(0, 10).map(resultLine) : [`  ${muted("none")}`]),
      "",
      accent("Recommendation"),
      ...(report.recommendation
        ? [`  ${report.recommendation.recommendation}`, `  ${muted("reason")} ${report.recommendation.reason}`]
        : [`  ${muted("no immediate action suggested")}`]),
    ],
    color,
  );
}

export type CalibrationPlanStep = {
  order: number;
  action: string;
  mode: "inspect" | "diagnostic" | "validate" | "stop";
  requiresConfirmation: boolean;
  reason: string;
};

export type CalibrationPlan = {
  context: TargetOperationsReport["context"];
  target: TargetOperationsReport["target"];
  basis: string;
  steps: CalibrationPlanStep[];
  safety: string[];
};

export function buildCalibrationPlan(report: TargetOperationsReport): CalibrationPlan {
  const latest = report.recentResults[0] ?? {};
  const task = firstString(latest, ["task_name", "name"]) ?? "";
  const message = firstString(latest, ["message"]) ?? "";
  const failed = report.failures.length > 0;
  const steps: CalibrationPlanStep[] = [
    {
      order: 1,
      action: `Inspect ${report.target.label} report, figures, history, and forum context`,
      mode: "inspect",
      requiresConfirmation: false,
      reason: "Establish evidence before any operational action.",
    },
  ];

  if (report.target.kind === "qubit" && task === "CheckRabi" && failed && /non-finite|nan|r²|r2/i.test(message)) {
    steps.push(
      {
        order: 2,
        action: "CheckChevron",
        mode: "diagnostic",
        requiresConfirmation: true,
        reason: "Recover a non-finite Rabi fit using a same-target diagnostic.",
      },
      {
        order: 3,
        action: "Configure",
        mode: "validate",
        requiresConfirmation: true,
        reason: "Only if CheckChevron succeeds with plausible estimates.",
      },
      {
        order: 4,
        action: "CheckRabi",
        mode: "validate",
        requiresConfirmation: true,
        reason: "Validate the Chevron-derived operating point without committing candidates.",
      },
    );
  } else if (
    report.target.kind === "coupling" &&
    failed &&
    /randomized|bell|zx90|cross.?resonance/i.test(`${task} ${message}`)
  ) {
    for (const [index, action] of [
      "CheckCrossResonance",
      "CreateZX90",
      "CheckZX90",
      "CheckBellState",
      "CheckBellStateTomography",
      "ZX90InterleavedRandomizedBenchmarking",
    ].entries()) {
      steps.push({
        order: index + 2,
        action,
        mode: index === 0 ? "diagnostic" : "validate",
        requiresConfirmation: true,
        reason: "Walk back through two-qubit prerequisites before RB validation.",
      });
    }
  } else if (report.recommendation?.status === "stop" || report.recommendation?.status === "human") {
    steps.push({
      order: 2,
      action: "Request human review",
      mode: "stop",
      requiresConfirmation: false,
      reason: report.recommendation.reason,
    });
  } else {
    steps.push({
      order: 2,
      action: "Run the task recommended by the target report",
      mode: "validate",
      requiresConfirmation: true,
      reason: report.recommendation?.reason ?? "No automatic recovery recipe matched; review the evidence first.",
    });
  }

  return {
    context: report.context,
    target: report.target,
    basis: failed
      ? `Latest failure: ${task || "unknown task"}${message ? ` — ${message}` : ""}`
      : "No recent failed result matched a recovery recipe.",
    steps,
    safety: [
      "This is a dry-run plan; no task is executed and no parameter is changed.",
      "Confirm each operational step separately.",
      "Do not commit or apply candidates until a validation task succeeds and the user explicitly approves it.",
    ],
  };
}

export function calibrationPlanLines(plan: CalibrationPlan, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const mark = (mode: CalibrationPlanStep["mode"]) =>
    mode === "stop" ? "✗" : mode === "inspect" ? "·" : mode === "diagnostic" ? "→" : "✓";
  return boxed(
    `QDash Dry-run Plan ${plan.target.label}`,
    [
      `${muted("profile")} ${accent(plan.context.profile ?? "env/default")}  ${muted("chip")} ${accent(plan.context.chipId)}`,
      `${muted("basis")} ${plan.basis}`,
      "",
      ...plan.steps.map(
        (step) =>
          `${mark(step.mode)} ${step.order}. ${step.action} [${step.mode}]${step.requiresConfirmation ? " [confirmation]" : ""}\n    ${muted(step.reason)}`,
      ),
      "",
      accent("Safety gates"),
      ...plan.safety.map((item) => `  - ${item}`),
    ],
    color,
  );
}

export type DegradationReport = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  lock: unknown;
  changes: unknown;
  trends: unknown;
  recommendations?: unknown;
};

export async function buildDegradationReport(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  withinHours?: number;
  minStreak?: number;
  limit?: number;
  entityId?: string;
}): Promise<DegradationReport> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const [lock, changes, trends, recommendations] = await Promise.all([
    client.getExecutionLockStatus(),
    client.getRecentChanges({ withinHours: params.withinHours ?? 24, limit: params.limit ?? 20 }),
    client.getDegradationTrends({ minStreak: params.minStreak ?? 3, limit: params.limit ?? 20 }),
    params.entityId ? client.getRecalibrationRecommendations(params.entityId) : Promise.resolve(undefined),
  ]);
  return {
    context: { profile: params.profile ?? qdashContext().profile, chipId, webBaseUrl: qdashWebBaseUrl(client) },
    lock,
    changes,
    trends,
    recommendations,
  };
}

export function degradationReportLines(report: DegradationReport, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const objectArray = (value: unknown, keys: string[]): Record<string, unknown>[] => {
    const payload = value && typeof value === "object" ? (value as Record<string, unknown>) : {};
    for (const key of keys)
      if (Array.isArray(payload[key]))
        return payload[key].filter(
          (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
        );
    return [];
  };
  const changes = objectArray(report.changes, ["changes", "items"]);
  const trends = objectArray(report.trends, ["trends", "items"]);
  const recommendations = objectArray(report.recommendations, ["recommended_tasks", "tasks"]);
  const locked = Boolean(
    report.lock && typeof report.lock === "object" && (report.lock as Record<string, unknown>).lock,
  );
  return boxed(
    "QDash Degradation Report",
    [
      `${muted("profile")} ${accent(report.context.profile ?? "env/default")}  ${muted("chip")} ${accent(report.context.chipId)}  ${muted("execution lock")} ${locked ? "LOCKED" : "available"}`,
      `${muted("recent changes")} ${changes.length}  ${muted("degradation trends")} ${trends.length}${report.recommendations ? `  ${muted("recommendations")} ${recommendations.length}` : ""}`,
      "",
      accent("Degradation trends"),
      ...(trends.length
        ? trends
            .slice(0, 10)
            .map(
              (item) =>
                `! ${firstString(item, ["parameter_name", "parameter", "name"]) ?? "parameter"} ${firstString(item, ["qid", "target"]) ?? ""} ${firstString(item, ["streak", "severity"]) ?? ""}`,
            )
        : [`  ${muted("none detected")}`]),
      "",
      accent("Recent changes"),
      ...(changes.length
        ? changes
            .slice(0, 10)
            .map(
              (item) =>
                `• ${firstString(item, ["parameter_name", "parameter", "name"]) ?? "parameter"} ${firstString(item, ["qid", "target"]) ?? ""} Δ${firstString(item, ["delta", "delta_percent"]) ?? "?"}`,
            )
        : [`  ${muted("none")}`]),
      ...(report.recommendations
        ? [
            "",
            accent("Recommended downstream tasks"),
            ...(recommendations.length
              ? recommendations
                  .slice(0, 8)
                  .map((item) => `→ ${firstString(item, ["task_name", "task", "name"]) ?? JSON.stringify(item)}`)
              : [`  ${muted("none")}`]),
          ]
        : []),
      "",
      `${accent("safety")} ${locked ? "An execution is active; do not start another calibration action." : "No active execution lock reported. This report is read-only."}`,
    ],
    color,
  );
}

export type CalibrationValidation = {
  context: { profile?: string; chipId?: string; webBaseUrl: string };
  taskId: string;
  task: TaskResultResponse;
  status: "passed" | "failed" | "needs_review" | "unknown";
  gates: Array<{ name: string; passed: boolean; detail: string }>;
  figurePaths: string[];
  comparison?: ExecutionComparisonResponse;
  next: string;
  links: Record<string, string>;
};

export async function buildCalibrationValidation(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  taskId: string;
  beforeExecutionId?: string;
}): Promise<CalibrationValidation> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const task = await client.getTaskResult(params.taskId);
  const status = task.status ? task.status.toLowerCase() : "unknown";
  const figurePaths = taskFigurePaths(task, 20);
  const afterExecutionId = task.execution_id;
  const comparison =
    params.beforeExecutionId && afterExecutionId
      ? await client.compareExecutions(params.beforeExecutionId, afterExecutionId).catch(() => undefined)
      : undefined;
  const changedParameters = comparison?.changed_parameters.length;
  const gates = [
    { name: "task completed", passed: ["completed", "success", "succeeded"].includes(status), detail: status },
    {
      name: "figures available",
      passed: figurePaths.length > 0,
      detail: figurePaths.length ? `${figurePaths.length} figure(s)` : "no figures attached",
    },
    ...(params.beforeExecutionId
      ? [
          {
            name: "execution comparison",
            passed: comparison !== undefined,
            detail:
              comparison === undefined ? "comparison unavailable" : `${changedParameters ?? 0} changed parameter(s)`,
          },
        ]
      : []),
  ];
  const figuresGate = gates.find((gate) => gate.name === "figures available");
  const comparisonGate = gates.find((gate) => gate.name === "execution comparison");
  const validationStatus: CalibrationValidation["status"] = !gates[0].passed
    ? "failed"
    : figuresGate?.passed === false || comparisonGate?.passed === false
      ? "needs_review"
      : "passed";
  const next =
    validationStatus === "passed"
      ? "Inspect candidates and ask for explicit confirmation before commit/apply. Preserve evidence in the target Forum thread when appropriate."
      : validationStatus === "failed"
        ? "Stop the recovery sequence; inspect the task message and figures before another operational action."
        : "Review the figures and execution comparison before treating this result as authoritative.";
  return {
    context: {
      profile: params.profile ?? qdashContext().profile,
      chipId: task.chip_id || qdashContext().chipId,
      webBaseUrl: qdashWebBaseUrl(client),
    },
    taskId: params.taskId,
    task,
    status: validationStatus,
    gates,
    figurePaths,
    comparison,
    next,
    links: qdashObjectLinks(client, { task_id: task.task_id, execution_id: task.execution_id, chip_id: task.chip_id }),
  };
}

export function calibrationValidationLines(validation: CalibrationValidation, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const statusColor = validation.status === "passed" ? "32" : validation.status === "failed" ? "31" : "33";
  const statusText = color ? ansi(statusColor, validation.status) : validation.status;
  return boxed(
    `QDash Calibration Validation ${shortId(validation.taskId, 16)}`,
    [
      `${muted("status")} ${statusText}`,
      `${muted("task")} ${validation.task.task_name || "unknown"}`,
      "",
      accent("Gates"),
      ...validation.gates.map((gate) => `${gate.passed ? "✓" : "✗"} ${gate.name}: ${gate.detail}`),
      "",
      `${accent("next")} ${validation.next}`,
      ...(validation.figurePaths.length
        ? ["", `${muted("figures")} ${validation.figurePaths.length} (use qdash_get_task_figures)`]
        : []),
      ...(validation.comparison
        ? [`${muted("comparison")} ${validation.comparison.unchanged_count} unchanged parameter(s)`]
        : []),
      ...(validation.links.task_result ? [`${muted("task url")} ${validation.links.task_result}`] : []),
    ],
    color,
  );
}

export function recommendationLines(recommendations: RecommendedNextAction[], color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const mark = (status: string) =>
    ["done", "ok"].includes(status) ? "✓" : ["stop", "human", "review"].includes(status) ? "✗" : "→";
  return boxed(
    "QDash Next Action",
    recommendations.length > 0
      ? recommendations.flatMap((item) => [
          `${mark(item.status)} ${accent(item.target)} ${muted(`[${item.status}]`)} ${item.recommendation}`,
          `    ${muted("reason")} ${item.reason}`,
          ...(item.links.task_result ? [`    ${muted("task")} ${item.links.task_result}`] : []),
          ...(item.links.execution ? [`    ${muted("exec")} ${item.links.execution}`] : []),
        ])
      : [muted("no recent calibration target found")],
    color,
  );
}

export type DashboardInsight = {
  target: string;
  severity: "critical" | "warning" | "info";
  title: string;
  evidence: string[];
  suggestion: string;
  links: Record<string, string[]>;
};

export type DashboardInsightsResult = {
  context: { profile?: string; chipId: string; webBaseUrl: string };
  insights: DashboardInsight[];
};

function targetFromText(text: string): string | undefined {
  const coupling = text.match(/Q?0*(\d{1,3})\s*[-–]\s*Q?0*(\d{1,3})/i);
  if (coupling) return `c${Number(coupling[1])}-${Number(coupling[2])}`;
  const qubit = text.match(/\bQ0*(\d{1,3})\b/i);
  return qubit ? `q${Number(qubit[1])}` : undefined;
}

function addEvidence(
  map: Map<string, DashboardInsight>,
  target: string,
  severity: DashboardInsight["severity"],
  title: string,
  evidence: string,
  suggestion: string,
  links: Record<string, string> = {},
) {
  const existing = map.get(target);
  const rank = { info: 0, warning: 1, critical: 2 } as const;
  if (!existing) {
    map.set(target, {
      target,
      severity,
      title,
      evidence: [evidence],
      suggestion,
      links: Object.fromEntries(Object.entries(links).map(([key, value]) => [key, [value]])),
    });
    return;
  }
  if (rank[severity] > rank[existing.severity]) existing.severity = severity;
  if (!existing.evidence.includes(evidence)) existing.evidence.push(evidence);
  for (const [key, value] of Object.entries(links)) existing.links[key] = [...(existing.links[key] ?? []), value];
}

function addMetricInsights(map: Map<string, DashboardInsight>, metrics: unknown, client: QDashConnection) {
  if (!metrics || typeof metrics !== "object") return;
  const qubitMetrics = (metrics as Record<string, unknown>).qubit_metrics;
  if (!qubitMetrics || typeof qubitMetrics !== "object") return;
  const metricObject = qubitMetrics as Record<string, unknown>;
  const checks: Array<{ name: string; threshold: number; direction: "below"; label: string }> = [
    { name: "t1", threshold: 5, direction: "below", label: "low T1" },
    { name: "t2_echo", threshold: 2, direction: "below", label: "low T2 echo" },
    { name: "average_readout_fidelity", threshold: 0.8, direction: "below", label: "low readout fidelity" },
    { name: "average_gate_fidelity", threshold: 0.98, direction: "below", label: "low 1Q gate fidelity" },
  ];
  for (const check of checks) {
    const values = metricObject[check.name];
    if (!values || typeof values !== "object") continue;
    for (const [qid, item] of Object.entries(values as Record<string, unknown>)) {
      if (!item || typeof item !== "object") continue;
      const value = (item as Record<string, unknown>).value;
      if (typeof value !== "number" || !Number.isFinite(value) || value >= check.threshold) continue;
      const links = qdashObjectLinks(client, item as Record<string, unknown>);
      addEvidence(
        map,
        `q${qid}`,
        check.name === "t1" || check.name === "t2_echo" ? "warning" : "info",
        `${check.label} on q${qid}`,
        `${check.name}=${formatNumber(value)} below ${check.threshold}`,
        `Inspect ${check.name} history and related failed tasks/forum notes.`,
        links,
      );
    }
  }
}

export async function buildDashboardInsights(params: {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  limit?: number;
  withinHours?: number;
}): Promise<DashboardInsightsResult> {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  const chipId = await defaultChipId(client, params.chipId);
  const limit = params.limit ?? 30;
  const end = new Date();
  const start = new Date(end.getTime() - (params.withinHours ?? 168) * 3600_000);
  const [forums, failed, metrics] = await Promise.allSettled([
    client.listForumPosts({ chipId, status: "open", limit }),
    client.listTaskResults({
      chipId,
      status: "failed",
      startFrom: start.toISOString(),
      startTo: end.toISOString(),
      limit,
    }),
    client.getChipMetrics(chipId),
  ]);
  const value = <T>(result: PromiseSettledResult<T>): T | undefined =>
    result.status === "fulfilled" ? result.value : undefined;
  const insightMap = new Map<string, DashboardInsight>();

  for (const post of forumPostsFromPayload(value(forums))) {
    const targetType = firstString(post, ["target_type"]);
    const targetId = firstString(post, ["target_id", "qid"]);
    const title = forumPostTitle(post);
    const target = targetId ? (targetType === "coupling" ? `c${targetId}` : `q${targetId}`) : targetFromText(title);
    if (!target) continue;
    const lower = title.toLowerCase();
    const severity: DashboardInsight["severity"] = /tls|死|衝突|leak|リーク|不安定|見えない/.test(lower)
      ? "warning"
      : "info";
    addEvidence(
      insightMap,
      target,
      severity,
      title,
      `forum: ${title}`,
      "Open forum context should be reviewed before calibration changes.",
      qdashObjectLinks(client, post),
    );
  }

  for (const task of arrayFromPayload(value(failed)).filter(
    (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
  )) {
    const target = calibrationTarget(task);
    const taskName = firstString(task, ["task_name", "name"]) ?? "task";
    const message = firstString(task, ["message"]) ?? "failed";
    addEvidence(
      insightMap,
      target,
      "warning",
      `${taskName} failed on ${target}`,
      `failed ${taskName}: ${message}`,
      "Inspect the failed task figures and recent history before continuing calibration.",
      qdashObjectLinks(client, task),
    );
  }

  addMetricInsights(insightMap, value(metrics), client);

  const insights = [...insightMap.values()]
    .sort((a, b) => {
      const rank = { critical: 2, warning: 1, info: 0 } as const;
      return rank[b.severity] - rank[a.severity] || b.evidence.length - a.evidence.length;
    })
    .slice(0, limit);
  return {
    context: { profile: params.profile ?? qdashContext().profile, chipId, webBaseUrl: qdashWebBaseUrl(client) },
    insights,
  };
}

export function dashboardInsightLines(result: DashboardInsightsResult, color = false): string[] {
  const accent = (text: string) => (color ? ansi("1;36", text) : text);
  const muted = (text: string) => (color ? ansi("90", text) : text);
  const sev = (severity: string) => (severity === "critical" ? "‼" : severity === "warning" ? "!" : "i");
  const body = [
    `${muted("profile")} ${accent(result.context.profile ?? "env/default")}  ${muted("chip")} ${accent(result.context.chipId)}`,
    `${muted("url")} ${result.context.webBaseUrl}`,
    "",
    ...(result.insights.length > 0
      ? result.insights.flatMap((insight) => [
          `${sev(insight.severity)} ${accent(insight.target)} ${muted(`[${insight.severity}]`)} ${insight.title}`,
          ...insight.evidence.slice(0, 4).map((line) => `    - ${line}`),
          `    ${muted("suggest")} ${insight.suggestion}`,
          ...Object.entries(insight.links).flatMap(([kind, urls]) =>
            urls.slice(0, 2).map((url) => `    ${muted(kind)} ${url}`),
          ),
        ])
      : [muted("no insights from current dashboard/forum/metrics data")]),
  ];
  return boxed("QDash Dashboard Insights", body, color);
}
