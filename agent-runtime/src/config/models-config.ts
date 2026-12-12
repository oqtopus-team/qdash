import { writeFileSync } from "node:fs";

import { clampThinkingLevel, type Api, type Model } from "@earendil-works/pi-ai";
import { parse } from "yaml";

import { compactionBudget, type CompactionBudget } from "../chat/budget.ts";
import { readAgentModelYaml, type AgentModelFiles, type AgentModelYaml } from "./agent-profile.ts";

/**
 * Build pi's models.json from QDash's chat.yaml and evaluation.yaml.
 *
 * Those two files are the single place model wiring is declared; this module is
 * the only translation into pi's schema. chat.yaml's `chat_models` back the
 * Agent chat; evaluation.yaml's `evaluation_models` back the figure evaluation
 * sidebar. See adr/0004 of the chat session.
 */

/** Translate catalog provider aliases into pi's provider ids. */
export const PROVIDER_ALIASES: Record<string, string> = { bedrock: "amazon-bedrock" };

const OPENAI_COMPATIBLE_PROVIDER_PREFIX = "openai-compatible";

/**
 * Catalog providers whose models need an API key from the environment, and its variable. A
 * chat on one of them without the key is refused before the turn starts, with what to set,
 * instead of failing inside the model request or running on another model.
 */
export const NATIVE_API_KEY_ENV: Readonly<Record<string, string>> = {
  openai: "OPENAI_API_KEY",
  anthropic: "ANTHROPIC_API_KEY",
  google: "GEMINI_API_KEY",
};

/** The thinking levels a chat turn may ask for (the chat's Thinking menu). */
type ChatThinkingLevel = "off" | "minimal" | "low" | "medium" | "high";
const CHAT_THINKING_LEVELS: ReadonlySet<string> = new Set([
  "off",
  "minimal",
  "low",
  "medium",
  "high",
]);

/**
 * The level a turn on `model` runs at for the asked `level`: the asked one when the model supports
 * it, else pi's nearest supported level. A model whose thinking is always on (Claude Opus 5.5:
 * adaptive thinking, which Anthropic does not let a request disable) has no `off` or `minimal`:
 * without this, pi would send such a turn no level and the model would think at pi's fallback
 * effort, `high`. With it, `off` and `minimal` run at `low`, the least the model offers. Unset
 * stays unset (the agent's own default).
 */
export function supportedThinkingLevel<L extends ChatThinkingLevel>(
  model: Model<Api> | undefined,
  level: L | undefined,
): ChatThinkingLevel | undefined {
  if (level === undefined || model === undefined) return level;
  const clamped = clampThinkingLevel(model, level);
  return CHAT_THINKING_LEVELS.has(clamped) ? (clamped as ChatThinkingLevel) : level;
}

/** Why a chat on `providerId/modelId` cannot run without a credential, or undefined when it can. */
export function missingCredentialMessage(
  providerId: string,
  modelId: string,
  hasCredential: boolean,
): string | undefined {
  const variable = NATIVE_API_KEY_ENV[providerId];
  if (variable === undefined || hasCredential) return undefined;
  return (
    `${providerId}/${modelId} needs ${variable} in the agent runtime's environment, and it is not set. ` +
    `Set ${variable} in .env and recreate the agent-runtime container, or choose another model.`
  );
}

/** Whether one chat.yaml or evaluation.yaml model can run, as the API and the model menus see it. */
export interface ChatModelAvailability {
  /** The provider as the YAML names it (before aliases such as bedrock). */
  provider: string;
  name: string;
  available: boolean;
}

/**
 * chat.yaml's `chat_models` in their declared order, each marked by whether Pi has a
 * credential for it. `available` holds the `providerId/modelId` of every model Pi
 * reports as available (ModelRuntime.getAvailable), so this follows Pi's own rules:
 * an unset, empty, or blank key leaves a model unavailable, and a keyless local
 * endpoint is available once its placeholder key is set. Names only, never a value.
 */
export function chatModelAvailability(
  chatYaml: string,
  available: ReadonlySet<string>,
): ChatModelAvailability[] {
  return modelAvailability(chatYaml, "chat_models", available);
}

