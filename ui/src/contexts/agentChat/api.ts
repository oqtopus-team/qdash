import type { ChatThinkingLevel } from "@/lib/agentChat/chatThinking";
import type { ModelOverride } from "@/lib/agentChat/agentModels";
import { buildHeaders, readErrorResponse } from "@/lib/agentChat/sseUtils";
import { toInvestigationRequest } from "@/lib/agentInvestigation";
import { createRequestId } from "@/lib/utils/requestId";
import { steerReplyStatus, type SteerReply } from "@/lib/agentChat/agentSteer";
import type { TurnStart } from "@/lib/agentChat/agentObservedTurn";
import type { CreateAgentChatBranchRequest } from "@/schemas";
import { toServerContext } from "@/contexts/agentChat/wire";
import type { ChatImageAttachment, ChatMessage, PageContext } from "@/types/agentChat";
import { BASE_URL, SESSIONS_PATH, TURN_CHANNEL } from "@/contexts/agentChat/constants";
import type {
  AgentChatSession,
  SendOptions,
  ServerMessage,
  ServerSessionSummary,
  ServerSessionDetail,
  LoadedSessionDetail,
  ActiveTurnReply,
  BranchReply,
} from "@/contexts/agentChat/types";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

export async function apiListSessions(): Promise<ServerSessionSummary[]> {
  // The demo has no agent; this is the one chat request that pages make on their own.
  if (IS_DEMO_MODE) return [];
  const res = await fetch(`${BASE_URL}${SESSIONS_PATH}`, {
    headers: buildHeaders(),
  });
  if (!res.ok) throw new Error(`Failed to list sessions: ${res.status}`);
  const data = (await res.json()) as { sessions: ServerSessionSummary[] };
  return data.sessions;
}

/**
 * The session with its messages, asked from `projectId` when given, else from the
 * open project. The server names the recorded `turn` only in the turn's project.
 */
export async function apiGetSession(
  sessionId: string,
  projectId?: string | null,
): Promise<LoadedSessionDetail> {
  const headers = projectId === undefined ? buildHeaders() : headersFor(projectId);
  const res = await fetch(`${BASE_URL}${SESSIONS_PATH}/${encodeURIComponent(sessionId)}`, {
    headers,
  });
  if (!res.ok) throw new Error(`Failed to get session: ${res.status}`);
  const detail = (await res.json()) as ServerSessionDetail;
  return { ...detail, askedProject: headers["X-Project-Id"] ?? null };
}

/**
 * Which turn runs the chat now, or null when that is not known: the lookup failed,
 * or the runtime could not say (`unavailable`). Null never means that nothing runs.
 * It never starts a turn.
 */
export async function apiActiveTurn(
  sessionId: string,
  headers: Record<string, string>,
): Promise<ActiveTurnReply | null> {
  const res = await fetch(`${BASE_URL}/agent/chat/active`, {
    method: "POST",
    headers,
    body: JSON.stringify({ session_id: sessionId }),
  });
  if (!res.ok) return null;
  const body = (await res.json().catch(() => null)) as Partial<ActiveTurnReply> | null;
  if (!body || typeof body !== "object" || typeof body.running !== "boolean") return null;
  if (body.unavailable === true) return null;
  return body as ActiveTurnReply;
}

export async function apiCreateSession(session: AgentChatSession): Promise<void> {
  const res = await fetch(`${BASE_URL}${SESSIONS_PATH}`, {
    method: "POST",
    headers: buildHeaders(),
    body: JSON.stringify({
      session_id: session.id,
      title: session.title,
      context: toServerContext(session),
      messages: [],
    }),
  });
  if (!res.ok) throw new Error(`Failed to create session: ${res.status}`);
}

export async function apiUpdateSession(
  sessionId: string,
  patch: { title?: string; messages?: ServerMessage[] },
): Promise<void> {
  const res = await fetch(`${BASE_URL}${SESSIONS_PATH}/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: buildHeaders(),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update session: ${res.status}`);
}

export async function apiDeleteSession(sessionId: string): Promise<void> {
  const res = await fetch(`${BASE_URL}${SESSIONS_PATH}/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
    headers: buildHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Failed to delete session: ${res.status}`);
  }
}

/** Branch `sessionId` at its saved answer `entryId` into the new session `targetId`. */
export async function apiBranchSession(
  sessionId: string,
  entryId: string,
  targetId: string,
): Promise<BranchReply> {
  let res: Response;
  const request: CreateAgentChatBranchRequest = {
    entry_id: entryId,
    target_session_id: targetId,
  };
  try {
    res = await fetch(`${BASE_URL}${SESSIONS_PATH}/${encodeURIComponent(sessionId)}/branches`, {
      method: "POST",
      headers: buildHeaders(),
      body: JSON.stringify(request),
    });
  } catch {
    return { ok: false, message: "The connection failed. Try again.", retryable: true };
  }
  if (res.ok) {
    try {
      return { ok: true, session: (await res.json()) as ServerSessionDetail };
    } catch {
      // The branch was made, but its reply was lost on the way: the retry, under
      // the same target ID, gets that branch.
      return { ok: false, message: "The connection failed. Try again.", retryable: true };
    }
  }
  return {
    ok: false,
    message: await readErrorResponse(res),
    retryable: res.status >= 500 || res.status === 409,
  };
}

