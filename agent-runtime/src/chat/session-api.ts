/**
 * The request and session shapes `SharedRuntime` (runtime.ts) exchanges with the server and
 * the chat turn, and the small helpers they share. runtime.ts re-exports all of them.
 */
import { createHash } from "node:crypto";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { ImageContent, TextContent } from "@earendil-works/pi-ai";
import {
  AssistantEntry,
  ToolResultEntry,
  type Conversation,
  type ConversationId,
  type EntryId,
  type Harness as DurableHarness,
} from "@earendil-works/pi-durable";
import { fitImages } from "@earendil-works/pi-durable/images/fit";
import type { ImageLimits, ImageProcessor } from "@earendil-works/pi-durable/tools";

import type { PageContext } from "../context/page-context.ts";
import { buildUserInstructionsSection } from "../context/prompt.ts";
import type { ApprovalRequest, QDashWriteTools } from "../durable/durable-tools.ts";
import { USER_PREFERENCES_SECTION } from "./chat-registry.ts";
import { isUserMessage } from "./chat-control.ts";

export type ThinkingLevel = "off" | "minimal" | "low" | "medium" | "high";

/**
 * Where a chat's durable state lives: the store (one SQLite file and one
 * workspace per owner and store session) and the conversation in it. A chat
 * that was never branched uses its own session ID as the store and the root
 * conversation; a branch uses the store of the chat it was branched from and
 * its own conversation. QDash's API resolves both from the chat session it
 * stored, never from what a browser sends.
 */
export interface StoreTarget {
  /** The store's session ID; unset, the chat's own `sessionId`. */
  storeSessionId?: string;
  /** The branch conversation in the store; unset, the root conversation. */
  conversationId?: ConversationId;
}

export interface SessionRequest extends StoreTarget {
  ownerId: string;
  sessionId: string;
  requestId?: string;
  message: string;
  provider?: string;
  modelName?: string;
  thinkingLevel?: ThinkingLevel;
  images?: Array<{ type: "image"; data: string; mimeType: string }>;
  /** The user's own chat instructions from QDash; a chat only, never an evaluation. */
  userInstructions?: string;
  /** What the user has open in QDash while chatting from the sidebar; rebuilt every turn. */
  pageContext?: PageContext;
  /** Offer no QDash write tool this turn (a read-only post-run triage); see buildQDashExtension. */
  readOnly?: boolean;
}

/** What `chatSystemPrompt` returns. */
export interface ChatSystemPrompt {
  system_prompt: string;
  /** The user's preferences section, or null when they set none. */
  user_preferences: string | null;
  /** Tools offered to the chat; their descriptions travel with the request, not in this text. */
  tools: string[];
}

/** The system prompt a chat receives, with the user's preferences as the harness tags them. */
export function chatSystemPromptOf(
  systemPrompt: string,
  toolNames: readonly string[],
  userInstructions?: string,
): ChatSystemPrompt {
  const preferences = buildUserInstructionsSection(userInstructions);
  return {
    system_prompt: systemPrompt,
    user_preferences: preferences
      ? `<${USER_PREFERENCES_SECTION}>\n${preferences}\n</${USER_PREFERENCES_SECTION}>`
      : null,
    tools: [...toolNames].sort(),
  };
}

export interface OpenDurableSession {
  harness: DurableHarness;
  conversation: Conversation;
  writeTools: QDashWriteTools;
  /** Fit user-attached images to the session model's limits before committing them. */
  fitInputContent?(
    content: readonly (TextContent | ImageContent)[],
  ): Promise<(TextContent | ImageContent)[]>;
  close(): Promise<void>;
}

/**
 * Fit user-attached images to the active model's limits before committing them
 * to the durable transcript. Notes (resize, format conversion, or omission of
 * an unreadable image) are appended as text so the model knows what changed.
 */
export async function fitInputContent(
  content: readonly (TextContent | ImageContent)[],
  limits: ImageLimits,
  processor: ImageProcessor,
): Promise<(TextContent | ImageContent)[]> {
  const fitted = await fitImages(content, limits, processor);
  if (fitted.kind === "unchanged") return [...content];
  return fitted.notes.length > 0
    ? [...fitted.content, { type: "text", text: fitted.notes.join("\n") }]
    : fitted.content;
}

/** A branch to fork: the source conversation of a store, the answer, and the QDash session it is for. */
export interface BranchRequest {
  ownerId: string;
  storeSessionId: string;
  /** The conversation the user branches from; unset, the root. */
  sourceConversationId?: ConversationId;
  at: EntryId;
  /** The QDash session the branch belongs to; the same one again returns the same branch. */
  targetSessionId: string;
}

/**
 * A chat whose context is read, compacted, or handed off. The model is the
 * chat's default, used only while its conversation has none of its own.
 */
export interface ContextRequest extends StoreTarget {
  ownerId: string;
  sessionId: string;
  provider?: string;
  modelName?: string;
}

/** Return a stable non-identifying filename for one user's QDash session. */
export function sessionStorageName(ownerId: string, sessionId: string): string {
  return `${createHash("sha256").update(ownerId).update("\0").update(sessionId).digest("hex")}.sqlite`;
}
/**
 * The write call the user is deciding on, if `id` names one still pending.
 *
 * Only an approval requested since the last user message counts: once the
 * decision has been submitted it is a user entry, so a replayed or stale
 * decision cannot run the operation a second time.
 */
export async function pendingApproval(
  conversation: Conversation,
  id: string,
): Promise<ApprovalRequest | undefined> {
  const view = await conversation.context(BACKGROUND_CONTEXT);
  for (let i = view.entries.length - 1; i >= 0; i--) {
    const entry = view.entries[i];
    if (isUserMessage(entry)) return undefined;
    if (!ToolResultEntry.is(entry)) continue;
    const details = entry.model?.[0]?.role === "toolResult" ? entry.model[0].details : undefined;
    const approval = (details as { approval?: ApprovalRequest } | undefined)?.approval;
    if (approval?.id === id) return approval;
  }
  return undefined;
}

/** Read the concatenated text blocks of a durable answer entry. */
export async function answerText(conversation: Conversation, answerId: EntryId): Promise<string> {
  const entry = await conversation.commit(
    (transaction) => transaction.entry(AssistantEntry, answerId),
    BACKGROUND_CONTEXT,
  );
  const message = entry?.model?.[0];
  if (message?.role !== "assistant") return "";
  return message.content
    .filter((block) => block.type === "text")
    .map((block) => (block.type === "text" ? block.text : ""))
    .join("");
}
