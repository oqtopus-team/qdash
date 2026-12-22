/**
 * What the user sees of and does with a chat's model context: how full it is,
 * a compaction they ask for, and a handoff brief that starts a new chat.
 *
 * The size is Pi durable's own estimate (`estimateContext` in
 * `harness/compaction.js`, which decides when a chat compacts): the usage the
 * provider reported for the newest answer after the latest compaction, plus
 * Pi's estimate of every message after it. A manual compaction is Pi's
 * `Conversation.compact()`, summarized by QDash's compaction hook
 * (compaction.ts). A handoff only reads the conversation: it writes nothing to
 * it and asks the model once, with thinking off, for a brief the user reviews
 * before sending it in a new chat.
 */

import type { Context } from "@earendil-works/chord/context";
import type { Api, AssistantMessage, Message, Model } from "@earendil-works/pi-ai";
import {
  calculateContextTokens,
  estimateMessageTokens,
} from "@earendil-works/pi-ai/utils/estimate";
import {
  AgentDoc,
  CompactionEntry,
  LiveDoc,
  type CompactionResult,
  type ContextView,
  type Conversation,
  type EntryRecord,
  type Harness,
  type ModelRef,
} from "@earendil-works/pi-durable";

import { unfinishedWork } from "./branch.ts";
import { awaitsUser } from "./chat-control.ts";
import {
  estimateTextTokens,
  SUMMARY_ATTEMPTS,
  summaryBudget,
  summarySource,
} from "./compaction.ts";

/** The wrapping Pi durable puts around a compaction summary (`harness/compaction.js`). */
const SUMMARY_PREFIX =
  "The conversation history before this point was compacted into the following summary:\n\n<summary>\n";
const SUMMARY_SUFFIX = "\n</summary>";

/** The latest compaction of a conversation, as the chat shows it. */
export interface CompactionSnapshot {
  entry_id: string;
  /** The oldest entry the model still sees verbatim after the summary; null when unknown. */
  first_kept_entry_id: string | null;
  summary: string;
  created_at?: number;
}

/** How full a conversation's model context is, as `/chat/context` reports it. */
export interface ContextSnapshot {
  estimated_tokens: number;
  context_window: number | null;
  utilization: number | null;
  active_message_count: number;
  compaction_count: number;
  latest_compaction: CompactionSnapshot | null;
  model: { provider: string; name: string } | null;
}

/** The model limits a snapshot reads, looked up in the runtime's catalog. */
export type ModelLookup = (
  ref: ModelRef,
) => Pick<Model<Api>, "contextWindow" | "maxTokens"> | undefined;

/** Why a context operation was refused. */
export type ContextRefusal =
  | "invalid_request"
  | "conversation_not_found"
  | "busy"
  | "awaiting_user"
  | "empty_conversation"
  | "no_model"
  | "model_failed"
  | "compaction_failed";

/** The HTTP status of each refusal. */
export const CONTEXT_REFUSAL_STATUS: Record<ContextRefusal, number> = {
  invalid_request: 400,
  conversation_not_found: 404,
  busy: 409,
  awaiting_user: 409,
  empty_conversation: 409,
  no_model: 422,
  model_failed: 502,
  compaction_failed: 502,
};

export class ContextOpError extends Error {
  constructor(
    readonly reason: ContextRefusal,
    message: string,
  ) {
    super(message);
    this.name = "ContextOpError";
  }
}

/** A share rounded to four decimal places, so 0.4213 reads as 42.13%. */
function share(tokens: number, window: number | null): number | null {
  if (window === null || !(window > 0)) return null;
  return Math.round((tokens / window) * 10_000) / 10_000;
}

/** The model a snapshot or a handoff uses: the conversation's own, else `fallback`. */
async function conversationModel(
  conversation: Conversation,
  fallback: ModelRef | undefined,
  context: Context,
): Promise<ModelRef | undefined> {
  // Copied inside the commit: the document is not readable once it ends.
  const stored = await conversation.commit(async (tx) => {
    const model = (await tx.doc(AgentDoc, conversation.id)).model;
    return model ? { provider: model.provider, modelId: model.modelId } : undefined;
  }, context);
  return stored ?? fallback;
}

/** A snapshot of a conversation that has no store yet: nothing is in its context. */
export function emptySnapshot(model: ModelRef | undefined, lookup: ModelLookup): ContextSnapshot {
  const window = model ? positive(lookup(model)?.contextWindow) : null;
  return {
    estimated_tokens: 0,
    context_window: window,
    utilization: window === null ? null : 0,
    active_message_count: 0,
    compaction_count: 0,
    latest_compaction: null,
    model: model ? { provider: model.provider, name: model.modelId } : null,
  };
}

