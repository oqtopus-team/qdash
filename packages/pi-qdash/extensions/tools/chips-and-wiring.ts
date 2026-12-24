/** QDash chip, cryostat, cooldown and wiring tools. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import {
  resolveCooldownWiring,
  type CooldownWiringParams,
  type WiringInsightParams,
} from "../lib/analysis/cooldown-wiring.js";
import { qdashWebBaseUrl, withQDashLinks } from "../lib/render/links.js";
import { makeClient } from "../lib/connection/qdash-client.js";
import { toTextToolResult, toToolResult } from "../lib/query/results.js";
import { chipScopedParams, connectionParams, paginationParams } from "../lib/query/tool-params.js";
import { wiringInsightLines } from "../lib/analysis/wiring-analysis.js";
import { registerQueryTool } from "./query.js";

export function registerChipAndWiringTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  registerQueryTool(pi, {
    name: "qdash_list_chips",
    label: "QDash List Chips",
    description: "List QDash chips through qdash-sdk.",
    promptSnippet: "List QDash chips and their status",
    action: "chips",
    parameters: Type.Object(connectionParams),
  });

  registerQueryTool(pi, {
    name: "qdash_get_default_chip",
    label: "QDash Default Chip",
    description: "Get the active/default QDash chip.",
    promptSnippet: "Get the default active QDash chip",
    action: "default_chip",
    parameters: Type.Object(connectionParams),
  });

  registerQueryTool(pi, {
    name: "qdash_get_chip_metrics",
    label: "QDash Chip Metrics",
    description:
      'Get the latest metric value per target on a chip (default chip if chipId is omitted). Returns { chip_id, qubit_count, qubit_metrics, coupling_metrics }, where qubit_metrics[metricKey][qid] is { value, task_id, execution_id, stddev }, e.g. qubit_metrics.t1["6"]. Not an array; metric keys come from metrics_config, qids are stored IDs (from qdash_list_chip_qubits), and values carry no timestamp.',
    promptSnippet: "Get QDash chip metrics for the default or specified chip",
    action: "chip_metrics",
    parameters: Type.Object({ ...connectionParams, ...chipScopedParams }),
  });

  registerQueryTool(pi, {
    name: "qdash_list_chip_qubits",
    label: "QDash List Chip Qubits",
    description: "List qubits for a chip. If chipId is omitted, the default chip is used.",
    promptSnippet: "List qubits for a QDash chip",
    action: "chip_qubits",
    parameters: Type.Object({ ...connectionParams, ...chipScopedParams, ...paginationParams }),
  });

  registerQueryTool(pi, {
    name: "qdash_list_chip_couplings",
    label: "QDash List Chip Couplings",
    description: "List couplings for a chip. If chipId is omitted, the default chip is used.",
    promptSnippet: "List couplings for a QDash chip",
    action: "chip_couplings",
    parameters: Type.Object({ ...connectionParams, ...chipScopedParams, ...paginationParams }),
  });

  registerQueryTool(pi, {
    name: "qdash_list_cryostats",
    label: "QDash List Cryostats",
    description: "List cryostats available in QDash.",
    promptSnippet: "List QDash cryostats before inspecting cooldowns or wiring",
    action: "cryostats",
    parameters: Type.Object(connectionParams),
  });

  registerQueryTool(pi, {
    name: "qdash_list_cooldowns",
    label: "QDash List Cooldowns",
    description: "List QDash cooldowns, optionally filtered by cryostat or chip.",
    promptSnippet: "List cryostat cooldowns and identify the active or latest wiring context",
    action: "cooldowns",
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      cryoId: Type.Optional(Type.String()),
    }),
  });

  pi.registerTool({
    name: "qdash_get_cooldown_wiring",
    label: "QDash Cooldown Wiring",
    description:
      "Get cryostat/cooldown wiring. A cooldown can be selected explicitly, or the active/newest cooldown is resolved automatically from cryoId or the active/default chip.",
    promptSnippet: "Resolve the relevant cryostat cooldown and retrieve its human-readable wiring information",
    promptGuidelines: [
      "Prefer qdash_get_cooldown_wiring whenever the user asks about cryo, cryostat, cooldown, cabling, or wiring.",
      "Omit cooldownId to automatically select the active cooldown, falling back to the newest cooldown for the cryostat or chip.",
      "The markdown field is the compact human-readable wiring document. Request includeBlocks only when raw BlockNote structure or embedded content is needed.",
      "Use includeHistory when investigating when or why wiring changed.",
      "Set includeInsights when you want to naturally point out unusual attenuation totals and the affected qubits/MUXes; otherwise prefer qdash_wiring_insights for a focused summary.",
      "Never expose QDash tokens, passwords, or Cloudflare Access secrets.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(
        Type.String({
          description: "Chip used to resolve its active/newest cooldown. Defaults to the current/default chip.",
        }),
      ),
      cryoId: Type.Optional(Type.String({ description: "Cryostat used to resolve its active/newest cooldown." })),
      cooldownId: Type.Optional(
        Type.String({ description: "Explicit cooldown ID; takes precedence over chipId and cryoId." }),
      ),
      includeBlocks: Type.Optional(
        Type.Boolean({
          description: "Include raw BlockNote wiring blocks. Defaults to false unless markdown is unavailable.",
        }),
      ),
      includeHistory: Type.Optional(Type.Boolean({ description: "Include wiring checkpoint history." })),
      historyLimit: Type.Optional(Type.Number({ description: "Maximum wiring history entries; defaults to 20." })),
      includeInsights: Type.Optional(
        Type.Boolean({
          description:
            "Analyze attenuation totals and highlight unusual control/readout ports. Defaults to false; use qdash_wiring_insights for a focused summary.",
        }),
      ),
    }),
    async execute(_toolCallId, params: CooldownWiringParams) {
      const data = await resolveCooldownWiring(params);
      const client = await makeClient(params);
      return toToolResult(withQDashLinks(client, data), {
        tool: "qdash_get_cooldown_wiring",
        webBaseUrl: qdashWebBaseUrl(client),
      });
    },
  });

  pi.registerTool({
    name: "qdash_wiring_insights",
    label: "QDash Wiring Insights",
    description:
      "Analyze cooldown wiring markdown and summarize attenuation totals, unusual ports, and affected qubits/MUXes.",
    promptSnippet: "Highlight unusual QDash wiring attenuation totals and affected qubits/MUXes",
    promptGuidelines: [
      "Use qdash_wiring_insights when the user asks what is characteristic, unusual, different, or noteworthy in wiring attenuation.",
      "Report totals concisely, and translate control-port anomalies to qids when the MUX×4 mapping is available.",
      "This tool is read-only and does not change QDash wiring or calibration parameters.",
      "Never expose QDash tokens, passwords, or Cloudflare Access secrets.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(
        Type.String({
          description: "Chip used to resolve its active/newest cooldown. Defaults to the current/default chip.",
        }),
      ),
      cryoId: Type.Optional(Type.String({ description: "Cryostat used to resolve its active/newest cooldown." })),
      cooldownId: Type.Optional(
        Type.String({ description: "Explicit cooldown ID; takes precedence over chipId and cryoId." }),
      ),
      color: Type.Optional(Type.Boolean({ description: "Emit ANSI colors in text output for terminal display." })),
    }),
    async execute(_toolCallId, params: WiringInsightParams) {
      const data = await resolveCooldownWiring({
        ...params,
        includeBlocks: false,
        includeHistory: false,
        includeInsights: true,
      });
      const insights = data.insights;
      const client = await makeClient(params);
      if (!insights)
        return toToolResult(withQDashLinks(client, data), {
          tool: "qdash_wiring_insights",
          webBaseUrl: qdashWebBaseUrl(client),
        });
      return toTextToolResult(wiringInsightLines(insights, params.color).join("\n"), withQDashLinks(client, data), {
        tool: "qdash_wiring_insights",
        webBaseUrl: qdashWebBaseUrl(client),
      });
    },
  });

  registerQueryTool(pi, {
    name: "qdash_list_cooldown_wiring_events",
    label: "QDash Cooldown Wiring History",
    description: "List wiring change checkpoints for a cooldown.",
    promptSnippet: "Inspect QDash cooldown wiring change history and snapshots",
    action: "cooldown_wiring_events",
    parameters: Type.Object({
      ...connectionParams,
      cooldownId: Type.String(),
      limit: Type.Optional(Type.Number()),
      skip: Type.Optional(Type.Number()),
    }),
  });
}