/** evaluation.yaml's `evaluation_models` in their declared order, marked as chatModelAvailability does. */
export function evaluationModelAvailability(
  evaluationYaml: string | undefined,
  available: ReadonlySet<string>,
): ChatModelAvailability[] {
  return modelAvailability(evaluationYaml, "evaluation_models", available);
}

function modelAvailability(
  yaml: string | undefined,
  key: string,
  available: ReadonlySet<string>,
): ChatModelAvailability[] {
  const result: ChatModelAvailability[] = [];
  const seen = new Set<string>();
  for (const model of readModels(yaml, key)) {
    const name = asString(model.name);
    const provider = asString(model.provider);
    if (!name || !provider) continue;
    const identity = `${provider}/${name}`;
    if (seen.has(identity)) continue;
    seen.add(identity);
    const providerId = PROVIDER_ALIASES[provider] ?? provider;
    result.push({ provider, name, available: available.has(`${providerId}/${name}`) });
  }
  return result;
}

/** Used for locally hosted models, whose context window chat.yaml does not state. */
const DEFAULT_CONTEXT_WINDOW = 131072;
const DEFAULT_MAX_TOKENS = 4096;

interface ChatModel {
  provider?: unknown;
  name?: unknown;
  api_style?: unknown;
  base_url?: unknown;
  api_key_env?: unknown;
  num_ctx?: unknown;
  max_output_tokens?: unknown;
  temperature?: unknown;
  top_p?: unknown;
  top_k?: unknown;
  keep_alive?: unknown;
  reasoning_effort?: unknown;
  sampling_params?: unknown;
  sampling_params_by_thinking_level?: unknown;
  strict_tool_schemas?: unknown;
  prompt_cache_key_mode?: unknown;
  requires_non_null_assistant_content?: unknown;
  requires_tools_with_tool_history?: unknown;
}

/** Values Pi accepts for `compat.promptCacheKeyMode`. */
const PROMPT_CACHE_KEY_MODES = ["auto", "enabled", "disabled"] as const;
type PromptCacheKeyMode = (typeof PROMPT_CACHE_KEY_MODES)[number];

/** chat.yaml boolean keys that map onto Pi's OpenAI completions compat flags. */
const COMPLETIONS_COMPAT_FLAGS = {
  requires_non_null_assistant_content: "requiresNonNullAssistantContent",
  requires_tools_with_tool_history: "requiresToolsWithToolHistory",
} as const satisfies Partial<Record<keyof ChatModel, string>>;

interface ModelEntry {
  id: string;
  contextWindow: number;
  maxTokens: number;
  input: ("text" | "image")[];
  compat?: Record<string, unknown>;
  samplingParams?: Record<string, unknown>;
  reasoning?: boolean;
  samplingParamsByThinkingLevel?: Record<string, Record<string, unknown>>;
}

interface ModelOverride {
  maxTokens?: number;
  samplingParams?: Record<string, unknown>;
}

interface ProviderEntry {
  baseUrl?: string;
  api?: string;
  apiKey?: string;
  headers?: Record<string, string>;
  compat?: Record<string, unknown>;
  models?: ModelEntry[];
  modelOverrides?: Record<string, ModelOverride>;
}

export interface ModelsConfig {
  providers: Record<string, ProviderEntry>;
}

/** Read one model list out of a YAML document, tolerating a missing key. */
function readModels(yaml: string | undefined, key: string): ChatModel[] {
  if (!yaml) return [];
  const raw = parse(yaml) as Record<string, unknown> | null;
  const list = raw?.[key];
  return Array.isArray(list) ? (list as ChatModel[]) : [];
}

/** Give each configured chat model its own Pi durable compaction thresholds. */
export function chatCompactionOverrides(
  chatYaml: string,
  resolveModel: (
    provider: string,
    modelId: string,
  ) => { contextWindow: number; maxTokens: number } | undefined,
): Record<string, CompactionBudget> {
  const overrides: Record<string, CompactionBudget> = {};
  for (const model of readModels(chatYaml, "chat_models")) {
    const name = asString(model.name);
    const provider = asString(model.provider);
    if (!name || !provider) continue;
    const providerId = PROVIDER_ALIASES[provider] ?? provider;
    const resolved = resolveModel(providerId, name);
    if (resolved) {
      overrides[`${providerId}/${name}`] = compactionBudget(
        resolved.contextWindow,
        resolved.maxTokens,
      );
    }
  }
  return overrides;
}