function positive(value: number | undefined): number | null {
  return value !== undefined && value > 0 ? value : null;
}

/**
 * Estimated tokens of the next request over `view`, as Pi durable counts them
 * for its compaction threshold: the usage of the newest answer appended after
 * the head marker, whose request included the marker, plus estimates of the
 * messages after it; without one, estimates of every message.
 */
export function estimateViewTokens(view: ContextView): number {
  let measured: AssistantMessage | undefined;
  const after = view.head?.id ?? Number.NEGATIVE_INFINITY;
  for (let index = view.entries.length - 1; index >= 0 && measured === undefined; index--) {
    if (view.entries[index]!.id <= after) continue;
    measured = view.contributions[index]!.findLast(
      (message): message is AssistantMessage =>
        message.role === "assistant" && calculateContextTokens(message.usage) > 0,
    );
  }
  const from = measured === undefined ? 0 : view.messages.lastIndexOf(measured) + 1;
  let tokens = measured === undefined ? 0 : calculateContextTokens(measured.usage);
  for (const message of view.messages.slice(from)) tokens += estimateMessageTokens(message);
  return tokens;
}

/** The summary text of a compaction entry, without Pi's wrapping. */
export function compactionSummary(entry: EntryRecord): string {
  const message = entry.model?.[0];
  if (!message || message.role !== "user") return "";
  const text =
    typeof message.content === "string"
      ? message.content
      : message.content.flatMap((c) => (c.type === "text" ? [c.text] : [])).join("\n");
  const start = text.startsWith(SUMMARY_PREFIX) ? SUMMARY_PREFIX.length : 0;
  const end = text.endsWith(SUMMARY_SUFFIX) ? text.length - SUMMARY_SUFFIX.length : text.length;
  return text.slice(start, end).trim();
}

function compactionOf(entry: EntryRecord): CompactionSnapshot {
  const timestamp = entry.model?.[0]?.timestamp;
  return {
    entry_id: String(entry.id),
    first_kept_entry_id: entry.head === undefined ? null : String(entry.head),
    summary: compactionSummary(entry),
    ...(typeof timestamp === "number" ? { created_at: timestamp } : {}),
  };
}

/** Every compaction in the conversation's fork-aware history, oldest first. */
async function compactions(conversation: Conversation, context: Context): Promise<EntryRecord[]> {
  const found: EntryRecord[] = [];
  let cursor: Parameters<Conversation["entries"]>[2];
  do {
    const page = await conversation.entries({ order: "ascending" }, 500, cursor, context);
    for (const entry of page.items) if (CompactionEntry.is(entry)) found.push(entry);
    cursor = page.next;
  } while (cursor !== undefined);
  return found;
}

/**
 * How full `conversation`'s model context is. Reads only: it opens no run and
 * writes nothing, so it also works on a read-only harness.
 */
export async function readContextSnapshot(
  conversation: Conversation,
  lookup: ModelLookup,
  fallback: ModelRef | undefined,
  context: Context,
): Promise<ContextSnapshot> {
  const model = await conversationModel(conversation, fallback, context);
  const view = await conversation.context(context);
  const all = await compactions(conversation, context);
  const latest = all.at(-1);
  const tokens = estimateViewTokens(view);
  const window = model ? positive(lookup(model)?.contextWindow) : null;
  return {
    estimated_tokens: tokens,
    context_window: window,
    utilization: share(tokens, window),
    active_message_count: view.messages.filter((m) => m.role !== "system").length,
    compaction_count: all.length,
    latest_compaction: latest ? compactionOf(latest) : null,
    model: model ? { provider: model.provider, name: model.modelId } : null,
  };
}

/**
 * Recent context a manual compaction keeps verbatim, at most. A turn's own
 * threshold keeps more (`compactionBudget`), but a user who asks for a
 * compaction expects one even when the chat is far below that threshold.
 */
export const MANUAL_KEEP_RECENT_TOKENS = 4_096;

/** The compaction thresholds of a manual compaction under `budget`. */
export function manualCompactionBudget<B extends { keepRecentTokens: number }>(budget: B): B {
  return {
    ...budget,
    keepRecentTokens: Math.min(budget.keepRecentTokens, MANUAL_KEEP_RECENT_TOKENS),
  };
}

/**
 * Compact an idle conversation now, at the user's request: Pi's manual
 * compaction, summarized by QDash's compaction hook with `instructions` as
 * its extra focus. Refused while any conversation of the store has work that
 * may still run, and while the conversation waits for the user's answer or
 * approval (the summary would stand between the request and the decision).
 * `compacted` false: the context had nothing old enough to summarize.
 *
 * The caller holds the store exclusively; this enables scheduling so the
 * compaction runs, and waits until its summary is placed.
 */
