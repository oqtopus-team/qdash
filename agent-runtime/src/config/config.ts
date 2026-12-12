import { readFileSync } from "node:fs";

import { parse } from "yaml";

import { deepMerge, isRecord } from "./config-override.ts";

/** Language settings read from QDash's shared agent config. */
export interface LanguageConfig {
  responseLanguage: string;
  thinkingLanguage: string;
}

const FALLBACK: LanguageConfig = { responseLanguage: "en", thinkingLanguage: "en" };

/**
 * Read `response_language` / `thinking_language` from config/agent/config.yaml.
 *
 * Only the language keys are used here. Model wiring comes from chat.yaml via
 * models-config.ts, see adr/0004. `overridePath`, the override layer's
 * config.yaml, is deep-merged over `path`.
 */
export function loadLanguageConfig(path: string, overridePath?: string): LanguageConfig {
  try {
    let raw = parse(readFileSync(path, "utf8")) as Record<string, unknown> | null;
    if (overridePath !== undefined) {
      const override: unknown = parse(readFileSync(overridePath, "utf8"));
      if (isRecord(override)) raw = deepMerge(isRecord(raw) ? raw : {}, override);
    }
    return {
      responseLanguage: asString(raw?.response_language) ?? FALLBACK.responseLanguage,
      thinkingLanguage: asString(raw?.thinking_language) ?? FALLBACK.thinkingLanguage,
    };
  } catch (error) {
    console.warn(`[agent-runtime] could not read ${path}, using defaults:`, error);
    return FALLBACK;
  }
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}
