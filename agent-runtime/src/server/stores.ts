/** The state the HTTP routes share: what holds each chat store, and the chat a request names. */
import type { ConversationId } from "@earendil-works/pi-durable";

import { parseDurableId } from "../chat/branch.ts";
import type { ActiveChat, ChatTarget } from "../chat/chat-control.ts";
import type { TurnTiming } from "../chat/chat-turn.ts";
import type { TurnFeed } from "../chat/turn-feed.ts";
import type { SharedRuntime, StoreTarget } from "../runtime.ts";

/** Settings the routes read, from the environment when the server starts (see server.ts). */
export interface ServerConfig {
  maxBodyBytes: number;
  chatTiming: TurnTiming;
  /** How long a stop of a chat whose work only the store remembers waits for that work to end. */
  storedStopSettleMs: number;
}

/** What every route handler works with: the runtime, the store holds, and the settings. */
export interface ServerContext {
  runtime: SharedRuntime;
  stores: Map<string, StoreHold>;
  /**
   * Reads in flight by store (`/chat/context`, `/chat/handoff`). A reader opens the store
   * without a hold, beside a turn, so a removal checks this instead: it refuses while a
   * read runs, and a read never starts during a removal. Without it a read that opened a
   * store just removed would create it again, empty.
   */
  readers: Map<string, number>;
  config: ServerConfig;
  /** Planner-less evaluations in flight, for /health. */
  load: { evaluating: number };
}

/**
 * Where a request's chat lives, resolved by QDash's API from the chat session it
 * stored: the store's session ID (unset, the chat's own) and the branch
 * conversation in it (unset, the root).
 */
export interface StoreFields {
  store_session_id?: string;
  store_conversation_id?: string;
  /**
   * The incarnation of the store the request is about (see store-identity.ts):
   * QDash's API gives each one its own. Unset, a legacy request, which reaches
   * only a store without a generation.
   */
  store_generation?: string;
}

/**
 * What holds each store, by owner and store session: a chat turn, a branch being
 * forked, or a deletion. One open writer per SQLite store: a store holds a chat
 * and every branch of it, so a turn of one branch, a fork, and a deletion of the
 * store wait for each other (`409`). A steer and a stop reach a turn through its
 * hold only when they name the turn's exact chat (`ActiveChat.runs`).
 */
export type StoreHold =
  | {
      kind: "chat";
      active: ActiveChat;
      feed: TurnFeed;
      /** The turn adds no message of its own: a continue. */
      continuing: boolean;
      startedAt: number;
      /** Where the turn starts in the saved transcript, as its window sent it (see TurnStart). */
      turnStart: TurnStart | null;
    }
  | { kind: "branch" }
  | { kind: "compact" }
  | { kind: "delete" }
  | { kind: "stop" };

/**
 * Where a chat turn starts in the transcript QDash saves: how many messages precede it,
 * and a fingerprint the window that sent the turn computed. Opaque here: it is kept with
 * the running turn and reported to the user's other windows (`/chat/active`), which follow
 * the turn only from a saved transcript holding that start.
 */
export type TurnStart = { index: number; digest: string };

export function parseTurnStart(raw: unknown): TurnStart | null {
  if (!raw || typeof raw !== "object") return null;
  const { index, digest } = raw as { index?: unknown; digest?: unknown };
  if (typeof index !== "number" || !Number.isInteger(index) || index < 0) return null;
  if (typeof digest !== "string" || !/^[0-9a-f]{16}$/.test(digest)) return null;
  return { index, digest };
}

export function storeKey(ownerId: string, storeSessionId: string): string {
  return `${ownerId}\0${storeSessionId}`;
}

/** The chat a request names: its QDash session, and its store and conversation there. */
export interface RequestTarget {
  chat: ChatTarget;
  store: StoreTarget;
  key: string;
  /** The store's SQLite file. */
  path: string;
  generation: string | undefined;
}

/** The store generation a request names, or undefined for a legacy request. */
export function generationOf(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

/** The target of a request, or undefined when its durable conversation ID is malformed. */
export function requestTarget(
  ctx: ServerContext,
  ownerId: string,
  sessionId: string,
  body: StoreFields,
): RequestTarget | undefined {
  const storeSessionId =
    typeof body.store_session_id === "string" && body.store_session_id
      ? body.store_session_id
      : sessionId;
  let conversationId;
  if (body.store_conversation_id !== undefined && body.store_conversation_id !== null) {
    conversationId = parseDurableId<ConversationId>(body.store_conversation_id);
    if (conversationId === undefined) return undefined;
  }
  const generation = generationOf(body.store_generation);
  return {
    chat: {
      sessionId,
      conversation: conversationId === undefined ? "root" : String(conversationId),
      ...(generation === undefined ? {} : { generation }),
    },
    store: { storeSessionId, ...(conversationId === undefined ? {} : { conversationId }) },
    key: storeKey(ownerId, storeSessionId),
    path: ctx.runtime.storePath(ownerId, storeSessionId),
    generation,
  };
}

/** The turn running exactly this chat, if one does. */
export function activeFor(ctx: ServerContext, target: RequestTarget): ActiveChat | undefined {
  const hold = ctx.stores.get(target.key);
  return hold?.kind === "chat" && hold.active.runs(target.chat) ? hold.active : undefined;
}

/**
 * Run `read` as a reader of the store `key` (see `ServerContext.readers`), or return
 * undefined without running it while the store is being removed.
 */
export async function asStoreReader<T>(
  ctx: ServerContext,
  key: string,
  read: () => Promise<T>,
): Promise<{ value: T } | undefined> {
  if (ctx.stores.get(key)?.kind === "delete") return undefined;
  // Counted before any await: a removal that starts afterwards sees it.
  ctx.readers.set(key, (ctx.readers.get(key) ?? 0) + 1);
  try {
    return { value: await read() };
  } finally {
    const left = (ctx.readers.get(key) ?? 1) - 1;
    if (left > 0) ctx.readers.set(key, left);
    else ctx.readers.delete(key);
  }
}

/** Why a store is held, for a `409` to a request about another of its chats. */
export function storeBusy(hold: StoreHold): { error: string; reason: "store_busy" } {
  const error =
    hold.kind === "chat"
      ? "Another branch of this chat is answering. Wait for it to finish, or stop it, and try again."
      : hold.kind === "branch"
        ? "A branch of this chat is being created. Try again in a moment."
        : hold.kind === "compact"
          ? "This chat's context is being compacted. Try again in a moment."
          : hold.kind === "stop"
            ? "A deleted branch of this chat is being stopped. Try again in a moment."
            : "This chat is being deleted.";
  return { error, reason: "store_busy" };
}

/** The reply to a request about an incarnation of the store that is gone. */
export const STALE_STORE = {
  error:
    "This chat's runtime state belongs to an earlier chat of the same ID. Reload the chat and try again.",
  reason: "stale_store",
} as const;
