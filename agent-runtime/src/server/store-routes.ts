/** The routes that hold a chat store whole: `/chat/abort`, `/chat/branch`, and `DELETE /session`. */
import type { IncomingMessage, ServerResponse } from "node:http";

import {
  ROOT_CONVERSATION_ID,
  type ConversationId,
  type EntryId,
} from "@earendil-works/pi-durable";

import { BRANCH_REFUSAL_STATUS, BranchError, parseDurableId } from "../chat/branch.ts";
import { claimStore } from "../chat/store-identity.ts";
import { stopStoredConversation } from "../chat/stored-stop.ts";
import { BACKGROUND_CONTEXT } from "../runtime.ts";
import { requestQDashAuth } from "./auth.ts";
import { readJsonBody, sendJson } from "./http.ts";
import {
  activeFor,
  generationOf,
  requestTarget,
  STALE_STORE,
  storeBusy,
  storeKey,
  type ServerContext,
  type StoreFields,
} from "./stores.ts";

interface DeleteSessionBody extends StoreFields {
  owner_id?: string;
  conversation_id?: string;
}

interface AbortBody extends DeleteSessionBody {
  /**
   * When no turn of the chat runs, also stop the work the store holds for it
   * from before a restart (see stored-stop.ts). QDash's API asks this for a
   * deleted chat only, whose work no later turn would recover.
   */
  include_stored?: boolean;
  /**
   * Stop only the turn this request ID started: a stop that arrives after that turn
   * ended never stops a newer turn of the chat.
   */
  turn_request_id?: string;
}

interface BranchBody {
  owner_id?: string;
  store_session_id?: string;
  store_generation?: string;
  /** The conversation branched from; unset, the root. */
  source_conversation_id?: string;
  /** The answer's durable entry ID, as the chat stream reported it. */
  entry_id?: string;
  /** The QDash session the branch is for; the same one again returns the same branch. */
  target_session_id?: string;
}

/**
 * Stop the turn a conversation is running, at the user's request.
 *
 * A dropped connection alone never cancels durable work (see handleChat), so
 * the chat's Stop button calls this explicitly. The turn then settles as
 * aborted and the next message can start a new one.
 *
 * With `include_stored`, a chat no turn runs has the work the store holds for
 * it from before a restart stopped (see stored-stop.ts), while the request
 * holds the store: `200` once stopped, `404` when there is none. It needs the
 * user's QDash credentials, like every request that opens a store.
 */
export async function handleAbortChat(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<AbortBody>(req, ctx.config.maxBodyBytes);
  if (!body.owner_id || !body.conversation_id) {
    sendJson(res, 400, { error: "owner_id and conversation_id are required" });
    return;
  }
  const target = requestTarget(ctx, body.owner_id, body.conversation_id, body);
  if (!target) {
    sendJson(res, 400, { error: "store_conversation_id is not a conversation ID" });
    return;
  }
  // Only this exact chat's turn: a stop never reaches another branch of the store.
  // From the moment the turn holds the store, also before its input is
  // admitted: the turn applies the stop once it is (see ActiveChat.stop).
  const active = activeFor(ctx, target);
  if (active && body.turn_request_id && active.turnRequestId !== body.turn_request_id) {
    sendJson(res, 404, { error: "the named turn is not running" });
    return;
  }
  if (active) {
    await active.stop(BACKGROUND_CONTEXT);
    sendJson(res, 200, { aborted: true });
    return;
  }
  if (body.include_stored !== true) {
    sendJson(res, 404, { error: "conversation is not running" });
    return;
  }
  try {
    requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }
  const hold = ctx.stores.get(target.key);
  if (hold) {
    // A turn of this chat in a newer incarnation of the store: the one named is gone.
    if (
      hold.kind === "chat" &&
      hold.active.target?.sessionId === target.chat.sessionId &&
      hold.active.target.conversation === target.chat.conversation
    ) {
      sendJson(res, 404, { error: "conversation is not running" });
      return;
    }
    sendJson(res, 409, storeBusy(hold));
    return;
  }
  ctx.stores.set(target.key, { kind: "stop" });
  try {
    // Held: nothing creates, opens, or removes the store meanwhile.
    if (claimStore(target.path, target.generation, false) !== "ok") {
      sendJson(res, 404, { error: "conversation is not running" });
      return;
    }
    const { harness, close } = await ctx.runtime.openStoreForCleanup(
      body.owner_id,
      target.store.storeSessionId ?? body.conversation_id,
    );
    let stopped;
    try {
      stopped = await stopStoredConversation(
        harness,
        target.store.conversationId ?? ROOT_CONVERSATION_ID,
        BACKGROUND_CONTEXT,
        ctx.config.storedStopSettleMs,
      );
    } finally {
      await close();
    }
    if (stopped === "none") {
      sendJson(res, 404, { error: "conversation is not running" });
      return;
    }
    sendJson(res, 200, { aborted: true, settled: stopped === "settled" });
  } finally {
    ctx.stores.delete(target.key);
  }
}