/** Request for one turn; a chat about a task result names it in `task`. */
export function buildTurnRequest(
  session: AgentChatSession | undefined,
  sessionId: string,
  message: string,
  history: ChatMessage[],
  modelOverride: ModelOverride | null,
  approval: SendOptions["approval"],
  images: ChatImageAttachment[] = [],
  thinkingLevel?: ChatThinkingLevel,
  page?: PageContext | null,
  continueRun = false,
  requestId: string = createRequestId(),
  turnStart?: TurnStart,
): { url: string; body: Record<string, unknown> } {
  const context = session?.context;
  const investigation = session?.investigation;
  return {
    url: `${BASE_URL}/agent/chat/stream`,
    body: {
      ...(investigation && !history.some((message) => message.role === "user")
        ? { investigation: toInvestigationRequest(investigation) }
        : {}),
      ...(approval ? { approval } : {}),
      ...(images.length ? { images } : {}),
      ...(page
        ? {
            page: {
              path: page.path,
              title: page.title,
              ...(page.flow
                ? {
                    flow: {
                      name: page.flow.name,
                      chip_id: page.flow.chipId ?? null,
                      code: page.flow.code,
                      dirty: page.flow.dirty,
                    },
                  }
                : {}),
              ...(page.metricScript
                ? {
                    metric_script: {
                      script_id: page.metricScript.scriptId,
                      name: page.metricScript.name,
                      code: page.metricScript.code,
                      dirty: page.metricScript.dirty ?? false,
                    },
                  }
                : {}),
              ...(page.dashboard
                ? {
                    dashboard: {
                      dashboard_id: page.dashboard.dashboardId,
                      name: page.dashboard.name,
                      description: page.dashboard.description || null,
                      visibility: page.dashboard.visibility ?? null,
                      chip_id: page.dashboard.chipId ?? null,
                      version: page.dashboard.version ?? null,
                      code: page.dashboard.code,
                      dirty: page.dashboard.dirty ?? false,
                    },
                  }
                : {}),
            },
          }
        : {}),
      ...(context
        ? {
            task: {
              task_name: context.taskName,
              chip_id: context.chipId,
              qid: context.qid,
              execution_id: context.executionId,
              task_id: context.taskId,
            },
          }
        : {}),
      message,
      // Required by the Pi backend, which restores conversation state from the
      // persisted session rather than from the request body.
      session_id: sessionId,
      request_id: requestId,
      conversation_history: history.map((m) => ({
        role: m.role,
        content: m.content,
      })),
      model_override: modelOverride,
      ...(thinkingLevel ? { thinking_level: thinkingLevel } : {}),
      ...(continueRun ? { continue_run: true } : {}),
      // Where the turn starts in the saved transcript, for the user's other windows.
      ...(turnStart ? { turn_start: turnStart } : {}),
    },
  };
}

/**
 * Tell this user's other windows of the same browser that a turn of `sessionId` streams,
 * so one showing the chat follows it now instead of at its next check. Names no turn and
 * holds no text: the window asks the server which turn runs, as it always does.
 */
export function announceTurn(owner: string, sessionId: string): void {
  if (typeof BroadcastChannel === "undefined") return;
  try {
    const channel = new BroadcastChannel(TURN_CHANNEL);
    channel.postMessage({ owner, sessionId });
    channel.close();
  } catch {
    // Without the channel, the other windows find the turn at their next check.
  }
}

/** The request headers, naming `projectId` (the one a steer was sent from) as the project. */
export function headersFor(projectId: string | null | undefined): Record<string, string> {
  const headers = buildHeaders();
  delete headers["X-Project-Id"];
  return projectId ? { ...headers, "X-Project-Id": projectId } : headers;
}

/**
 * A steer request's reply. Only a reply from the runtime settles where the steer
 * stands; a request refused before it got there (a bad request, a lost session)
 * failed. A request that got no answer, or that the API could not pass on, may
 * still have been admitted, so it is unconfirmed until a status lookup says.
 */
async function readSteerReply(response: Response): Promise<SteerReply> {
  if (response.ok || response.status === 409) {
    try {
      return steerReplyStatus(await response.json());
    } catch {
      return { status: "unconfirmed" };
    }
  }
  if (response.status >= 500) return { status: "unconfirmed" };
  return { status: "failed", reason: await readErrorResponse(response) };
}

/**
 * Send a steer to the runtime. A request that fails on the network is retried
 * once with the same request ID, so the steer is admitted at most once.
 */
export async function apiSteer(
  sessionId: string,
  requestId: string,
  turnRequestId: string,
  message: string,
  projectId: string | null | undefined,
): Promise<SteerReply> {
  const send = () =>
    fetch(`${BASE_URL}/agent/chat/steer`, {
      method: "POST",
      headers: headersFor(projectId),
      // Only the turn it is sent to admits it: a copy that arrives later never
      // steers another turn.
      body: JSON.stringify({
        session_id: sessionId,
        request_id: requestId,
        turn_request_id: turnRequestId,
        message,
      }),
    });
  let response: Response;
  try {
    response = await send();
  } catch {
    try {
      response = await send();
    } catch {
      return { status: "unconfirmed" };
    }
  }
  return readSteerReply(response);
}

/** Where a steer stands, read from the runtime's store. Read-only: it never sends the steer. */
export async function apiSteerStatus(
  sessionId: string,
  requestId: string,
  projectId: string | null | undefined,
): Promise<SteerReply> {
  try {
    const response = await fetch(`${BASE_URL}/agent/chat/steer/status`, {
      method: "POST",
      headers: headersFor(projectId),
      body: JSON.stringify({ session_id: sessionId, request_id: requestId }),
    });
    if (!response.ok) return { status: "unconfirmed" };
    return steerReplyStatus(await response.json());
  } catch {
    return { status: "unconfirmed" };
  }
}