export async function compactConversation(
  harness: Harness,
  conversation: Conversation,
  instructions: string | undefined,
  context: Context,
): Promise<{ compacted: boolean; summary: string | null }> {
  const busy = await conversation.commit(
    async (tx) => (await tx.doc(LiveDoc, conversation.id)).run !== undefined,
    context,
  );
  if (busy || (await unfinishedWork(harness, context)).length > 0) {
    throw new ContextOpError("busy", "the conversation is still answering or has unfinished work");
  }
  const view = await conversation.context(context);
  if (awaitsUser(view.entries)) {
    throw new ContextOpError(
      "awaiting_user",
      "the conversation waits for the user's answer, approval, or decision",
    );
  }
  const before = (await compactions(conversation, context)).at(-1)?.id;
  const taskId = await conversation.compact(instructions || undefined, context);
  const settled = await harness.waitForTask(taskId, context);
  const outcome = settled.state.outcome;
  if (outcome.status !== "completed") {
    throw new ContextOpError("compaction_failed", "summarizing the conversation failed");
  }
  const result: CompactionResult = outcome.result;
  if (result.submissionId !== undefined) {
    const submission = await harness.submission(result.submissionId, context);
    const placed = await submission?.wait(context);
    if (placed && placed.status !== "done") {
      throw new ContextOpError("compaction_failed", "the summary could not be placed");
    }
  } else if (result.entryId === undefined) {
    return { compacted: false, summary: null };
  }
  const latest = (await compactions(conversation, context)).at(-1);
  if (!latest || latest.id === before) return { compacted: false, summary: null };
  return { compacted: true, summary: compactionSummary(latest) };
}

/** A handoff brief: the message that starts the new chat, and that chat's title. */
export interface HandoffBrief {
  prompt: string;
  title: string;
}

const HANDOFF_SYSTEM_PROMPT = [
  "You write handoff briefs.",
  "Read a conversation between a user and an AI assistant and write the first message of a new chat that continues the work.",
  "Do NOT continue the conversation. Do NOT answer questions in it. Do NOT call tools. Output ONLY the brief in the exact format requested.",
].join(" ");

/** Longest title kept; a longer one is cut at a word boundary. */
export const HANDOFF_TITLE_MAX_CHARS = 80;

function handoffInstructions(targetTokens: number, goal: string | undefined): string {
  const lines = [
    "The messages above are a conversation. Write a concise, actionable handoff brief that a fresh AI assistant, with no access to this conversation, can act on as the first user message of a new chat.",
    "",
    "Use this EXACT format:",
    "",
    "Title: <a short title for the new chat, at most 8 words>",
    "",
    "## Goal",
    "## Constraints & Preferences",
    "## Progress so far",
    "## Key IDs & Results",
    "## Next Steps",
    "",
    "Write the brief in the user's language, addressed to the assistant as the user would.",
    "Keep every section short: bullet points, no repetition, no raw tool output.",
    `The whole brief must stay under about ${targetTokens} tokens.`,
    "Quote exactly: the user's requirements, and the names and IDs of chips, qubits, tasks, executions, metrics, dashboards, scripts, files and error messages.",
    "Record which writes (saves, edits, calibrations, approvals) already ran and their outcome, so they are not repeated.",
  ];
  if (goal) lines.push("", `The new chat should focus on: ${goal}`);
  return lines.join("\n");
}

/** The transcript of `messages` that fits `inputTokens`, dropping the oldest messages only if it must. */
function handoffSource(
  messages: readonly Message[],
  inputTokens: number,
  overhead: number,
): string | undefined {
  for (const attempt of SUMMARY_ATTEMPTS) {
    const source = summarySource(messages, attempt);
    if (estimateTextTokens(source) + overhead <= inputTokens) return source;
  }
  // Still too large: keep the newest messages that fit, with the first one (an
  // earlier summary, when the chat was compacted) leading them while it fits.
  // A first message too large on its own is dropped, so recent work still hands off.
  const strict = SUMMARY_ATTEMPTS.at(-1)!;
  const fits = (kept: readonly Message[]): string | undefined => {
    const source = summarySource(kept, strict);
    return estimateTextTokens(source) + overhead <= inputTokens ? source : undefined;
  };
  const [first, ...rest] = messages;
  if (first) {
    for (let start = 1; start < rest.length; start++) {
      const source = fits([first, ...rest.slice(start)]);
      if (source !== undefined) return source;
    }
  }
  for (let start = 0; start < rest.length; start++) {
    const source = fits(rest.slice(start));
    if (source !== undefined) return source;
  }
  return undefined;
}

