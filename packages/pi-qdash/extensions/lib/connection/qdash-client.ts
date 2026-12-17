/** QDash clients and request helpers resolved against the current QDash context. */

import type { QDashQueryValue } from "@oqtopus-team/qdash-sdk";

import { connectClient } from "./connection.js";
import type { QDashConnection } from "./qdash-connection.js";
import { applyQDashContext, qdashContext } from "../context/qdash-context.js";

export async function makeClient(params: {
  useEnv?: boolean;
  profile?: string;
  configPath?: string;
}): Promise<QDashConnection> {
  return connectClient(applyQDashContext(params));
}

export async function defaultChipId(client: QDashConnection, chipId?: string): Promise<string> {
  return chipId ?? qdashContext().chipId ?? client.getDefaultChipId();
}

// Arbitrary GET access for the explicit qdash_raw_get fallback only. Every other tool calls
// QDashConnection's methods, which use the SDK's generated client, so upgrades stay type-checked.
export async function rawGet<T>(client: QDashConnection, path: string, query?: Record<string, unknown>): Promise<T> {
  return client.rawGet<T>(path, cleanQuery(query) as Record<string, QDashQueryValue>);
}

function cleanQuery(values: Record<string, unknown> = {}): Record<string, unknown> {
  return Object.fromEntries(Object.entries(values).filter(([, value]) => value !== undefined && value !== null));
}

export function requireValue(value: string | undefined, name: string): string {
  if (!value) throw new Error(`${name} is required for this QDash action`);
  return value;
}
