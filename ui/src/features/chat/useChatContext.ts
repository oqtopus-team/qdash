import { useCallback, useEffect, useRef, useState } from "react";
import {
  useCompactAgentChatContext,
  useGetAgentChatContext,
  useHandoffAgentChatSession,
} from "@/client/agent/agent";
import type { AgentChatContextResponse, AgentChatHandoffResponse } from "@/schemas";
import { getApiErrorMessage } from "@/lib/utils/apiError";

/** Longest compaction focus or handoff goal, as the API accepts it. */
export const MAX_FOCUS_LENGTH = 2000;

/**
 * The focus of a `/compact` command typed in the composer: `""` for a bare `/compact`,
 * `null` for any other message.
 */
export function compactCommand(text: string): string | null {
  const match = /^\/compact(?:\s+([\s\S]*))?$/.exec(text.trim());
  return match ? (match[1] ?? "").trim() : null;
}

/** How full a context is: below 75% normal, then a warning, from 90% an error. */
export type ContextLevel = "normal" | "warning" | "error";

export function contextLevel(utilization: number | null | undefined): ContextLevel {
  if (utilization == null) return "normal";
  if (utilization >= 0.9) return "error";
  if (utilization >= 0.75) return "warning";
  return "normal";
}

/** A token count as the meter shows it: 950, 84k, 1.2M. */
export function formatTokens(tokens: number): string {
  if (tokens < 1000) return String(tokens);
  if (tokens < 1_000_000) {
    const thousands = tokens / 1000;
    return `${thousands < 10 ? thousands.toFixed(1).replace(/\.0$/, "") : Math.round(thousands)}k`;
  }
  return `${(tokens / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
}

/** A share as a whole percentage, never shown as 0% while anything is in the context. */
export function formatShare(utilization: number, tokens: number): string {
  const percent = Math.round(utilization * 100);
  return `${percent === 0 && tokens > 0 ? "<1" : percent}%`;
}

/** What the thread says after a compaction the user asked for. */
export interface CompactNotice {
  kind: "info" | "error";
  text: string;
}

interface UseChatContextOptions {
  sessionId: string | undefined;
  /** The chat has messages: a chat without any has an empty context and is not asked. */
  hasMessages: boolean;
  isStreaming: boolean;
  /** Changes when a turn adds messages; the context is read again once the turn has ended. */
  messageCount: number;
}

/**
 * A chat's model context: how full it is, a compaction the user asks for, and a handoff
 * brief for a new chat. The context is read again whenever a turn ends.
 */
export function useChatContext({
  sessionId,
  hasMessages,
  isStreaming,
  messageCount,
}: UseChatContextOptions) {
  const enabled = Boolean(sessionId) && hasMessages;
  const query = useGetAgentChatContext(sessionId ?? "", {
    query: { enabled, staleTime: 60_000, retry: false },
  });
  const { refetch } = query;

  // Read again after a turn changed the transcript; a session switch fetches by its own key.
  const seen = useRef({ sessionId, messageCount });
  useEffect(() => {
    if (isStreaming) return;
    const last = seen.current;
    seen.current = { sessionId, messageCount };
    if (!enabled || last.sessionId !== sessionId || last.messageCount === messageCount) return;
    void refetch();
  }, [enabled, isStreaming, messageCount, refetch, sessionId]);

  const { mutateAsync: compactAsync, isPending: isCompacting } = useCompactAgentChatContext();
  const [notice, setNotice] = useState<CompactNotice | null>(null);
  const compact = useCallback(
    async (instructions?: string) => {
      if (!sessionId) return;
      if (isStreaming) {
        setNotice({ kind: "error", text: "Wait for the answer to finish before compacting." });
        return;
      }
      setNotice(null);
      try {
        const response = await compactAsync({
          sessionId,
          data: instructions ? { instructions } : {},
        });
        setNotice(
          response.data.compacted
            ? { kind: "info", text: "Earlier messages were summarized to free up context." }
            : {
                kind: "info",
                text: "Nothing to compact yet: the recent messages are kept as they are.",
              },
        );
        void refetch();
      } catch (error) {
        setNotice({ kind: "error", text: getApiErrorMessage(error, "Compacting failed.") });
      }
    },
    [compactAsync, isStreaming, refetch, sessionId],
  );

  const { mutateAsync: handoffAsync } = useHandoffAgentChatSession();
  /** The brief for a new chat; rejects with an `Error` whose message can be shown. */
  const handoff = useCallback(
    async (goal?: string): Promise<AgentChatHandoffResponse> => {
      if (!sessionId) throw new Error("This chat has nothing to hand off yet.");
      try {
        const response = await handoffAsync({
          sessionId,
          data: goal ? { goal } : {},
        });
        return response.data;
      } catch (error) {
        throw new Error(getApiErrorMessage(error, "Could not write the brief."));
      }
    },
    [handoffAsync, sessionId],
  );

  const usage: AgentChatContextResponse | undefined = enabled ? query.data?.data : undefined;
  return {
    usage,
    compact,
    isCompacting,
    notice,
    dismissNotice: useCallback(() => setNotice(null), []),
    handoff,
  };
}
