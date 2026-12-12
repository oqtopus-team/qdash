/** The chat-turn routes: `/chat` (start, continue, or reattach to a turn) and `/chat/active`. */
import type { IncomingMessage, ServerResponse } from "node:http";

import { BRANCH_REFUSAL_STATUS, BranchError } from "../chat/branch.ts";
import { ActiveChat } from "../chat/chat-control.ts";
import {
  runChatTurn,
  toImageContent,
  type ImageBody,
  type TurnResponse,
} from "../chat/chat-turn.ts";
import { claimStore, steerFenced } from "../chat/store-identity.ts";
import { TurnFeed } from "../chat/turn-feed.ts";
import { parsePageContext } from "../context/page-context.ts";
import { encodeLine, type NdjsonEvent } from "../presentation/events.ts";
import {
  acceptsPresentation,
  PRESENTATION_CONTENT_TYPE,
  streamEncoder,
} from "../presentation/presentation.ts";
import { BACKGROUND_CONTEXT, type SessionRequest } from "../runtime.ts";
import { requestQDashAuth } from "./auth.ts";
import { readJsonBody, sendJson } from "./http.ts";
import {
  parseTurnStart,
  requestTarget,
  STALE_STORE,
  storeBusy,
  type ServerContext,
  type StoreFields,
} from "./stores.ts";

interface ChatBody extends StoreFields {
  owner_id?: string;
  conversation_id?: string;
  request_id?: string;
  message?: string;
  /** Replaces `message` when the conversation is new: an opening QDash wrote in full (an investigation). */
  initial_message?: string;
  /**
   * Goes before `message` when the conversation is new: a task result's context. The runtime
   * appends the user's message itself, after expanding a `/skill:name` command it starts with.
   */
  initial_context?: string;
  model?: { provider?: string; name?: string };
  thinking_level?: SessionRequest["thinkingLevel"];
  /** Figures attached to this turn's message. */
  images?: ImageBody[];
  /** Figures of the opening context; attached only when the conversation is new. */
  initial_images?: ImageBody[];
  /** The user's decision on a write call the previous turn asked approval for. */
  approval?: { id?: string; approve?: boolean };
  /** The user's own chat instructions, set in QDash's Settings. */
  user_instructions?: string;
  /** What the user has open in QDash: the page, and on the Workflow editor the flow's current code. */
  page_context?: unknown;
  /**
   * Offer no QDash write tool this turn: no reviewed write (even approved) and no session-granted write (even in an
   * `auto` agent session), so the turn can never dispatch a measurement. Set for a read-only post-run triage.
   */
  read_only?: boolean;
  /**
   * Continue the conversation's last run, which ended without an answer, instead of sending `message`: no user
   * message is added. Refused while something runs, after an answer, or while a question, an approval, or a proposed
   * edit waits for the user.
   */
  continue?: boolean;
  /**
   * Reattach to the turn `request_id` started, after its stream dropped: never submit anything. While the turn runs,
   * the request gets the turn's events from its start (see turn-feed.ts); after it ended, the turn's answer is read
   * from the store. A request ID the store has never seen is `404` with `reason: "turn_not_found"`.
   */
  reattach?: boolean;
  /** Where the turn starts in the transcript QDash saves (see TurnStart); reported, never interpreted. */
  turn_start?: unknown;
}

/** Open or recover a durable conversation and wait for one idempotent input, or a continue. */
export async function handleChat(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<ChatBody>(req, ctx.config.maxBodyBytes);
  const ownerId = body.owner_id;
  const conversationId = body.conversation_id;
  const continuing = body.continue === true;
  // A reattach sends nothing: it only names the turn by its request ID.
  const reattach = body.reattach === true;
  if (
    !ownerId ||
    !conversationId ||
    (!continuing && !reattach && typeof body.message !== "string")
  ) {
    sendJson(res, 400, {
      error: "owner_id, conversation_id and message are required",
    });
    return;
  }
  if (continuing && body.approval) {
    sendJson(res, 400, { error: "a continue cannot carry an approval decision" });
    return;
  }

  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }

  const target = requestTarget(ctx, ownerId, conversationId, body);
  if (!target) {
    sendJson(res, 400, { error: "store_conversation_id is not a conversation ID" });
    return;
  }
  if (reattach && !body.request_id) {
    sendJson(res, 400, { error: "a reattach needs the request_id of the turn" });
    return;
  }
  const hold = ctx.stores.get(target.key);
  if (
    reattach &&
    hold?.kind === "chat" &&
    hold.active.runs(target.chat) &&
    hold.active.turnRequestId === body.request_id
  ) {
    // The same user's same chat; the project must match too, as for a steer.
    if (hold.active.projectId !== auth.projectId) {
      sendJson(res, 403, { error: "the running answer belongs to another project" });
      return;
    }
    await attachTurn(res, hold.feed, acceptsPresentation(req.headers.accept));
    return;
  }
  if (hold) {
    sendJson(
      res,
      409,
      hold.kind === "chat" && hold.active.runs(target.chat)
        ? { error: "conversation is already processing a request" }
        : storeBusy(hold),
    );
    return;
  }
  const active = new ActiveChat(
    auth.projectId,
    BACKGROUND_CONTEXT,
    target.chat,
    body.request_id,
    (fenceKey) => steerFenced(target.path, target.chat.conversation, fenceKey),
  );
  // Every event the turn writes, for its own response and any request that reattaches.
  const feed = new TurnFeed();
  ctx.stores.set(target.key, {
    kind: "chat",
    active,
    feed,
    continuing,
    startedAt: Date.now(),
    turnStart: parseTurnStart(body.turn_start),
  });
  const pageContext = parsePageContext(body.page_context);

  let opened;
  try {
    // Held, so nothing creates or removes the store between this check and the open.
    if (claimStore(target.path, target.generation, true) === "stale") {
      active.failed();
      ctx.stores.delete(target.key);
      feed.end();
      sendJson(res, 409, STALE_STORE);
      return;
    }
    opened = await ctx.runtime.openSession(
      {
        ownerId,
        sessionId: conversationId,
        ...target.store,
        requestId: body.request_id,
        message: body.message ?? "",
        provider: body.model?.provider,
        modelName: body.model?.name,
        thinkingLevel: body.thinking_level,
        images: toImageContent(body.images),
        ...(typeof body.user_instructions === "string"
          ? { userInstructions: body.user_instructions }
          : {}),
        ...(pageContext ? { pageContext } : {}),
        ...(body.read_only === true ? { readOnly: true } : {}),
      },
      auth,
    );
  } catch (error) {
    active.failed();
    ctx.stores.delete(target.key);
    // A request that reattached meanwhile learns the turn never started.
    feed.end();
    if (error instanceof BranchError) {
      sendJson(res, BRANCH_REFUSAL_STATUS[error.reason], {
        error: error.message,
        reason: error.reason,
      });
      return;
    }
    sendJson(res, 400, {
      error: error instanceof Error ? error.message : String(error),
    });
    return;
  }

  await runChatTurn(
    {
      request: body,
      opened,
      active,
      feed,
      storePath: target.path,
      release: () => ctx.stores.delete(target.key),
      timing: ctx.config.chatTiming,
      expandSkillCommand: (message) => ctx.runtime.expandSkillCommand(message),
    },
    chatResponse(res, acceptsPresentation(req.headers.accept)),
  );
}

