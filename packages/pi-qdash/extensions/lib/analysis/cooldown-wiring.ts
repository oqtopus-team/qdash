/** Resolution of the cooldown whose wiring a QDash wiring tool or command reads. */

import type { CooldownResponse } from "../connection/qdash-connection.js";
import { applyQDashContext, qdashContext } from "../context/qdash-context.js";
import { defaultChipId, makeClient } from "../connection/qdash-client.js";
import { analyzeWiringMarkdown } from "./wiring-analysis.js";

export type CooldownWiringParams = {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  chipId?: string;
  cryoId?: string;
  cooldownId?: string;
  includeBlocks?: boolean;
  includeHistory?: boolean;
  historyLimit?: number;
  includeInsights?: boolean;
};

export type WiringInsightParams = CooldownWiringParams & {
  color?: boolean;
};

function newestCooldown(cooldowns: CooldownResponse[]): CooldownResponse | undefined {
  return [...cooldowns].sort((a, b) => {
    const activeDifference = Number(a.ended_at != null) - Number(b.ended_at != null);
    if (activeDifference !== 0) return activeDifference;
    return Date.parse(b.started_at || "") - Date.parse(a.started_at || "");
  })[0];
}

export async function resolveCooldownWiring(params: CooldownWiringParams) {
  params = applyQDashContext(params);
  const client = await makeClient(params);
  let selection: string;
  let cooldown: CooldownResponse;
  let resolvedChipId = params.chipId ?? qdashContext().chipId;

  if (params.cooldownId) {
    cooldown = await client.getCooldown(params.cooldownId);
    selection = "explicit cooldownId";
  } else {
    resolvedChipId = params.chipId ?? (params.cryoId ? undefined : await defaultChipId(client));
    const response = await client.listCooldowns({
      cryoId: params.cryoId,
      chipId: resolvedChipId,
    });
    const selected = newestCooldown(response.cooldowns ?? []);
    if (!selected) {
      const scope = params.cryoId ? `cryo ${params.cryoId}` : `chip ${resolvedChipId}`;
      throw new Error(`No cooldown containing wiring information was found for ${scope}`);
    }
    cooldown = await client.getCooldown(selected.cooldown_id);
    selection = params.cryoId ? "active/newest cooldown for cryo" : "active/newest cooldown for chip";
  }

  const blocks = Array.isArray(cooldown.wiring_blocks) ? cooldown.wiring_blocks : [];
  const wiringInfo = typeof cooldown.wiring_info === "string" ? cooldown.wiring_info.trim() : "";
  const includeBlocks = params.includeBlocks === true || !wiringInfo;
  const history = params.includeHistory
    ? await client.listCooldownWiringEvents(cooldown.cooldown_id, {
        limit: params.historyLimit ?? 20,
        skip: 0,
      })
    : undefined;
  let cryostat: unknown;
  try {
    cryostat = await client.getCryostat(cooldown.cryo_id);
  } catch {
    // Wiring remains useful on servers where cryostat detail is not accessible.
  }

  const insights = params.includeInsights === true ? analyzeWiringMarkdown(wiringInfo || undefined) : undefined;

  return {
    selection: {
      strategy: selection,
      requested_chip_id: resolvedChipId,
      requested_cryo_id: params.cryoId,
      resolved_cooldown_id: cooldown.cooldown_id,
    },
    cryostat,
    cooldown: {
      cooldown_id: cooldown.cooldown_id,
      cryo_id: cooldown.cryo_id,
      description: cooldown.description,
      started_at: cooldown.started_at,
      ended_at: cooldown.ended_at,
      chip_ids: cooldown.chip_ids ?? [],
    },
    wiring: {
      markdown: wiringInfo || undefined,
      block_count: blocks.length,
      blocks: includeBlocks ? blocks : undefined,
      blocks_omitted: !includeBlocks && blocks.length > 0,
    },
    insights,
    history,
  };
}
