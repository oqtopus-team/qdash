/** Read-only QDash calibration report, dashboard and triage tools. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { Text } from "@earendil-works/pi-tui";

import {
  buildCalibrationComparison,
  buildCalibrationPlan,
  buildCalibrationValidation,
  buildDashboardInsights,
  buildDegradationReport,
  buildInvestigationReport,
  buildRecentCalibrationSummary,
  buildTargetOperationsReport,
  calibrationComparisonLines,
  calibrationPlanLines,
  calibrationValidationLines,
  dashboardInsightLines,
  degradationReportLines,
  investigationLines,
  recentCalibrationSummaryComponent,
  recentCalibrationSummaryLines,
  recommendationLines,
  recommendFromCalibrationSummary,
  targetOperationsReportLines,
  type CalibrationComparison,
  type CalibrationPlan,
  type CalibrationValidation,
  type DashboardInsightsResult,
  type DegradationReport,
  type InvestigationReport,
  type RecentCalibrationSummary,
  type RecommendedNextAction,
  type TargetOperationsReport,
} from "../lib/reports/calibration-reports.js";
import { buildDashboard, dashboardComponent, dashboardLines } from "../lib/reports/dashboard.js";
import { formatItem } from "../lib/render/payload.js";
import { qdashContext } from "../lib/context/qdash-context.js";
import { ansi, boxed, textComponent } from "../lib/render/render.js";
import { toTextToolResult } from "../lib/query/results.js";
import { chipScopedParams, connectionParams } from "../lib/query/tool-params.js";
import { registerQueryTool } from "./query.js";

export function registerCalibrationReportTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  registerQueryTool(pi, {
    name: "qdash_get_provenance_stats",
    label: "QDash Provenance Stats",
    description: "Get QDash provenance statistics.",
    promptSnippet: "Get QDash provenance stats",
    action: "provenance_stats",
    parameters: Type.Object(connectionParams),
  });

  pi.registerTool({
    name: "qdash_degradation_report",
    label: "QDash Degradation Report",
    description:
      "Show read-only provenance degradation trends, recent parameter changes, execution lock state, and optional downstream recalibration recommendations.",
    promptSnippet: "Inspect QDash degradation trends and recalibration impact before changing parameters",
    promptGuidelines: [
      "Use qdash_degradation_report before planning calibration changes or when investigating drift.",
      "The execution lock is a safety signal, not permission to bypass confirmation or start work.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      withinHours: Type.Optional(Type.Number()),
      minStreak: Type.Optional(Type.Number()),
      limit: Type.Optional(Type.Number()),
      entityId: Type.Optional(
        Type.String({ description: "Optional provenance entity ID for downstream recalibration recommendations." }),
      ),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        withinHours?: number;
        minStreak?: number;
        limit?: number;
        entityId?: string;
        color?: boolean;
      },
    ) {
      const report = await buildDegradationReport(params);
      return toTextToolResult(degradationReportLines(report, params.color).join("\\n"), report, {
        tool: "qdash_degradation_report",
        webBaseUrl: report.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const report = (result.details as { data?: DegradationReport } | undefined)?.data;
      return report
        ? textComponent(degradationReportLines(report).join("\\n").split("\\n"), theme)
        : textComponent(["No degradation report"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_validate_calibration",
    label: "QDash Validate Calibration",
    description:
      "Validate a calibration task result with explicit gates for status and figures. Read-only; does not commit or apply candidates.",
    promptSnippet: "Validate a QDash calibration result before continuing or committing parameters",
    promptGuidelines: [
      "Use qdash_validate_calibration after an operational task completes or fails.",
      "A passed validation is not approval to commit or apply parameters; require explicit confirmation for those writes.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      taskId: Type.String(),
      beforeExecutionId: Type.Optional(
        Type.String({ description: "Optional earlier execution ID to compare against the task's execution." }),
      ),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        taskId: string;
        beforeExecutionId?: string;
        color?: boolean;
      },
    ) {
      const validation = await buildCalibrationValidation(params);
      return toTextToolResult(calibrationValidationLines(validation, params.color).join("\\n"), validation, {
        tool: "qdash_validate_calibration",
        webBaseUrl: validation.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const validation = (result.details as { data?: CalibrationValidation } | undefined)?.data;
      return validation
        ? textComponent(calibrationValidationLines(validation).join("\\n").split("\\n"), theme)
        : textComponent(["No calibration validation"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_plan_calibration",
    label: "QDash Plan Calibration",
    description:
      "Create a read-only dry-run calibration plan for one qubit or coupling. It never executes tasks or changes parameters.",
    promptSnippet: "Plan a safe QDash calibration workflow without executing it",
    promptGuidelines: [
      "Use qdash_plan_calibration after inspecting a target and before any operational calibration action.",
      "Present the plan and require explicit confirmation for each write or task-execution step.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String()),
      couplingId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        qid?: string;
        couplingId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const report = await buildTargetOperationsReport(params);
      const plan = buildCalibrationPlan(report);
      return toTextToolResult(calibrationPlanLines(plan, params.color).join("\\n"), plan, {
        tool: "qdash_plan_calibration",
      });
    },
    renderResult(result, _options, theme) {
      const plan = (result.details as { data?: CalibrationPlan } | undefined)?.data;
      return plan
        ? textComponent(calibrationPlanLines(plan).join("\\n").split("\\n"), theme)
        : textComponent(["No calibration plan"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_target_report",
    label: "QDash Target Report",
    description:
      "Build a read-only operational report for one qubit or coupling, correlating recent results, failures, Forum context, and a safe next-action recommendation.",
    promptSnippet: "Inspect one QDash qubit or coupling as an operational incident report",
    promptGuidelines: [
      "Use qdash_target_report before calibration changes when a specific qubit or coupling is under investigation.",
      "This is read-only; do not treat the recommendation as approval to execute or commit a calibration action.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String({ description: "Qubit ID. Defaults to the selected QDash target." })),
      couplingId: Type.Optional(Type.String({ description: "Coupling ID. Defaults to the selected QDash target." })),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number({ description: "Lookback window. Defaults to 168 hours." })),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        qid?: string;
        couplingId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const report = await buildTargetOperationsReport(params);
      return toTextToolResult(targetOperationsReportLines(report, params.color).join("\\n"), report, {
        tool: "qdash_target_report",
        webBaseUrl: report.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const report = (result.details as { data?: TargetOperationsReport } | undefined)?.data;
      return report
        ? textComponent(targetOperationsReportLines(report).join("\\n").split("\\n"), theme)
        : textComponent(["No target report"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_dashboard",
    label: "QDash Dashboard",
    description:
      "Build a compact read-only QDash status summary (chips, open Forum threads, recent executions, failed task results) for the current profile/chip context. It does not read or change custom dashboards; those are qdash_query dashboards/dashboard and qdash_save_dashboard.",
    promptSnippet:
      "Show QDash harness dashboard: chips, open Forum threads, recent executions, failed task results, and provenance stats",
    promptGuidelines: [
      "Use qdash_dashboard when the user asks for a QDash status overview or triage summary. It is not a custom dashboard: to build, change or save a dashboard of panels, follow the qdash-metric-scripts skill.",
      "Summarize dashboard data instead of dumping large raw payloads.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      ...chipScopedParams,
      limit: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        limit?: number;
        color?: boolean;
      },
    ) {
      const dashboard = await buildDashboard(params);
      return toTextToolResult(dashboardLines(dashboard, params.color).join("\n"), dashboard, {
        tool: "qdash_dashboard",
        lines: dashboardLines(dashboard),
      });
    },
    renderCall(args, theme) {
      const profile = args.profile ?? qdashContext().profile ?? "context";
      return new Text(theme.fg("toolTitle", theme.bold("qdash_dashboard ")) + theme.fg("muted", profile), 0, 0);
    },
    renderResult(result, _options, theme) {
      const details = result.details as { data?: Awaited<ReturnType<typeof buildDashboard>> } | undefined;
      if (details?.data) return dashboardComponent(details.data, theme);
      return new Text(theme.fg("dim", "QDash dashboard unavailable"), 0, 0);
    },
  });

  pi.registerTool({
    name: "qdash_dashboard_insights",
    label: "QDash Dashboard Insights",
    description:
      "Correlate dashboard metrics, open Forum posts, and failed tasks into target-level insights with links.",
    promptSnippet: "Generate QDash target insights from dashboard metrics, forum links, notes, and failed tasks",
    promptGuidelines: [
      "Use qdash_dashboard_insights when the user asks for insights across dashboard metrics, target summaries, Forum posts, or anomalous targets.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const result = await buildDashboardInsights(params);
      return toTextToolResult(dashboardInsightLines(result, params.color).join("\n"), result, {
        tool: "qdash_dashboard_insights",
        webBaseUrl: result.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const data = (result.details as { data?: DashboardInsightsResult } | undefined)?.data;
      return data
        ? textComponent(dashboardInsightLines(data).join("\n").split("\n"), theme)
        : textComponent(["No dashboard insights"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_compare_calibration",
    label: "QDash Compare Calibration",
    description: "Compare repeated calibration results for one qubit or coupling without changing parameters.",
    promptSnippet: "Compare the latest QDash calibration with the previous one",
    promptGuidelines: [
      "Use qdash_compare_calibration when the user asks what changed between recent calibration experiments.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String()),
      couplingId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        qid?: string;
        couplingId?: string;
        limit?: number;
        color?: boolean;
      },
    ) {
      const comparison = await buildCalibrationComparison(params);
      return toTextToolResult(calibrationComparisonLines(comparison, params.color).join("\\n"), comparison, {
        tool: "qdash_compare_calibration",
        webBaseUrl: comparison.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const comparison = (result.details as { data?: CalibrationComparison } | undefined)?.data;
      return comparison
        ? textComponent(calibrationComparisonLines(comparison).join("\\n").split("\\n"), theme)
        : textComponent(["No calibration comparison"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_investigate",
    label: "QDash Investigate",
    description:
      "Run a read-only natural-language-friendly QDash investigation combining recent calibration results, target history, failures, Forum context, and safe recommendations.",
    promptSnippet:
      "Investigate a QDash target or recent calibration by correlating results, figures, and Forum context",
    promptGuidelines: [
      "Use qdash_investigate when the user asks to investigate, compare, or understand a QDash target or recent calibration in natural language.",
      "This tool is read-only; do not execute tasks or change parameters based on its recommendation without explicit confirmation.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String()),
      couplingId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        qid?: string;
        couplingId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const report = await buildInvestigationReport(params);
      return toTextToolResult(investigationLines(report, params.color).join("\\n"), report, {
        tool: "qdash_investigate",
        webBaseUrl: report.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const report = (result.details as { data?: InvestigationReport } | undefined)?.data;
      return report
        ? textComponent(investigationLines(report).join("\\n").split("\\n"), theme)
        : textComponent(["No QDash investigation"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_recent_calibration_summary",
    label: "QDash Recent Calibration Summary",
    description: "Summarize recent calibration task outcomes with QDash Web UI links.",
    promptSnippet: "Summarize recent QDash calibration results and return task/execution URLs",
    promptGuidelines: [
      "Use qdash_recent_calibration_summary when the user asks for recent calibration results, what happened, or quick links to details.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const summary = await buildRecentCalibrationSummary(params);
      return toTextToolResult(recentCalibrationSummaryLines(summary, params.color).join("\n"), summary, {
        tool: "qdash_recent_calibration_summary",
        webBaseUrl: summary.context.webBaseUrl,
      });
    },
    renderResult(result, _options, theme) {
      const summary = (result.details as { data?: RecentCalibrationSummary } | undefined)?.data;
      return summary
        ? recentCalibrationSummaryComponent(summary, theme)
        : textComponent(["No calibration summary"], theme);
    },
  });

  pi.registerTool({
    name: "qdash_recommend_next_action",
    label: "QDash Recommend Next Action",
    description: "Recommend the next safe calibration action from recent task outcomes and current target context.",
    promptSnippet: "Recommend the next QDash calibration action",
    promptGuidelines: [
      "Use qdash_recommend_next_action before continuing autonomous calibration after a failed or completed calibration task.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      qid: Type.Optional(Type.String()),
      couplingId: Type.Optional(Type.String()),
      limit: Type.Optional(Type.Number()),
      withinHours: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        qid?: string;
        couplingId?: string;
        limit?: number;
        withinHours?: number;
        color?: boolean;
      },
    ) {
      const summary = await buildRecentCalibrationSummary(params);
      const target = params.qid ?? qdashContext().qid ?? params.couplingId ?? qdashContext().couplingId;
      const recommendations = recommendFromCalibrationSummary(summary, target);
      return toTextToolResult(
        recommendationLines(recommendations, params.color).join("\n"),
        { recommendations, summary },
        { tool: "qdash_recommend_next_action", webBaseUrl: summary.context.webBaseUrl },
      );
    },
    renderResult(result, _options, theme) {
      const recommendations =
        (result.details as { data?: { recommendations?: RecommendedNextAction[] } } | undefined)?.data
          ?.recommendations ?? [];
      return textComponent(recommendationLines(recommendations).join("\n").split("\n"), theme);
    },
  });

  pi.registerTool({
    name: "qdash_triage_overview",
    label: "QDash Triage Overview",
    description:
      "Create a read-only triage overview from open Forum threads and failed task results for the current QDash context.",
    promptSnippet: "Summarize QDash open Forum threads and failed task results for triage",
    promptGuidelines: ["Use qdash_triage_overview when the user asks what to investigate next in QDash."],
    parameters: Type.Object({
      ...connectionParams,
      ...chipScopedParams,
      limit: Type.Optional(Type.Number()),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        limit?: number;
        color?: boolean;
      },
    ) {
      const dashboard = await buildDashboard(params);
      const triage = {
        context: dashboard.context,
        openThreads: dashboard.openThreads,
        failedTaskResults: dashboard.failedTaskResults,
        suggestedFocus: [
          dashboard.failedTaskResults.count > 0 ? "Review failed task results first." : undefined,
          dashboard.openThreads.count > 0
            ? "Review open Forum threads and correlate with recent executions."
            : undefined,
        ].filter(Boolean),
      };
      const accent = (text: string) => (params.color ? ansi("1;36", text) : text);
      const dim = (text: string) => (params.color ? ansi("2", text) : text);
      const success = (text: string) => (params.color ? ansi("32", text) : text);
      const error = (text: string) => (params.color ? ansi("31", text) : text);
      const lines = boxed(
        "QDash Triage",
        [
          `open threads ${triage.openThreads.count > 0 ? ansi("33", String(triage.openThreads.count)) : success(String(triage.openThreads.count))}`,
          `failed tasks ${triage.failedTaskResults.count > 0 ? error(`${triage.failedTaskResults.shown}/${triage.failedTaskResults.count}`) : success(`${triage.failedTaskResults.shown}/${triage.failedTaskResults.count}`)}`,
          "",
          accent("Suggested focus"),
          ...(triage.suggestedFocus.length > 0
            ? triage.suggestedFocus.map((item) => `  - ${params.color ? ansi("33", item ?? "") : item}`)
            : [`  ${dim("none")}`]),
          "",
          accent("Failed task results"),
          ...(dashboard.failedTaskResults.items.length > 0
            ? dashboard.failedTaskResults.items.map(
                (item, index) =>
                  `  ${params.color ? error(formatItem(item, `task-${index + 1}`)) : formatItem(item, `task-${index + 1}`)}`,
              )
            : [`  ${dim("none")}`]),
        ],
        params.color,
      );
      return toTextToolResult(lines.join("\n"), triage, { tool: "qdash_triage_overview" });
    },
    renderResult(result, _options, theme) {
      const data = (
        result.details as
          | {
              data?: {
                openThreads?: { count?: number };
                failedTaskResults?: { count?: number };
                suggestedFocus?: string[];
              };
            }
          | undefined
      )?.data;
      if (!data) return new Text(theme.fg("dim", "QDash triage unavailable"), 0, 0);
      const lines = [
        theme.fg("accent", theme.bold("QDash Triage")),
        `${theme.fg("muted", "open threads")} ${theme.fg((data.openThreads?.count ?? 0) > 0 ? "warning" : "success", String(data.openThreads?.count ?? 0))}`,
        `${theme.fg("muted", "failed tasks")} ${theme.fg((data.failedTaskResults?.count ?? 0) > 0 ? "error" : "success", String(data.failedTaskResults?.count ?? 0))}`,
        "",
        theme.fg("borderAccent", "Suggested focus"),
        ...(data.suggestedFocus?.length
          ? data.suggestedFocus.map((item) => `  ${theme.fg("warning", item)}`)
          : [`  ${theme.fg("dim", "none")}`]),
      ];
      return new Text(lines.join("\n"), 0, 0);
    },
  });
}
