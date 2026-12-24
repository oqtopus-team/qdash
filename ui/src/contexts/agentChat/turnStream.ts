import { consumeSSEEvents, readErrorResponse } from "@/lib/agentChat/sseUtils";
import {
  STALE_STREAM,
  STREAM_LOST_STATUS,
  STREAM_SILENCE_MS,
} from "@/contexts/agentChat/constants";
import { headersFor } from "@/contexts/agentChat/api";

/**
 * A stream that ended or went silent before the turn did: the turn may still be
 * running. Throws instead when the user stopped the turn (or it was aborted otherwise).
 */
export function lostUnlessAborted(controller: AbortController): "lost" {
  if (controller.signal.aborted) throw controller.signal.reason;
  return "lost";
}

interface TurnStreamOptions {
  url: string;
  body: Record<string, unknown>;
  /** The project the turn was sent from; every stream of the turn names it. */
  projectId: string | null;
  /** The turn's controller: aborting it ends this stream. */
  controller: AbortController;
  /** Attach to the running turn again instead of submitting it. */
  reattach: boolean;
  /** The server accepted the stream: its events follow. */
  onOpen: () => void;
  /** A chunk carried `count` events (zero for a heartbeat). */
  onChunk: (count: number) => void;
  /** One server-sent event; returning `lost` ends the stream as lost. */
  onEvent: (evt: { event: string; data: string }) => "lost" | void;
}

/**
 * One stream of the turn: the request itself, or a reattach after the last one
 * dropped. Resolves `ended` when the server closed the stream, and `lost` when the
 * stream failed or went silent before the turn ended; throws for a request the
 * server refused, and when the user stopped the turn.
 */
export async function openTurnStream(options: TurnStreamOptions): Promise<"ended" | "lost"> {
  const { controller } = options;
  const attempt = new AbortController();
  const forward = () => attempt.abort(controller.signal.reason);
  controller.signal.addEventListener("abort", forward, { once: true });
  // The runtime sends a heartbeat every few seconds, also while a tool
  // waits: a stream that stays silent past STREAM_SILENCE_MS is dead.
  let silence: ReturnType<typeof setTimeout> | undefined;
  const heard = () => {
    clearTimeout(silence);
    silence = setTimeout(() => attempt.abort(STALE_STREAM), STREAM_SILENCE_MS);
  };
  try {
    heard();
    let response: Response;
    try {
      response = await fetch(options.url, {
        method: "POST",
        headers: headersFor(options.projectId),
        body: JSON.stringify(options.reattach ? { ...options.body, reattach: true } : options.body),
        signal: attempt.signal,
      });
    } catch {
      return lostUnlessAborted(controller);
    }
    if (!response.ok) {
      // A proxy or the API restarting: the turn may well run on.
      if (STREAM_LOST_STATUS.has(response.status)) return lostUnlessAborted(controller);
      throw new Error(await readErrorResponse(response));
    }
    const reader = response.body?.getReader();
    if (!reader) throw new Error("No response body");
    options.onOpen();

    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch {
        return lostUnlessAborted(controller);
      }
      const { done, value } = chunk;
      if (done) break;
      heard();
      buffer += decoder.decode(value, { stream: true });
      const { events, remainder } = consumeSSEEvents(buffer);
      buffer = remainder;
      options.onChunk(events.length);
      for (const evt of events) {
        if (options.onEvent(evt) === "lost") return lostUnlessAborted(controller);
      }
    }
    return "ended";
  } finally {
    clearTimeout(silence);
    controller.signal.removeEventListener("abort", forward);
  }
}
