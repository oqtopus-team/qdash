/**
 * The routes about a chat's model context: `/chat/context` (how full it is),
 * `/chat/compact` (compact it now), and `/chat/handoff` (a brief that starts a
 * new chat). Reading and handing off open the store without a writer, so they
 * also answer while a turn of the store runs; a compaction holds the store
 * like a fork does.
 */
import type { IncomingMessage, ServerResponse } from "node:http";

import { CONTEXT_REFUSAL_STATUS, ContextOpError } from "../chat/context-ops.ts";
import type { ContextRequest } from "../chat/session-api.ts";
import { claimStore, readableStore } from "../chat/store-identity.ts";
import { requestQDashAuth } from "./auth.ts";
import { readJsonBody, sendJson } from "./http.ts";
import {
  asStoreReader,
  requestTarget,
  STALE_STORE,
  storeBusy,
  type RequestTarget,
  type ServerContext,
  type StoreFields,
} from "./stores.ts";

interface ContextBody extends StoreFields {
  owner_id?: string;
  conversation_id?: string;
  /** The chat's default model, used only while its conversation has none of its own. */
  model?: { provider?: unknown; name?: unknown };
}

interface CompactBody extends ContextBody {
  /** What the summary should focus on, as the user typed it after `/compact`. */
  instructions?: unknown;
}

interface HandoffBody extends ContextBody {
  /** What the new chat should focus on. */
  goal?: unknown;
}

/**
 * Longest focus or goal text accepted, in Unicode code points: the unit the API's
 * Pydantic `max_length` counts, so an emoji counts once, not as two UTF-16 units.
 */
export const MAX_FOCUS_CHARS = 2_000;

/** A focus or goal the user typed, trimmed; undefined when unset or blank, null when invalid. */
export function focusText(value: unknown): string | undefined | null {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "string" || Array.from(value).length > MAX_FOCUS_CHARS) return null;
  return value.trim() || undefined;
}

/**
 * The chat a context request names and the runtime request for it, or
 * undefined after a reply was sent (a malformed body, no credentials, or a
 * store of an earlier incarnation).
 */
function contextRequest(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
  body: ContextBody,
): { target: RequestTarget; request: ContextRequest } | undefined {
  if (!body.owner_id || !body.conversation_id) {
    sendJson(res, 400, {
      error: "owner_id and conversation_id are required",
      reason: "invalid_request",
    });
    return undefined;
  }
  try {
    requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return undefined;
  }
  const target = requestTarget(ctx, body.owner_id, body.conversation_id, body);
  if (!target) {
    sendJson(res, 400, {
      error: "store_conversation_id is not a conversation ID",
      reason: "invalid_request",
    });
    return undefined;
  }
  const model = body.model;
  const request: ContextRequest = {
    ownerId: body.owner_id,
    sessionId: body.conversation_id,
    ...target.store,
    ...(typeof model?.provider === "string" && typeof model.name === "string"
      ? { provider: model.provider, modelName: model.name }
      : {}),
  };
  return { target, request };
}

/** Reply to a refused context operation; false for any other error, which the caller rethrows. */
function sendRefusal(res: ServerResponse, error: unknown): boolean {
  if (!(error instanceof ContextOpError)) return false;
  sendJson(res, CONTEXT_REFUSAL_STATUS[error.reason], {
    error: error.message,
    reason: error.reason,
  });
  return true;
}

/**
 * Answer a read of the store `target` names with what `read` returns, as a reader of
 * the store (see `ServerContext.readers`), so no removal runs meanwhile and the read
 * never creates a removed store again. Refused while the store is being removed, and
 * for an earlier incarnation of it.
 */
async function readStore(
  ctx: ServerContext,
  target: RequestTarget,
  res: ServerResponse,
  read: () => Promise<object>,
): Promise<void> {
  try {
    const result = await asStoreReader(ctx, target.key, async () => {
      // Checked as a reader: a removal cannot retire the generation after this.
      if (!readableStore(target.path, target.generation)) return undefined;
      return read();
    });
    if (!result) sendJson(res, 409, storeBusy({ kind: "delete" }));
    else if (!result.value) sendJson(res, 409, STALE_STORE);
    else sendJson(res, 200, result.value);
  } catch (error) {
    if (!sendRefusal(res, error)) throw error;
  }
}

/**
 * How full a chat's model context is: estimated tokens against the model's
 * window, active messages, and its compactions. Read-only; a chat without a
 * store yet has an empty context.
 */
export async function handleContext(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<ContextBody>(req, ctx.config.maxBodyBytes);
  const resolved = contextRequest(ctx, req, res, body);
  if (!resolved) return;
  const { target, request } = resolved;
  await readStore(ctx, target, res, () => ctx.runtime.contextSnapshot(request));
}

/**
 * Compact a chat's context now, at the user's request, with `instructions`
 * as the summary's extra focus. Refused (`409`) while anything holds the
 * store, so never while a turn of the chat or of a branch of it runs; the
 * store is held for the whole compaction, so no turn starts meanwhile.
 */
export async function handleCompact(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<CompactBody>(req, ctx.config.maxBodyBytes);
  const instructions = focusText(body.instructions);
  if (instructions === null) {
    sendJson(res, 400, {
      error: `instructions must be text of at most ${MAX_FOCUS_CHARS} characters`,
      reason: "invalid_request",
    });
    return;
  }
  const resolved = contextRequest(ctx, req, res, body);
  if (!resolved) return;
  const { target, request } = resolved;
  const auth = requestQDashAuth(req.headers);
  const hold = ctx.stores.get(target.key);
  if (hold) {
    sendJson(res, 409, {
      error:
        hold.kind === "chat"
          ? "This chat or one of its branches is answering. Try again when it has finished."
          : storeBusy(hold).error,
      reason: "busy",
    });
    return;
  }
  ctx.stores.set(target.key, { kind: "compact" });
  try {
    if (claimStore(target.path, target.generation, false) === "stale") {
      sendJson(res, 409, STALE_STORE);
      return;
    }
    const result = await ctx.runtime.compactSession(
      { ...request, ...(instructions ? { instructions } : {}) },
      auth,
    );
    sendJson(res, 200, result);
  } catch (error) {
    if (!sendRefusal(res, error)) throw error;
  } finally {
    ctx.stores.delete(target.key);
  }
}

/**
 * A handoff brief to continue a chat in a new one, focused on `goal`. Reads
 * the chat without a writer and changes nothing in it; the brief is the new
 * chat's first message, which the user reviews before sending.
 */
export async function handleHandoff(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<HandoffBody>(req, ctx.config.maxBodyBytes);
  const goal = focusText(body.goal);
  if (goal === null) {
    sendJson(res, 400, {
      error: `goal must be text of at most ${MAX_FOCUS_CHARS} characters`,
      reason: "invalid_request",
    });
    return;
  }
  const resolved = contextRequest(ctx, req, res, body);
  if (!resolved) return;
  const { target, request } = resolved;
  await readStore(ctx, target, res, () =>
    ctx.runtime.handoffBrief({ ...request, ...(goal ? { goal } : {}) }),
  );
}
