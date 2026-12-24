/**
 * How much the chat model thinks before it answers, chosen per message.
 *
 * "auto" sends nothing and leaves the configured model's own setting
 * (`reasoning_effort` in chat.yaml) in force; the other levels override it for
 * the turns that follow. The runtime reconfigures the conversation on every
 * turn, so a change applies from the next message on.
 */

import { createStoredChoice } from "@/lib/storedChoice";

export type ChatThinkingLevel = "off" | "low" | "medium" | "high";
export type ChatThinkingChoice = "auto" | ChatThinkingLevel;

export const THINKING_CHOICES: ReadonlyArray<{
  value: ChatThinkingChoice;
  label: string;
  description: string;
}> = [
  { value: "auto", label: "Auto", description: "The model's configured default" },
  { value: "off", label: "Off", description: "Answer directly, fastest" },
  { value: "low", label: "Low", description: "Brief reasoning" },
  { value: "medium", label: "Medium", description: "Balanced" },
  { value: "high", label: "High", description: "Thorough, slowest" },
];

// Claude models whose thinking is adaptive and always on in Pi's catalog: the runtime runs
// Off at Low on them, so the UI neither offers nor sends Off.
const ALWAYS_THINKING_MODELS: ReadonlySet<string> = new Set([
  "claude-opus-5-5",
  "claude-opus-5-6",
  "claude-sonnet-5-6",
]);

/** Whether the model named `name` always thinks, so thinking cannot be turned off. */
export function isAlwaysThinkingModel(name: string | null | undefined): boolean {
  return name != null && ALWAYS_THINKING_MODELS.has(name);
}

/** The choices a model offers: every choice but Off on a model that always thinks. */
export function thinkingChoicesFor(alwaysThinking: boolean): typeof THINKING_CHOICES {
  return alwaysThinking
    ? THINKING_CHOICES.filter((choice) => choice.value !== "off")
    : THINKING_CHOICES;
}

/** The choice that runs: Off runs at Low on a model that always thinks. */
export function supportedThinkingChoice(
  choice: ChatThinkingChoice,
  alwaysThinking: boolean,
): ChatThinkingChoice {
  return alwaysThinking && choice === "off" ? "low" : choice;
}

/** A choice's description, noting on Low that the model always thinks. */
export function thinkingChoiceDescription(
  choice: (typeof THINKING_CHOICES)[number],
  alwaysThinking: boolean,
): string {
  return alwaysThinking && choice.value === "low"
    ? "Brief reasoning; this model always thinks"
    : choice.description;
}

const STORAGE_KEY = "qdash_chat_thinking";

/** QDash's reasoning_effort vocabulary, as the backend maps it onto thinking levels. */
const EFFORT_TO_LEVEL: Record<string, ChatThinkingLevel> = {
  none: "off",
  minimal: "low",
  low: "low",
  medium: "medium",
  high: "high",
};

/** The level a configured `reasoning_effort` amounts to, for labelling "Auto". */
export function levelOfEffort(effort: string | null | undefined): ChatThinkingLevel | null {
  return effort ? (EFFORT_TO_LEVEL[effort.toLowerCase()] ?? null) : null;
}

/** The thinking level to send with a turn; nothing for "auto". */
export function thinkingLevelForRequest(choice: ChatThinkingChoice): ChatThinkingLevel | undefined {
  return choice === "auto" ? undefined : choice;
}

function isThinkingChoice(value: unknown): value is ChatThinkingChoice {
  return THINKING_CHOICES.some((choice) => choice.value === value);
}

/** The remembered thinking choice, shared by every chat surface. */
export const thinkingChoiceStore = createStoredChoice<ChatThinkingChoice>(STORAGE_KEY, (raw) =>
  isThinkingChoice(raw) ? raw : "auto",
);

export const getStoredThinkingChoice = thinkingChoiceStore.read;
export const setStoredThinkingChoice = thinkingChoiceStore.write;
