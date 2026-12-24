import { useCallback } from "react";
import { buildHeaders } from "@/lib/agentChat/sseUtils";
import { createRequestId } from "@/lib/utils/requestId";
import { storeTurn } from "@/lib/agentChat/agentTurnStore";
import { turnStartOf } from "@/lib/agentChat/agentObservedTurn";
import type { ChatMessage, TaskChatContext } from "@/types/agentChat";
import { BASE_URL } from "@/contexts/agentChat/constants";
import { buildTurnRequest, headersFor } from "@/contexts/agentChat/api";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { UpdateSessionMessages } from "@/contexts/agentChat/useSessions";
import type { SendOptions, TurnPlan } from "@/contexts/agentChat/types";

/** Start a turn in a session (`sendMessage`), and stop the one streaming there (`stop`). */
export function useTurnActions(
  store: ChatStore,
  activeSessionId: string | null,
  createNewSession: (context?: TaskChatContext | null) => string,
  runTurn: (plan: TurnPlan) => void,
  updateSessionMessages: UpdateSessionMessages,
) {
  const sendMessage = useCallback(
    (text: string, options?: SendOptions) => {
      const sessionId = options?.sessionId ?? activeSessionId ?? createNewSession(null);
      if (store.controllers.current.has(sessionId)) return false;
      // A turn of this chat still runs unwatched (another project, or being restored):
      // a new message would be refused by the runtime, or race the turn.
      if (store.detachedRef.current[sessionId]) return false;
      const session = store.sessionsRef.current.find((s) => s.id === sessionId);
      // A session restored from the list has no local history until its detail
      // request completes. Sending from that placeholder would replace the
      // persisted conversation with only the new turn.
      if (session && !session.messagesLoaded && !options?.history) return false;
      const history = options?.history ?? session?.messages ?? [];
      const continuing = options?.continueRun === true;
      // Shown again if a continue is refused before it streamed anything.
      const original = session?.messages ?? history;

      const controller = new AbortController();
      store.controllers.current.set(sessionId, controller);
      store.dismissNotice(sessionId);
      // Only the first turn of a task chat carries the result figures; the
      // user's own attachments go with whichever turn they were staged for.
      const images = options?.images ?? [];
      const turnRequestId = createRequestId();
      const userMsg: ChatMessage = {
        role: "user",
        content: text,
        attachedImage:
          images.length > 0 ||
          (Boolean(session?.context) && !history.some((m) => m.role === "user")),
        // An empty local list distinguishes server-provided task figures
        // from user attachments whose bytes were lost after a reload.
        attachments: images.map((i) => `data:${i.mimeType};base64,${i.data}`),
        turnRequestId,
      };
      const shown: ChatMessage[] = continuing ? [...history] : [...history, userMsg];
      // Shown only: the server saves the turn's message when it starts the turn, after
      // checking that its saved chat holds the start this window sent the turn from.
      updateSessionMessages(sessionId, shown, { save: false });
      // Every request of the turn, a reattach included, names the project it was sent from.
      const projectId = buildHeaders()["X-Project-Id"] ?? null;
      const { url, body } = buildTurnRequest(
        session,
        sessionId,
        text,
        history,
        options?.modelOverride ?? null,
        options?.approval,
        images,
        options?.thinkingLevel,
        options?.page,
        continuing,
        turnRequestId,
        turnStartOf(history, continuing ? null : userMsg),
      );
      const startedAt = Date.now();
      const who = store.ownerRef.current;
      store.endedTurns.current.delete(sessionId);
      // The turn's pointer, so a reload or a remount reattaches to it instead of forgetting it.
      if (typeof who === "string") {
        storeTurn(who, {
          sessionId,
          requestId: turnRequestId,
          projectId,
          start: history.length,
          continuing,
          startedAt,
          lastUpdateAt: startedAt,
        });
      }
      runTurn({
        sessionId,
        controller,
        requestId: turnRequestId,
        projectId,
        history,
        shown,
        userAt: continuing ? -1 : history.length,
        // An approval's label was never typed, so it does not go back to the composer.
        draft: continuing || options?.approval ? undefined : text,
        continuing,
        original,
        startedAt,
        lastUpdateAt: startedAt,
        url,
        body,
        reattach: false,
        restored: false,
      });
      return true;
    },
    [store, activeSessionId, createNewSession, runTurn, updateSessionMessages],
  );

  /** Stop streaming and keep the partial answer. */
  const stop = useCallback(
    (sessionId: string) => {
      const controller = store.controllers.current.get(sessionId);
      if (!controller) return;
      const turnRequestId = store.turnRequests.current.get(sessionId);
      const projectId = store.turnProjects.current.get(sessionId);
      controller.abort("stop");
      // Closing the stream keeps the partial answer here, but the runtime keeps
      // working on the turn until told otherwise. The stop names the turn, so a
      // late one never stops a newer turn of the chat.
      fetch(`${BASE_URL}/agent/chat/stop`, {
        method: "POST",
        headers: projectId === undefined ? buildHeaders() : headersFor(projectId),
        body: JSON.stringify({
          session_id: sessionId,
          ...(turnRequestId ? { turn_request_id: turnRequestId } : {}),
        }),
        keepalive: true,
      }).catch(() => {
        /* best effort: the next message reports if the turn is still running */
      });
    },
    [store],
  );

  return { sendMessage, stop };
}
