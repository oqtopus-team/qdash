import { investigationFromStored } from "@/lib/agentInvestigation";
import type {
  AgentBlocksResult,
  AnswerFeedback,
  ChatBranchOrigin,
  ChatEventKind,
  ChatMessage,
  InvestigationTarget,
  TaskChatContext,
} from "@/types/agentChat";
import type {
  AgentChatSession,
  ServerMessage,
  ServerSessionSummary,
} from "@/contexts/agentChat/types";

/**
 * The server refused the turn before sending it: it was sent from an older copy of the
 * chat, or another turn of the chat still runs.
 */
export class TranscriptConflict extends Error {}

/** What a final answer asks of the user, from its blocks: the one notification it raises. */
export function answerEventKind(result: AgentBlocksResult): ChatEventKind {
  const types = new Set(result.blocks.map((b) => b.type));
  if (types.has("approval")) return "approval";
  if (types.has("ask")) return "question";
  if (types.has("edit")) return "edit";
  return "answer";
}

/** Wait before reattach attempt `attempt`: none for the first, then 1, 2, 4, 8, 16, and 30 seconds. */
export function reattachDelay(attempt: number): number {
  return attempt <= 1 ? 0 : Math.min(30_000, 1_000 * 2 ** (attempt - 2));
}

/** Resolve after `ms`, or reject with the signal's reason once it aborts. */
export function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

export function withoutKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record;
  const { [key]: _removed, ...rest } = record;
  return rest;
}

export function generateId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function toTimestamp(iso: string | undefined | null): number {
  if (!iso) return Date.now();
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? Date.now() : t;
}

export function sameContext(a: TaskChatContext | null, b: TaskChatContext): boolean {
  return a !== null && a.taskId === b.taskId && a.executionId === b.executionId && a.qid === b.qid;
}

export function contextTitle(context: TaskChatContext): string {
  return `${context.taskName} / ${context.qid}`;
}

export function serverMessageToLocal(m: ServerMessage): ChatMessage {
  return {
    role: m.role as ChatMessage["role"],
    content: m.content,
    attachedImage: Boolean(m.attached_image),
    ...(m.steer
      ? {
          steer: {
            requestId: m.steer.request_id,
            entryId: m.steer.entry_id ?? null,
            placement: m.steer.placement ?? "exact",
          },
        }
      : {}),
    ...(m.role === "assistant" && m.entry_id ? { entryId: m.entry_id } : {}),
    ...(m.turn_request_id ? { turnRequestId: m.turn_request_id } : {}),
  };
}

/**
 * The assistant message with its rating set or cleared. Plain-text answers
 * (older sessions, error-free fallbacks) are wrapped into the blocks form so
 * the rating has a place to live. Error messages are not ratable.
 */
export function withFeedback(
  message: ChatMessage,
  feedback: AnswerFeedback | null,
): ChatMessage | null {
  if (message.content.startsWith("Error: ")) return null;
  let payload: AgentBlocksResult;
  try {
    const parsed = JSON.parse(message.content) as AgentBlocksResult;
    if (!Array.isArray(parsed.blocks)) throw new Error("not blocks");
    payload = parsed;
  } catch {
    payload = {
      blocks: [{ type: "text", content: message.content, chart: null }],
      assessment: null,
    };
  }
  const { feedback: _previous, ...rest } = payload;
  const next: AgentBlocksResult = feedback ? { ...rest, feedback } : rest;
  return { ...message, content: JSON.stringify(next) };
}

export function localMessageToServer(m: ChatMessage): ServerMessage {
  return {
    role: m.role,
    content: m.content,
    attached_image: m.attachedImage ? "1" : null,
    ...(m.steer
      ? {
          steer: {
            request_id: m.steer.requestId,
            entry_id: m.steer.entryId,
            placement: m.steer.placement,
          },
        }
      : {}),
    ...(m.entryId ? { entry_id: m.entryId } : {}),
    ...(m.turnRequestId ? { turn_request_id: m.turnRequestId } : {}),
  };
}

/** Whether two copies of a chat would be saved alike. */
export function sameTranscript(a: ChatMessage[], b: ChatMessage[]): boolean {
  return (
    JSON.stringify(a.map(localMessageToServer)) === JSON.stringify(b.map(localMessageToServer))
  );
}

/**
 * The saved `messages`, with the attachment thumbnails `local` shows kept on each message
 * at the same place with the same role and text: the server stores presence, not bytes.
 */
export function withLocalAttachments(messages: ChatMessage[], local: ChatMessage[]): ChatMessage[] {
  return messages.map((m, i) => {
    const mine = local[i];
    return mine?.attachments?.length && mine.role === m.role && mine.content === m.content
      ? { ...m, attachments: mine.attachments }
      : m;
  });
}

/** Split a stored context into the task chat context and the investigation target. */
export function fromServerContext(raw: ServerSessionSummary["context"]): {
  context: TaskChatContext | null;
  investigation: InvestigationTarget | null;
} {
  const investigation = investigationFromStored(raw);
  if (investigation || (raw && "investigation" in raw)) return { context: null, investigation };
  return {
    context: (raw as TaskChatContext | null | undefined) ?? null,
    investigation: null,
  };
}

export function toServerContext(session: AgentChatSession): ServerSessionSummary["context"] {
  return session.investigation ? { investigation: session.investigation } : session.context;
}

export function fromServerBranch(raw: ServerSessionSummary["branch"]): ChatBranchOrigin | null {
  return raw
    ? { sourceSessionId: raw.source_session_id, sourceEntryId: raw.source_entry_id }
    : null;
}

export function summaryToSession(s: ServerSessionSummary): AgentChatSession {
  return {
    id: s.session_id,
    title: s.title,
    ...fromServerContext(s.context),
    messages: [],
    createdAt: toTimestamp(s.created_at),
    updatedAt: toTimestamp(s.updated_at),
    messagesLoaded: false,
    branch: fromServerBranch(s.branch),
  };
}

/** Whether a result payload carries answer blocks, each an object with a string `type`. */
export function isAgentBlocksResult(payload: unknown): payload is AgentBlocksResult {
  if (payload === null || typeof payload !== "object" || !("blocks" in payload)) return false;
  const { blocks } = payload;
  return (
    Array.isArray(blocks) &&
    blocks.every(
      (block: unknown) =>
        block !== null &&
        typeof block === "object" &&
        "type" in block &&
        typeof block.type === "string",
    )
  );
}

/** The answer blocks of a result payload, or its explanation (or JSON) as a single text block. */
export function resultToBlocks(payload: Record<string, unknown>): AgentBlocksResult {
  if (isAgentBlocksResult(payload)) return payload;
  const text =
    typeof payload.explanation === "string" ? payload.explanation : JSON.stringify(payload);
  return {
    blocks: [{ type: "text", content: text, chart: null }],
    assessment: null,
  };
}
