/** The steer routes: `/chat/steer` sends a message into a running turn; `/chat/steer/status` says where one landed. */
import type { IncomingMessage, ServerResponse } from "node:http";

import type { SteerOutcome } from "../chat/chat-control.ts";
import { fenceSteer } from "../chat/store-identity.ts";
import { requestQDashAuth } from "./auth.ts";
import { readJsonBody, sendJson } from "./http.ts";
import {
  activeFor,
  requestTarget,
  type RequestTarget,
  type ServerContext,
  type StoreFields,
} from "./stores.ts";

interface SteerBody extends StoreFields {
  owner_id?: string;
  conversation_id?: string;
  request_id?: string;
  message?: string;
  /** The request ID of the chat turn the steer was sent to; only that turn admits it. */
  turn_request_id?: string;
}

/** The wire form of a steer outcome. */
function steerJson(outcome: SteerOutcome): Record<string, unknown> {
  switch (outcome.status) {
    case "applied":
      return {
        status: "applied",
        submission_id: outcome.submissionId,
        entry_id: String(outcome.entryId),
      };
    case "queued":
      return { status: "queued", submission_id: outcome.submissionId };
    case "withdrawn":
      return { status: "withdrawn", submission_id: outcome.submissionId, reason: outcome.reason };
    case "rejected":
      return { status: "rejected", reason: outcome.reason };
    case "not_found":
      return { status: "not_found" };
  }
}

interface SteerRequest {
  ownerId: string;
  conversationId: string;
  requestId: string;
  projectId: string | undefined;
  target: RequestTarget;
  /** Names the steer within its chat: project and request ID. */
  fenceKey: string;
}

/** The fields every steer route takes, or a reply already sent for a bad request. */
function steerRequest(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
  body: SteerBody,
): SteerRequest | undefined {
  if (!body.owner_id || !body.conversation_id || !body.request_id) {
    sendJson(res, 400, { error: "owner_id, conversation_id and request_id are required" });
    return undefined;
  }
  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return undefined;
  }
  const target = requestTarget(ctx, body.owner_id, body.conversation_id, body);
  if (!target) {
    sendJson(res, 400, { error: "store_conversation_id is not a conversation ID" });
    return undefined;
  }
  // Only the turn of this exact chat: another branch of the store runs its own conversation.
  const active = activeFor(ctx, target);
  if (active && active.projectId !== auth.projectId) {
    sendJson(res, 403, { error: "the running answer belongs to another project" });
    return undefined;
  }
  return {
    ownerId: body.owner_id,
    conversationId: body.conversation_id,
    requestId: body.request_id,
    projectId: auth.projectId,
    target,
    fenceKey: `${auth.projectId ?? ""}\0${body.request_id}`,
  };
}

/** Where a steer stands in the durable store, or a reply already sent when it cannot say. */
async function storedSteer(
  ctx: ServerContext,
  res: ServerResponse,
  request: SteerRequest,
): Promise<SteerOutcome | undefined> {
  let receipt: SteerOutcome | "wrong_project";
  try {
    receipt = await ctx.runtime.steerReceipt(
      request.ownerId,
      request.conversationId,
      request.projectId,
      request.requestId,
      request.target.store,
    );
  } catch (error) {
    console.warn("[agent-runtime] could not read a steer receipt:", error);
    sendJson(res, 503, { error: "the conversation's store could not be read" });
    return undefined;
  }
  if (receipt === "wrong_project") {
    sendJson(res, 403, { error: "the message belongs to another project" });
    return undefined;
  }
  return receipt;
}

/**
 * Steer the turn a conversation is running with a message the user sent while
 * the answer was written.
 *
 * The steer goes to the harness the turn already has open, with that turn's
 * QDash credentials; it never opens the store a second time. It must come for
 * the same owner (the run key) and the same QDash project. When nothing runs
 * any more it is refused, so the user sends it as a new message instead of it
 * silently starting a run. A request ID already admitted, also by a turn that
 * ended or before a restart, reports that steer from the durable store.
 */
export async function handleSteer(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<SteerBody>(req, ctx.config.maxBodyBytes);
  const message = typeof body.message === "string" ? body.message.trim() : "";
  const turnRequestId = typeof body.turn_request_id === "string" ? body.turn_request_id : "";
  if (!message || !turnRequestId) {
    sendJson(res, 400, {
      error: "owner_id, conversation_id, request_id, turn_request_id and message are required",
    });
    return;
  }
  const request = steerRequest(ctx, req, res, body);
  if (!request) return;
  const active = activeFor(ctx, request.target);
  // Only the turn the steer was sent to admits it, and only until a status
  // lookup said it was not sent (see ActiveChat.admits).
  let outcome: SteerOutcome = active?.admits(turnRequestId, request.fenceKey)
    ? await active.steer(request.requestId, message)
    : { status: "rejected", reason: "idle" };
  if (outcome.status === "rejected") {
    // A submit of the same request ID still in flight lands in the store first.
    await active?.drain();
    const stored = await storedSteer(ctx, res, request);
    if (!stored) return;
    if (stored.status !== "not_found") outcome = stored;
  }
  sendJson(res, outcome.status === "rejected" ? 409 : 200, steerJson(outcome));
}

/**
 * Where a steer stands, without sending it: it opens no harness, so it never
 * admits a steer or starts a run (SQLite may still lock the store briefly; a
 * lock held too long is a 503, never `not_found`). The chat asks after its
 * stream ended (stopped, or the connection dropped) before it saw where the
 * steer landed.
 *
 * `not_found` is final. A steer is admitted only by the turn it was sent to
 * (`turn_request_id`), and every turn has its own request ID. The same turn
 * may be requested again with that ID (a retry, or after a restart, to
 * recover it), so before it reads, the lookup fences the steer: durably,
 * beside the store (store-identity.ts `fenceSteer`), which every request of
 * the turn checks before it admits a steer, and in the turn running now.
 * A steer request still on its way then cannot admit it after the chat was
 * told it was not sent. The fence is written before the read whatever the
 * read finds: a steer the store already holds is reported from there anyway.
 */
export async function handleSteerStatus(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<SteerBody>(req, ctx.config.maxBodyBytes);
  const request = steerRequest(ctx, req, res, body);
  if (!request) return;
  // Fence before reading, and let submits already in flight finish, so none lands after the read.
  try {
    fenceSteer(request.target.path, request.target.chat.conversation, request.fenceKey);
  } catch (error) {
    console.warn("[agent-runtime] could not fence a steer:", error);
    sendJson(res, 503, { error: "the conversation's store could not be written" });
    return;
  }
  const active = activeFor(ctx, request.target);
  active?.fence(request.fenceKey);
  await active?.drain();
  const stored = await storedSteer(ctx, res, request);
  if (!stored) return;
  sendJson(res, 200, steerJson(stored));
}