/**
 * Translate chat.yaml's `chat_models` and evaluation.yaml's `evaluation_models` into a
 * models.json object.
 *
 * Models with a `base_url` describe an endpoint pi has no catalog for, so they
 * become full provider definitions. Each endpoint uses a distinct provider id.
 * Models without one are served by pi's bundled catalog (openai, bedrock); only
 * their sampling parameters are layered on via `modelOverrides`.
 *
 * Chat and analysis routinely name the same provider and sometimes the same
 * model, so entries are merged rather than appended blindly.
 */
export function buildModelsConfig(
  chatYaml: string,
  evaluationYaml: string | undefined,
  env: NodeJS.ProcessEnv,
): ModelsConfig {
  const models = [
    ...readModels(chatYaml, "chat_models"),
    ...readModels(evaluationYaml, "evaluation_models"),
  ];
  const providers: Record<string, ProviderEntry> = {};

  for (const model of models) {
    const name = asString(model.name);
    const rawProvider = asString(model.provider);
    if (!name || !rawProvider) continue;

    const providerId = PROVIDER_ALIASES[rawProvider] ?? rawProvider;
    const baseUrlSetting = asString(model.base_url);
    const sampling = samplingParams(model);
    const samplingByThinkingLevel = samplingParamsByThinkingLevel(model);
    const maxTokens = asNumber(model.max_output_tokens);
    const reasoningEffort = asString(model.reasoning_effort)?.toLowerCase();
    const reasoning = reasoningEffort !== undefined && reasoningEffort !== "none";

    if (!baseUrlSetting) {
      if (!sampling && maxTokens === undefined) continue;
      const entry = (providers[providerId] ??= {});
      const overrides = (entry.modelOverrides ??= {});
      if (overrides[name]) continue;
      overrides[name] = {
        ...(maxTokens === undefined ? {} : { maxTokens }),
        ...(sampling ? { samplingParams: sampling } : {}),
      };
      continue;
    }

    const baseUrl = resolveBaseUrl(baseUrlSetting, env);
    if (!baseUrl) {
      console.warn(
        `[agent-runtime] skipping ${providerId}/${name}: ${baseUrlSetting} does not resolve`,
      );
      continue;
    }

    const headers = cloudflareAccessHeaders(baseUrlSetting, env);
    const apiKeyEnv = asString(model.api_key_env);
    const entry = (providers[providerId] ??= {
      baseUrl,
      api: apiFromStyle(asString(model.api_style)),
      // Pi hides models whose provider has no credential, even when the server
      // ignores it, so keyless local endpoints still need a placeholder.
      ...(headers && (!apiKeyEnv || !env[apiKeyEnv])
        ? { apiKey: "openai-compatible" }
        : apiKeyEnv
          ? { apiKey: `$${apiKeyEnv}` }
          : {}),
      ...(headers ? { headers } : {}),
      // Local OpenAI-compatible servers generally implement neither.
      compat: {
        supportsDeveloperRole: false,
        supportsReasoningEffort: false,
        ...(isOpenAiCompatibleProvider(rawProvider)
          ? {
              supportsStore: false,
              maxTokensField: "max_tokens",
            }
          : {}),
      },
      models: [],
    });
    const models_ = (entry.models ??= []);
    if (models_.some((existing) => existing.id === name)) continue;
    const modelCompat = {
      ...(reasoning && isOpenAiCompatibleProvider(rawProvider) && isQwenModel(name)
        ? { thinkingFormat: "qwen-chat-template" }
        : {}),
      // Only the operator knows whether a custom endpoint enforces OpenAI
      // `strict` function schemas; pi assumes it does not. Tools that prefer
      // constrained sampling, such as render_ui, then send `strict: true`.
      ...(model.strict_tool_schemas === true ? { supportsStrictMode: true } : {}),
      ...gatewayCompat(model, `${providerId}/${name}`, entry.api),
    };
    models_.push({
      id: name,
      contextWindow: asNumber(model.num_ctx) ?? DEFAULT_CONTEXT_WINDOW,
      maxTokens: maxTokens ?? DEFAULT_MAX_TOKENS,
      ...(reasoning ? { reasoning: true } : {}),
      ...(Object.keys(modelCompat).length > 0 ? { compat: modelCompat } : {}),
      // Pi treats an unstated `input` as text-only and then silently drops
      // image content while building the request. Figure analysis exists to
      // read figures, so the answer would come back as "no figures attached"
      // without any error anywhere.
      input: ["text", "image"],
      ...(sampling ? { samplingParams: sampling } : {}),
      ...(samplingByThinkingLevel
        ? { samplingParamsByThinkingLevel: samplingByThinkingLevel }
        : {}),
    });
  }

  return { providers };
}