/**
 * Start a turn's stream: the presentation contract when the request asked for it
 * (see presentation.ts), else the turn's raw NDJSON events.
 */
function writeStreamHead(
  res: ServerResponse,
  presentation: boolean,
): (event: NdjsonEvent) => string {
  res.writeHead(200, {
    "Content-Type": presentation ? PRESENTATION_CONTENT_TYPE : "application/x-ndjson",
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
  });
  return streamEncoder(presentation, encodeLine);
}

/** The transport of a chat turn: a JSON refusal, or the turn's stream. */
function chatResponse(res: ServerResponse, presentation: boolean): TurnResponse {
  return {
    refuse: (status, body) => sendJson(res, status, body),
    stream: (feed) => {
      const encode = writeStreamHead(res, presentation);
      let connected = true;
      const detach = feed.subscribe((event) => {
        if (connected && !res.writableEnded) res.write(encode(event));
      });
      res.on("close", () => {
        connected = false;
        detach();
      });
    },
    end: () => {
      if (!res.writableEnded) res.end();
    },
  };
}

/**
 * Stream a running turn to a request that reattached to it: the turn's events
 * so far, then its live ones, until it ends. A turn that ends without having
 * written a terminal event refused its request before streaming (it submitted
 * nothing); the reattached stream says so.
 */
async function attachTurn(
  res: ServerResponse,
  feed: TurnFeed,
  presentation: boolean,
): Promise<void> {
  // Its own mapping state: the replay maps the turn from its start, as the original stream did.
  const encode = writeStreamHead(res, presentation);
  let connected = true;
  const detach = feed.subscribe((event) => {
    if (connected && !res.writableEnded) res.write(encode(event));
  });
  res.on("close", () => {
    connected = false;
    detach();
  });
  await feed.closed;
  if (!feed.terminal && connected && !res.writableEnded) {
    res.write(
      encode({
        type: "error",
        code: "turn_not_started",
        message: "The message was refused before the assistant started on it; send it again.",
      }),
    );
  }
  if (!res.writableEnded) res.end();
}

/**
 * Which turn, if any, runs exactly this chat now: read-only, from memory, so
 * another window of the same user's chat can follow it by reattaching with the
 * turn's request ID (which submits nothing). It opens no store and starts
 * nothing. It names the turn only to its own user (`owner_id`, set by the API
 * from the signed-in user) in the project the turn was sent from; for another
 * project it says only that a turn runs. A turn that already wrote its last
 * event is not reported: its end is being saved. The turn's start (`turn_start`)
 * lets that window place it only over a saved transcript that holds the start.
 */
export async function handleActiveChat(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<StoreFields & { owner_id?: string; conversation_id?: string }>(
    req,
    ctx.config.maxBodyBytes,
  );
  if (!body.owner_id || !body.conversation_id) {
    sendJson(res, 400, { error: "owner_id and conversation_id are required" });
    return;
  }
  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }
  const target = requestTarget(ctx, body.owner_id, body.conversation_id, body);
  if (!target) {
    sendJson(res, 400, { error: "store_conversation_id is not a conversation ID" });
    return;
  }
  const hold = ctx.stores.get(target.key);
  if (
    hold?.kind !== "chat" ||
    !hold.active.runs(target.chat) ||
    !hold.active.turnRequestId ||
    hold.feed.terminal
  ) {
    sendJson(res, 200, { running: false });
    return;
  }
  if (hold.active.projectId !== auth.projectId) {
    sendJson(res, 200, { running: true, other_project: true });
    return;
  }
  sendJson(res, 200, {
    running: true,
    request_id: hold.active.turnRequestId,
    continuing: hold.continuing,
    started_at: hold.startedAt,
    turn_start: hold.turnStart,
  });
}
