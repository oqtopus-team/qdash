/** The `/qdash-*` slash commands for the QDash context and read-only reports. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { buildCalibrationPlan, buildDegradationReport, buildTargetOperationsReport, calibrationPlanLines, degradationReportLines, targetOperationsReportLines } from "../lib/reports/calibration-reports.js";
import { configProfiles, connectionSource, selectedProfile } from "../lib/connection/connection.js";
import { resolveCooldownWiring } from "../lib/analysis/cooldown-wiring.js";
import { buildDashboard, dashboardComponent } from "../lib/reports/dashboard.js";
import { errorText } from "../lib/connection/errors.js";
import { investigationContextSummary, validateInvestigationContext, type TimeseriesInvestigationContext } from "../lib/context/investigation-context.js";
import { safeConfig } from "../lib/render/links.js";
import { applyQDashContext, contextSummary, qdashContext, setQDashContext } from "../lib/context/qdash-context.js";
import type { QDashContextSync } from "../lib/context/qdash-context-sync.js";
import { makeClient } from "../lib/connection/qdash-client.js";
import { textComponent } from "../lib/render/render.js";
import { wiringInsightLines } from "../lib/analysis/wiring-analysis.js";

export function registerQDashCommands(pi: ExtensionAPI, { persistContext, refreshContextUi }: QDashContextSync): void {
  pi.registerCommand("qdash-setup", {
    description: "Quickly configure QDash context; usage: /qdash-setup [profile] [chip_id]",
    handler: async (args, ctx) => {
      const [profileArg, chipArg] = args.trim().split(/\s+/).filter(Boolean);
      const profile = profileArg ?? qdashContext().profile ?? selectedProfile({});
      try {
        const client = await makeClient({ profile });
        const chipId = chipArg ?? qdashContext().chipId ?? await client.getDefaultChipId();
        setQDashContext({ ...qdashContext(), profile, chipId });
        persistContext();
        refreshContextUi(ctx);
        const dashboard = await buildDashboard({ profile, chipId, limit: 5 });
        ctx.ui.setWidget("qdash", (_tui, theme) => dashboardComponent(dashboard, theme));
        ctx.ui.notify(`QDash setup complete: profile ${profile}, chip ${chipId}`, "info");
      } catch (error) {
        ctx.ui.notify(`QDash setup failed: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-use-profile", {
    description: "Set the current QDash profile for this pi session",
    handler: async (args, ctx) => {
      const profile = args.trim();
      if (!profile) {
        ctx.ui.notify("Usage: /qdash-use-profile <profile>", "warning");
        return;
      }
      const client = await makeClient({ profile });
      setQDashContext({ ...qdashContext(), profile, chipId: await client.getDefaultChipId() });
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash profile set to ${profile}, chip ${qdashContext().chipId}`, "info");
    },
  });

  pi.registerCommand("qdash-use-chip", {
    description: "Set the current QDash chip ID for this pi session; omit the argument to use the default chip",
    handler: async (args, ctx) => {
      const requested = args.trim() || undefined;
      const client = await makeClient({});
      const chipId = requested ?? await client.getDefaultChipId();
      setQDashContext({ ...qdashContext(), chipId });
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash chip set to ${chipId}`, "info");
    },
  });

  pi.registerCommand("qdash-use-target", {
    description: "Set the current QDash calibration target; usage: /qdash-use-target qid <qid> | coupling <coupling_id>",
    handler: async (args, ctx) => {
      const [kind, value] = args.trim().split(/\s+/).filter(Boolean);
      if (!kind || !value || !["qid", "q", "qubit", "coupling", "c"].includes(kind)) {
        ctx.ui.notify("Usage: /qdash-use-target qid <qid> | coupling <coupling_id>", "warning");
        return;
      }
      if (["qid", "q", "qubit"].includes(kind)) {
        const { couplingId: _couplingId, ...rest } = qdashContext();
        setQDashContext({ ...rest, qid: value });
      } else {
        const { qid: _qid, ...rest } = qdashContext();
        setQDashContext({ ...rest, couplingId: value });
      }
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash target set to ${qdashContext().qid ? `q${qdashContext().qid}` : `c${qdashContext().couplingId}`}`, "info");
    },
  });

  pi.registerCommand("qdash-use-agent-session", {
    description: "Set the current QDash agent session ID for this pi session",
    handler: async (args, ctx) => {
      const agentSessionId = args.trim();
      if (!agentSessionId) {
        ctx.ui.notify("Usage: /qdash-use-agent-session <session_id>", "warning");
        return;
      }
      setQDashContext({ ...qdashContext(), agentSessionId });
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash agent session set to ${agentSessionId}`, "info");
    },
  });

  pi.registerCommand("qdash-investigation-setup", {
    description: "Create or edit a reusable generic timeseries investigation context; accepts optional JSON",
    handler: async (args, ctx) => {
      const template: TimeseriesInvestigationContext = qdashContext().investigation ?? {
        name: "timeseries-investigation",
        timezoneOffsetMinutes: 540,
        qdashSeries: qdashContext().qid ? [
          { parameter: "metric_a", qid: qdashContext().qid },
          { parameter: "metric_b", qid: qdashContext().qid },
        ] : [
          { parameter: "metric_a" },
          { parameter: "metric_b" },
        ],
        analysis: { resampleMinutes: 1, detrend: "none", normalize: "none" },
      };
      const source = args.trim() || await ctx.ui.editor("QDash investigation context (JSON)", JSON.stringify(template, null, 2));
      if (!source) return;
      try {
        const investigation = validateInvestigationContext(JSON.parse(source));
        setQDashContext({ ...qdashContext(), investigation });
        persistContext();
        refreshContextUi(ctx);
        ctx.ui.setWidget("qdash", ["QDash Investigation", investigationContextSummary(investigation)]);
        ctx.ui.notify(`Investigation context saved: ${investigationContextSummary(investigation)}`, "info");
      } catch (error) {
        ctx.ui.notify(`Invalid investigation context: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-clear-investigation", {
    description: "Clear the reusable timeseries investigation context without changing profile/chip context",
    handler: async (_args, ctx) => {
      const { investigation: _investigation, ...rest } = qdashContext();
      setQDashContext(rest);
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify("QDash investigation context cleared", "info");
    },
  });

  pi.registerCommand("qdash-clear-context", {
    description: "Clear the current QDash profile/chip/agent-session/investigation context",
    handler: async (_args, ctx) => {
      setQDashContext({});
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.setWidget("qdash", ["QDash context cleared", "profile env/default", "chip auto-chip", "session none"]);
      ctx.ui.notify("QDash context cleared", "info");
    },
  });

  pi.registerCommand("qdash-degradation-report", {
    description: "Show read-only QDash degradation trends and execution lock state",
    handler: async (_args, ctx) => {
      try {
        const report = await buildDegradationReport({});
        refreshContextUi(ctx);
        ctx.ui.setWidget("qdash", (_tui, theme) => textComponent(degradationReportLines(report).slice(1, -1), theme, true));
        ctx.ui.notify(`QDash degradation report updated: ${report.context.chipId}`, "info");
      } catch (error) {
        ctx.ui.notify(`QDash degradation report failed: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-plan-calibration", {
    description: "Show a read-only dry-run calibration plan for the selected target",
    handler: async (_args, ctx) => {
      try {
        const report = await buildTargetOperationsReport({});
        const plan = buildCalibrationPlan(report);
        refreshContextUi(ctx);
        ctx.ui.setWidget("qdash", (_tui, theme) => textComponent(calibrationPlanLines(plan).slice(1, -1), theme, true));
        ctx.ui.notify(`QDash dry-run plan prepared: ${plan.target.label}`, "info");
      } catch (error) {
        ctx.ui.notify(`QDash plan failed: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-target-report", {
    description: "Show a read-only operational report; usage: /qdash-target-report qid <qid> | coupling <coupling_id>",
    handler: async (args, ctx) => {
      const [kind, value] = args.trim().split(/\\s+/).filter(Boolean);
      const params = kind && value && ["qid", "q", "qubit", "coupling", "c"].includes(kind)
        ? ["qid", "q", "qubit"].includes(kind) ? { qid: value } : { couplingId: value }
        : {};
      try {
        const report = await buildTargetOperationsReport(params);
        refreshContextUi(ctx);
        ctx.ui.setWidget("qdash", (_tui, theme) => textComponent(targetOperationsReportLines(report).slice(1, -1), theme, true));
        ctx.ui.notify(`QDash target report updated: ${report.target.label}`, "info");
      } catch (error) {
        ctx.ui.notify(`QDash target report failed: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-wiring-insights", {
    description: "Show wiring attenuation insights for the active/newest cooldown",
    handler: async (_args, ctx) => {
      try {
        const data = await resolveCooldownWiring({ includeBlocks: false, includeHistory: false, includeInsights: true });
        refreshContextUi(ctx);
        const insights = data.insights;
        if (insights) {
          ctx.ui.setWidget("qdash", (_tui, theme) => textComponent(wiringInsightLines(insights).slice(1, -1), theme, true));
          ctx.ui.notify(`QDash wiring insights updated: ${data.selection.resolved_cooldown_id}`, "info");
        } else {
          ctx.ui.setWidget("qdash", ["QDash Wiring Insights", "No markdown wiring table found"]);
          ctx.ui.notify("QDash wiring insights unavailable: no markdown table", "warning");
        }
      } catch (error) {
        ctx.ui.notify(`QDash wiring insights failed: ${errorText(error)}`, "error");
      }
    },
  });

  pi.registerCommand("qdash-dashboard", {
    description: "Show a compact QDash dashboard for the current context",
    handler: async (args, ctx) => {
      const limit = args.trim() ? Number(args.trim()) : undefined;
      const dashboard = await buildDashboard({ limit: Number.isFinite(limit) ? limit : undefined });
      refreshContextUi(ctx);
      ctx.ui.setWidget("qdash", (_tui, theme) => dashboardComponent(dashboard, theme));
      ctx.ui.notify(`QDash dashboard updated: ${dashboard.openThreads.count} open Forum threads, ${dashboard.failedTaskResults.count} failed tasks`, "info");
    },
  });

  pi.registerCommand("qdash-refresh", {
    description: "Refresh the QDash dashboard widget for the current context",
    handler: async (args, ctx) => {
      const limit = args.trim() ? Number(args.trim()) : undefined;
      const dashboard = await buildDashboard({ limit: Number.isFinite(limit) ? limit : undefined });
      refreshContextUi(ctx);
      ctx.ui.setWidget("qdash", (_tui, theme) => dashboardComponent(dashboard, theme));
      ctx.ui.notify("QDash widget refreshed", "info");
    },
  });

  pi.registerCommand("qdash-context", {
    description: "Show the current QDash context",
    handler: async (_args, ctx) => {
      refreshContextUi(ctx);
      const context = qdashContext();
      ctx.ui.setWidget("qdash", [
        "QDash Context",
        `profile ${context.profile ?? "env/default"}`,
        `chip ${context.chipId ?? "auto-chip"}`,
        `target ${context.qid ? `q${context.qid}` : context.couplingId ? `c${context.couplingId}` : "none"}`,
        `task ${context.taskName ?? "none"}`,
        `last execution ${context.lastExecutionId ?? "none"}`,
        `last task ${context.lastTaskId ?? "none"}`,
        `agent session ${context.agentSessionId ?? "none"}`,
        `investigation ${context.investigation ? investigationContextSummary(context.investigation) : "none"}`,
      ]);
      ctx.ui.notify(contextSummary(), "info");
    },
  });

  pi.registerCommand("qdash-config", {
    description: "Show non-secret QDash config/profile information",
    handler: async (args, ctx) => {
      const profile = args.trim() || undefined;
      const profiles = configProfiles();
      try {
        const client = await makeClient({ profile });
        ctx.ui.setWidget("qdash", JSON.stringify({ profiles, active: safeConfig(client, connectionSource(applyQDashContext({ profile }))) }, null, 2).split("\n"));
        ctx.ui.notify("QDash config shown in widget", "info");
      } catch (error) {
        ctx.ui.notify(`QDash config error: ${errorText(error)}`, "error");
      }
    },
  });
}