/** The variables of the Cloudflare Access service token shared by QDash's AI endpoints. */
export const CF_ACCESS_ENV = {
  clientId: "CF_ACCESS_CLIENT_ID",
  clientSecret: "CF_ACCESS_CLIENT_SECRET",
} as const;

/**
 * Whether an endpoint gets the shared Access token: its base URL is one of the
 * variables `prefixes` names and the token is set. A name ending in `_` is a
 * prefix that needs a suffix (`env:<prefix><SUFFIX>`); any other name must
 * match exactly. Half a token is an error. Reads presence only, never returns
 * a value.
 */
export function usesCloudflareAccess(
  baseUrlSetting: string,
  env: NodeJS.ProcessEnv,
  prefixes: readonly string[] = ["OPENAI_COMPATIBLE_BASE_URL_"],
): boolean {
  const match = /^env:([A-Za-z0-9_]+)$/.exec(baseUrlSetting);
  const eligible = (name: string, prefix: string) =>
    prefix.endsWith("_") ? name.startsWith(prefix) && name.length > prefix.length : name === prefix;
  if (!match || !prefixes.some((prefix) => eligible(match[1], prefix))) {
    return false;
  }
  const { clientId, clientSecret } = CF_ACCESS_ENV;
  if (!env[clientId] && !env[clientSecret]) return false;
  if (!env[clientId]?.trim() || !env[clientSecret]?.trim()) {
    throw new Error(`Cloudflare Access requires both ${clientId} and ${clientSecret}`);
  }
  return true;
}

/** Share Access authentication across configured compatible endpoints without persisting secrets. */
function cloudflareAccessHeaders(
  baseUrlSetting: string,
  env: NodeJS.ProcessEnv,
): Record<string, string> | undefined {
  if (!usesCloudflareAccess(baseUrlSetting, env)) return undefined;
  return {
    "CF-Access-Client-Id": `$${CF_ACCESS_ENV.clientId}`,
    "CF-Access-Client-Secret": `$${CF_ACCESS_ENV.clientSecret}`,
  };
}

/**
 * Opt-in compat for gateways and proxies whose OpenAI dialect differs from Pi's
 * defaults. Every key is per model and unset unless chat.yaml states it, so Pi
 * keeps its own defaults; an explicit `false` is written as `false`.
 *
 * - `prompt_cache_key_mode` sets `promptCacheKeyMode`. Pi's `auto` sends
 *   `prompt_cache_key` on the responses API but, on completions, only to
 *   api.openai.com; `enabled` sends it to a proxy that routes on it and
 *   `disabled` omits it for an endpoint that rejects the field.
 * - `requires_non_null_assistant_content` and `requires_tools_with_tool_history`
 *   only exist on Pi's completions API, so a responses-style endpoint ignores them.
 *
 * Invalid values are dropped with a warning that names the key, never the value.
 */