/** Split the model's reply into the title line and the brief. */
export function parseHandoff(text: string, goal: string | undefined): HandoffBrief {
  const trimmed = text.trim();
  const match = /^\s*(?:\*\*)?title(?:\*\*)?\s*:\s*(.+)$/im.exec(trimmed.split("\n", 1)[0] ?? "");
  const rawTitle = match?.[1]?.replace(/\*+/g, "").trim();
  const prompt = match ? trimmed.slice(trimmed.indexOf("\n") + 1).trim() : trimmed;
  const fallback = goal?.trim() || "Continued chat";
  return { prompt: prompt || trimmed, title: clipTitle(rawTitle || fallback) };
}

function clipTitle(title: string): string {
  const single = title.replace(/\s+/g, " ").trim();
  if (single.length <= HANDOFF_TITLE_MAX_CHARS) return single;
  const cut = single.slice(0, HANDOFF_TITLE_MAX_CHARS);
  const space = cut.lastIndexOf(" ");
  return `${(space > HANDOFF_TITLE_MAX_CHARS / 2 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

/** What a handoff calls the model through: the harness's `Models`. */
export interface HandoffModels {
  getModel(provider: string, modelId: string): Model<Api> | undefined;
  completeSimple(
    model: Model<Api>,
    request: { systemPrompt: string; messages: Message[] },
    options: {
      maxTokens: number;
      cacheRetention: "none";
      signal?: AbortSignal;
      timeoutMs?: number;
    },
  ): Promise<AssistantMessage>;
}

/**
 * A handoff brief for continuing `conversation` in a new chat, written by the
 * conversation's model (else `fallback`) with thinking off. Reads only: the
 * source conversation is neither changed nor compacted.
 */
export async function writeHandoff(
  conversation: Conversation,
  models: HandoffModels,
  fallback: ModelRef | undefined,
  goal: string | undefined,
  context: Context,
  options: { timeoutMs?: number; now?: () => number } = {},
): Promise<HandoffBrief> {
  const view = await conversation.context(context);
  const messages = view.messages.filter((m) => m.role !== "system");
  if (!messages.some((m) => m.role === "user" || m.role === "assistant")) {
    throw new ContextOpError("empty_conversation", "the chat has nothing to hand off yet");
  }
  const ref = await conversationModel(conversation, fallback, context);
  const model = ref ? models.getModel(ref.provider, ref.modelId) : undefined;
  if (!ref || !model) throw new ContextOpError("no_model", "the chat's model is not available");
  const budget = summaryBudget(model);
  if ("reason" in budget) {
    throw new ContextOpError(
      "no_model",
      `the chat's model cannot write a brief (${budget.reason})`,
    );
  }
  const target = Math.floor(budget.maxTokens * 0.5);
  const instructions = handoffInstructions(target, goal);
  const overhead =
    estimateTextTokens(HANDOFF_SYSTEM_PROMPT) + estimateTextTokens(instructions) + 16;
  const source = handoffSource(messages, budget.inputTokens, overhead);
  if (source === undefined) {
    throw new ContextOpError("model_failed", "the chat is too large for its model to hand off");
  }
  let reply: AssistantMessage;
  try {
    // No `reasoning`: thinking stays off, so the whole cap is the brief's.
    reply = await models.completeSimple(
      model,
      {
        systemPrompt: HANDOFF_SYSTEM_PROMPT,
        messages: [
          {
            role: "user",
            content: [
              {
                type: "text",
                text: `<conversation>\n${source}\n</conversation>\n\n${instructions}`,
              },
            ],
            timestamp: (options.now ?? Date.now)(),
          },
        ],
      },
      {
        maxTokens: budget.maxTokens,
        cacheRetention: "none",
        ...(context.abortSignal ? { signal: context.abortSignal } : {}),
        ...(options.timeoutMs ? { timeoutMs: options.timeoutMs } : {}),
      },
    );
  } catch (error) {
    if (context.abortSignal?.aborted) throw error;
    throw new ContextOpError("model_failed", "the model could not write the brief");
  }
  const text = reply.content
    .flatMap((c) => (c.type === "text" ? [c.text] : []))
    .join("\n")
    .trim();
  if (reply.stopReason !== "stop" || !text) {
    throw new ContextOpError("model_failed", "the model could not write the brief");
  }
  return parseHandoff(text, goal?.trim() || undefined);
}