/**
 * Remove a store and its workspace after the last QDash session that uses it
 * has been deleted: `store_session_id`, or `conversation_id` for a chat that
 * was never branched. QDash's API decides when that is; the runtime only
 * refuses while the store is held. Only the incarnation `store_generation`
 * names is removed (see store-identity.ts): a request that arrives after the
 * chat was created again under the same ID removes nothing, and says so.
 */
export async function handleDeleteSession(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<DeleteSessionBody>(req, ctx.config.maxBodyBytes);
  const storeSessionId = body.store_session_id || body.conversation_id;
  if (!body.owner_id || !storeSessionId) {
    sendJson(res, 400, { error: "owner_id and conversation_id are required" });
    return;
  }
  const generation = generationOf(body.store_generation);
  const key = storeKey(body.owner_id, storeSessionId);
  const hold = ctx.stores.get(key);
  if (hold) {
    // A turn of a newer incarnation of the store holds it: the one named is gone already.
    if (
      hold.kind === "chat" &&
      generation !== undefined &&
      hold.active.target?.generation !== generation
    ) {
      sendJson(res, 200, { deleted: true, outcome: "stale" });
      return;
    }
    sendJson(
      res,
      409,
      hold.kind === "chat" ? { error: "conversation is still running" } : storeBusy(hold),
    );
    return;
  }
  if (ctx.readers.has(key)) {
    sendJson(res, 409, {
      error: "This chat's context is being read. Try again in a moment.",
      reason: "store_busy",
    });
    return;
  }
  ctx.stores.set(key, { kind: "delete" });
  let outcome;
  try {
    // Checked and removed while held: no request creates or opens the store in between.
    outcome = await ctx.runtime.deleteSessionState(body.owner_id, storeSessionId, generation);
  } finally {
    ctx.stores.delete(key);
  }
  if (outcome === "stale" && generation === undefined) {
    sendJson(res, 409, STALE_STORE);
    return;
  }
  // `stale`: the store is a newer incarnation; the one named was removed before.
  sendJson(res, 200, { deleted: true, outcome });
}

/**
 * Branch a chat at one of its answers: fork the conversation in the chat's
 * store (see branch.ts). The store is held for the whole open, fork, and close,
 * so no turn of the chat or of another branch, no other fork, and no deletion
 * runs meanwhile, and nothing is scheduled. Idempotent by `target_session_id`.
 */
export async function handleBranch(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<BranchBody>(req, ctx.config.maxBodyBytes);
  const at = parseDurableId<EntryId>(body.entry_id);
  const hasSource =
    body.source_conversation_id !== undefined && body.source_conversation_id !== null;
  const source = hasSource
    ? parseDurableId<ConversationId>(body.source_conversation_id)
    : undefined;
  if (
    !body.owner_id ||
    !body.store_session_id ||
    !body.target_session_id ||
    at === undefined ||
    (hasSource && source === undefined)
  ) {
    sendJson(res, 400, {
      error: "owner_id, store_session_id, target_session_id and a durable entry_id are required",
      reason: "invalid_request",
    });
    return;
  }
  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }
  const key = storeKey(body.owner_id, body.store_session_id);
  const hold = ctx.stores.get(key);
  if (hold) {
    const busy = storeBusy(hold);
    sendJson(res, 409, {
      error:
        hold.kind === "chat"
          ? "This chat or one of its branches is answering. Try again when it has finished."
          : busy.error,
      reason: "busy",
    });
    return;
  }
  ctx.stores.set(key, { kind: "branch" });
  try {
    if (
      claimStore(
        ctx.runtime.storePath(body.owner_id, body.store_session_id),
        generationOf(body.store_generation),
        false,
      ) === "stale"
    ) {
      sendJson(res, 409, STALE_STORE);
      return;
    }
    const result = await ctx.runtime.forkSession(
      {
        ownerId: body.owner_id,
        storeSessionId: body.store_session_id,
        ...(source === undefined ? {} : { sourceConversationId: source }),
        at,
        targetSessionId: body.target_session_id,
      },
      auth,
    );
    sendJson(res, 200, { conversation_id: String(result.conversationId), created: result.created });
  } catch (error) {
    if (error instanceof BranchError) {
      sendJson(res, BRANCH_REFUSAL_STATUS[error.reason], {
        error: error.message,
        reason: error.reason,
      });
      return;
    }
    throw error;
  } finally {
    ctx.stores.delete(key);
  }
}