function gatewayCompat(
  model: ChatModel,
  label: string,
  api: string | undefined,
): Record<string, unknown> {
  const compat: Record<string, unknown> = {};
  const mode = model.prompt_cache_key_mode;
  if (mode !== undefined) {
    if (isPromptCacheKeyMode(mode)) {
      compat.promptCacheKeyMode = mode;
    } else {
      console.warn(
        `[agent-runtime] ignoring prompt_cache_key_mode on ${label}: expected one of ${PROMPT_CACHE_KEY_MODES.join(", ")}`,
      );
    }
  }
  for (const [key, field] of Object.entries(COMPLETIONS_COMPAT_FLAGS)) {
    const value = model[key as keyof typeof COMPLETIONS_COMPAT_FLAGS];
    if (value === undefined) continue;
    if (typeof value !== "boolean") {
      console.warn(`[agent-runtime] ignoring ${key} on ${label}: expected true or false`);
    } else if (api !== "openai-completions") {
      console.warn(
        `[agent-runtime] ignoring ${key} on ${label}: it applies only to api_style completion`,
      );
    } else {
      compat[field] = value;
    }
  }
  return compat;
}

function isPromptCacheKeyMode(value: unknown): value is PromptCacheKeyMode {
  return PROMPT_CACHE_KEY_MODES.includes(value as PromptCacheKeyMode);
}

/** A suffix gives each OpenAI-compatible endpoint its own provider namespace. */
function isOpenAiCompatibleProvider(provider: string): boolean {
  return (
    provider === OPENAI_COMPATIBLE_PROVIDER_PREFIX ||
    provider.startsWith(`${OPENAI_COMPATIBLE_PROVIDER_PREFIX}-`)
  );
}

function isQwenModel(name: string): boolean {
  return name.toLowerCase().includes("qwen");
}

/**
 * Generate models.json next to the agent dir and return its path.
 *
 * `files` is the selection of agent-profile.ts; a named profile's files are
 * validated, the default files are read as they always were.
 */
export function writeModelsConfig(
  files: AgentModelFiles,
  outPath: string,
  env: NodeJS.ProcessEnv = process.env,
): { path: string; yaml: AgentModelYaml } {
  const yaml = readAgentModelYaml(files);
  const config = buildModelsConfig(yaml.chatYaml, yaml.evaluationYaml, env);
  writeFileSync(outPath, `${JSON.stringify(config, null, 2)}\n`);
  return { path: outPath, yaml };
}

/**
 * `env:NAME` reads the environment; anything else is a literal URL.
 *
 * OpenAI-compatible API base URLs conventionally end in `/v1`. QDash passes the
 * configured path through after removing trailing slashes. Pi's OpenAI SDK then
 * appends the operation path such as `/chat/completions` or `/responses`.
 */
export function resolveBaseUrl(setting: string, env: NodeJS.ProcessEnv): string | undefined {
  const raw = setting.startsWith("env:") ? env[setting.slice(4)] : setting;
  if (!raw) return undefined;
  return raw.replace(/\/+$/, "");
}

/** Only the /v1/responses style has its own pi api; everything else is completions. */
function apiFromStyle(style: string | undefined): string {
  return style === "responses" ? "openai-responses" : "openai-completions";
}

/**
 * Sampling parameters pi merges into the request body verbatim.
 *
 * `keep_alive` is not a sampling parameter, but ollama reads it from the same
 * body and it keeps the local VLM resident between analyses, so it rides along.
 */
function samplingParams(model: ChatModel): Record<string, unknown> | undefined {
  const params = asRecord(model.sampling_params) ?? {};
  const temperature = asNumber(model.temperature);
  const topP = asNumber(model.top_p);
  const topK = asNumber(model.top_k);
  const keepAlive = asString(model.keep_alive);
  if (temperature !== undefined) params.temperature = temperature;
  if (topP !== undefined) params.top_p = topP;
  if (topK !== undefined) params.top_k = topK;
  if (keepAlive !== undefined) params.keep_alive = keepAlive;
  return Object.keys(params).length > 0 ? params : undefined;
}

function samplingParamsByThinkingLevel(
  model: ChatModel,
): Record<string, Record<string, unknown>> | undefined {
  const raw = asRecord(model.sampling_params_by_thinking_level);
  if (!raw) return undefined;
  const result: Record<string, Record<string, unknown>> = {};
  for (const level of ["off", "minimal", "low", "medium", "high", "xhigh", "max"]) {
    const params = asRecord(raw[level]);
    if (params) result[level] = params;
  }
  return Object.keys(result).length > 0 ? result : undefined;
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function asNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
}
