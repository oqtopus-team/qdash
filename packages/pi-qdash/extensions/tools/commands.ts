/**
 * The `/qdash` slash command: show, switch, inspect, or clear the QDash context without
 * calling the model. Reports and queries are tools the model calls from natural language.
 */

import type { ExtensionAPI, ExtensionCommandContext } from "@earendil-works/pi-coding-agent";

import { configProfiles, connectionSource } from "../lib/connection/connection.js";
import { errorText } from "../lib/connection/errors.js";
import { investigationContextSummary } from "../lib/context/investigation-context.js";
import { safeConfig } from "../lib/render/links.js";
import { applyQDashContext, contextSummary, qdashContext, setQDashContext } from "../lib/context/qdash-context.js";
import type { QDashContextSync } from "../lib/context/qdash-context-sync.js";
import { makeClient } from "../lib/connection/qdash-client.js";

const QDASH_COMMAND_USAGE = "Usage: /qdash [use <profile> [chip_id] | chip [chip_id] | config [profile] | clear]";

function contextLines(): string[] {
  const context = qdashContext();
  const lines = [
    "QDash Context",
    `profile ${context.profile ?? "env/default"}`,
    `chip ${context.chipId ?? "auto-chip"}`,
    `target ${context.qid ? `q${context.qid}` : context.couplingId ? `c${context.couplingId}` : "none"}`,
    `task ${context.taskName ?? "none"}`,
    `last execution ${context.lastExecutionId ?? "none"}`,
    `last task ${context.lastTaskId ?? "none"}`,
    `agent session ${context.agentSessionId ?? "none"}`,
  ];
  // An investigation preset saved by an earlier release still shapes timeseries defaults.
  if (context.investigation) lines.push(`investigation ${investigationContextSummary(context.investigation)}`);
  return lines;
}

export function registerQDashCommands(pi: ExtensionAPI, { persistContext, refreshContextUi }: QDashContextSync): void {
  const showStatus = (ctx: ExtensionCommandContext) => {
    refreshContextUi(ctx);
    ctx.ui.setWidget("qdash", contextLines());
    ctx.ui.notify(contextSummary(), "info");
  };

  const use = async (ctx: ExtensionCommandContext, profile: string | undefined, chipArg: string | undefined) => {
    if (!profile) {
      ctx.ui.notify("Usage: /qdash use <profile> [chip_id]", "warning");
      return;
    }
    try {
      const client = await makeClient({ profile });
      const chipId = chipArg ?? (await client.getDefaultChipId());
      setQDashContext({ ...qdashContext(), profile, chipId });
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash profile set to ${profile}, chip ${chipId}`, "info");
    } catch (error) {
      ctx.ui.notify(`QDash profile switch failed: ${errorText(error)}`, "error");
    }
  };

  const chip = async (ctx: ExtensionCommandContext, chipArg: string | undefined) => {
    try {
      // The active connection: the context profile when one is selected, else QDASH_* or the default profile.
      const chipId = chipArg ?? (await (await makeClient({})).getDefaultChipId());
      setQDashContext({ ...qdashContext(), chipId });
      persistContext();
      refreshContextUi(ctx);
      ctx.ui.notify(`QDash chip set to ${chipId}`, "info");
    } catch (error) {
      ctx.ui.notify(`QDash chip switch failed: ${errorText(error)}`, "error");
    }
  };

  const config = async (ctx: ExtensionCommandContext, profile: string | undefined) => {
    try {
      const profiles = configProfiles();
      const client = await makeClient({ profile });
      const active = safeConfig(client, connectionSource(applyQDashContext({ profile })));
      ctx.ui.setWidget("qdash", JSON.stringify({ profiles, active }, null, 2).split("\n"));
      ctx.ui.notify(`QDash config shown in widget (${active.source})`, "info");
    } catch (error) {
      ctx.ui.notify(`QDash config error: ${errorText(error)}`, "error");
    }
  };

  const clear = (ctx: ExtensionCommandContext) => {
    setQDashContext({});
    persistContext();
    refreshContextUi(ctx);
    ctx.ui.setWidget("qdash", ["QDash context cleared", "profile env/default", "chip auto-chip", "session none"]);
    ctx.ui.notify("QDash context cleared; using the default profile or QDASH_* environment", "info");
  };

  pi.registerCommand("qdash", {
    description:
      "Show the QDash context; subcommands: use <profile> [chip_id], chip [chip_id], config [profile], clear",
    handler: async (args, ctx) => {
      const [subcommand, first, second, ...rest] = args.trim().split(/\s+/).filter(Boolean);
      if (!subcommand) return showStatus(ctx);
      if (subcommand === "use" && rest.length === 0) return use(ctx, first, second);
      if (subcommand === "chip" && second === undefined) return chip(ctx, first);
      if (subcommand === "config" && second === undefined) return config(ctx, first);
      if (subcommand === "clear" && first === undefined) return clear(ctx);
      ctx.ui.notify(QDASH_COMMAND_USAGE, "warning");
    },
  });
}
