import { createStoredChoice } from "@/lib/storedChoice";

export interface ModelOverride {
  provider: string;
  name: string;
  temperature?: number | null;
  max_output_tokens?: number;
  base_url?: string | null;
  api_key_env?: string | null;
  api_style?: string;
  reasoning_effort?: string | null;
}

export interface ModelOption {
  key: string;
  /** The model's name as the menus show it. */
  label: string;
  /** The per-request override to send; null leaves the server's default in force. */
  model: ModelOverride | null;
  isConfiguredDefault?: boolean;
  /** The model this option runs, also for the default option when the config names it. */
  resolvedModel?: ModelOverride | null;
  /** The configured reasoning effort of the model this option runs, for the thinking menu. */
  reasoningEffort?: string | null;
}

const DEFAULT_MODEL_KEY = "default";
const UNLOADED_DEFAULT_LABEL = "Configured default";
const NO_CHAT_MODEL_LABEL = "No chat model available";
const NO_EVALUATION_MODEL_LABEL = "No evaluation model available";
const MODEL_KEY_PREFIX = "model:";

const CHAT_MODEL_STORAGE_KEY = "qdash_chat_model_key";
const EVALUATION_MODEL_STORAGE_KEY = "qdash_evaluation_model_key";

function readModel(value: unknown): ModelOverride | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  if (typeof raw.provider !== "string" || typeof raw.name !== "string") {
    return null;
  }
  return {
    provider: raw.provider,
    name: raw.name,
    temperature:
      typeof raw.temperature === "number" || raw.temperature === null ? raw.temperature : undefined,
    max_output_tokens:
      typeof raw.max_output_tokens === "number" ? raw.max_output_tokens : undefined,
    base_url: typeof raw.base_url === "string" || raw.base_url === null ? raw.base_url : undefined,
    api_key_env:
      typeof raw.api_key_env === "string" || raw.api_key_env === null ? raw.api_key_env : undefined,
    api_style: typeof raw.api_style === "string" ? raw.api_style : undefined,
    reasoning_effort:
      typeof raw.reasoning_effort === "string" || raw.reasoning_effort === null
        ? raw.reasoning_effort
        : undefined,
  };
}

/** The `provider:name` of a model, as stored choices name it. */
export function modelIdentity(model: ModelOverride): string {
  return `${model.provider}:${model.name}`;
}

/** The stored key of a model: its identity, so a reordered config keeps the choice. */
function modelKey(model: ModelOverride): string {
  return `${MODEL_KEY_PREFIX}${modelIdentity(model)}`;
}

/** The `provider:name` a stored model key names, or null for the default and legacy keys. */
function identityOfKey(key: string): string | null {
  return key.startsWith(MODEL_KEY_PREFIX) ? key.slice(MODEL_KEY_PREFIX.length) : null;
}

/** The `provider:name` a stored chat model key names, or null for the default and legacy keys. */
export const chatModelIdentityOfKey = identityOfKey;

/** The `provider:name` a stored evaluation model key names, or null for the default. */
export const evaluationModelIdentityOfKey = identityOfKey;

/**
 * A default option labelled with the model it resolves to, then one option per
 * further model, keyed by identity and without duplicates. The default option
 * sends no override; `resolvedModel` names the model it runs.
 */
function defaultFirstOptions(
  configuredModel: ModelOverride | null,
  defaultLabel: string,
  values: unknown[],
): ModelOption[] {
  const options: ModelOption[] = [
    {
      key: DEFAULT_MODEL_KEY,
      label: configuredModel?.name ?? defaultLabel,
      model: null,
      isConfiguredDefault: true,
      resolvedModel: configuredModel,
      reasoningEffort: configuredModel?.reasoning_effort ?? null,
    },
  ];
  const seen = new Set<string>();
  if (configuredModel) {
    seen.add(modelIdentity(configuredModel));
  }
  for (const value of values) {
    const model = readModel(value);
    if (!model) continue;
    const identity = modelIdentity(model);
    if (seen.has(identity)) continue;
    seen.add(identity);
    options.push({
      key: modelKey(model),
      label: model.name,
      model,
      resolvedModel: model,
      reasoningEffort: model.reasoning_effort ?? null,
    });
  }
  return options;
}

/**
 * The chat models a user can pick, default first. The default option sends no
 * override, so the server's `chat_models[0]` answers; it is labelled with that
 * model's name once the config is known. The server lists only models whose API
 * key the agent runtime has, so a config with none left yields a lone default
 * option without a model (see `hasNoChatModel`).
 */
export function buildChatModelOptions(
  config: { chat_models?: unknown; model?: unknown } | null,
): ModelOption[] {
  const chatModels = config && Array.isArray(config.chat_models) ? config.chat_models : [];
  const configuredModel = config ? (readModel(chatModels[0]) ?? readModel(config.model)) : null;
  return defaultFirstOptions(
    configuredModel,
    config ? NO_CHAT_MODEL_LABEL : UNLOADED_DEFAULT_LABEL,
    config ? [...chatModels, config.model] : [],
  );
}

/**
 * The evaluation models a user can pick, default first, as `buildChatModelOptions`
 * builds the chat models. The server lists only models whose API key the agent
 * runtime has, so the default resolves to the first available evaluation model;
 * a config with none left yields a lone default option without a model (see
 * `hasNoEvaluationModel`).
 */
export function buildEvaluationModelOptions(
  config: { evaluation_models?: unknown } | null,
): ModelOption[] {
  const values = config && Array.isArray(config.evaluation_models) ? config.evaluation_models : [];
  return defaultFirstOptions(
    config ? readModel(values[0]) : null,
    config ? NO_EVALUATION_MODEL_LABEL : UNLOADED_DEFAULT_LABEL,
    values,
  );
}

/** The remembered chat model, shared by Settings and every chat surface. */
export const chatModelChoice = createStoredChoice<string>(
  CHAT_MODEL_STORAGE_KEY,
  (raw) => raw || DEFAULT_MODEL_KEY,
);

/** The remembered evaluation model, chosen in Settings and preselected for every request. */
export const evaluationModelChoice = createStoredChoice<string>(
  EVALUATION_MODEL_STORAGE_KEY,
  (raw) => raw || DEFAULT_MODEL_KEY,
);

function resolveModelOption(options: ModelOption[], key: string): ModelOption {
  return (
    options.find((option) => option.key === key) ??
    options.find((option) => option.isConfiguredDefault) ??
    options[0]
  );
}

export const resolveChatModelOption = resolveModelOption;
export const resolveEvaluationModelOption = resolveModelOption;

function hasNoModel(options: ModelOption[]): boolean {
  return (
    options.length === 1 && options[0].isConfiguredDefault === true && !options[0].resolvedModel
  );
}

/** Whether a loaded config offers no chat model at all: none has its API key set. */
export const hasNoChatModel = hasNoModel;

/** Whether a loaded config offers no evaluation model at all: none has its API key set. */
export const hasNoEvaluationModel = hasNoModel;
