"use client";

import { useCallback, useEffect, useMemo } from "react";
import { forgetStoredTurn } from "@/lib/agentChat/agentTurnStore";
import type { AnswerFeedback, ChatMessage, TaskChatContext } from "@/types/agentChat";
import { DEFAULT_TITLE } from "@/contexts/agentChat/constants";
import {
  apiCreateSession,
  apiDeleteSession,
  apiGetSession,
  apiListSessions,
  apiUpdateSession,
} from "@/contexts/agentChat/api";
import {
  contextTitle,
  fromServerBranch,
  fromServerContext,
  generateId,
  localMessageToServer,
  sameContext,
  serverMessageToLocal,
  summaryToSession,
  toTimestamp,
  withFeedback,
  withoutKey,
} from "@/contexts/agentChat/wire";
import type { ChatStore } from "@/contexts/agentChat/store";
import type {
  AgentChatSession,
  NewSessionOptions,
  ServerMessage,
} from "@/contexts/agentChat/types";

/** Update the messages a session shows; saved too unless `save` is false. */
export type UpdateSessionMessages = (
  sessionId: string,
  messages: ChatMessage[],
  options?: { save?: boolean },
) => void;

/**
 * The session list and each session's transcript: the initial load, the lazy load of
 * a session's messages, session create/rename/delete, and ordered transcript saves.
 * The list is fetched once `listWanted` is true.
 */
export function useSessions(
  store: ChatStore,
  sessions: AgentChatSession[],
  activeSessionId: string | null,
  listWanted = true,
) {
  useEffect(() => {
    if (!listWanted) return;
    let cancelled = false;
    apiListSessions()
      .then((list) => {
        if (cancelled) return;
        store.sessionsListed.current = true;
        // Keep sessions created locally before the list arrived.
        store.setSessions((prev) => {
          const serverIds = new Set(list.map((s) => s.session_id));
          return [...prev.filter((s) => !serverIds.has(s.id)), ...list.map(summaryToSession)];
        });
      })
      .catch(() => {
        // Network/auth failure — start empty. Errors surface on next CRUD.
      })
      .finally(() => {
        if (!cancelled) store.setIsLoadingSessions(false);
      });
    return () => {
      cancelled = true;
    };
  }, [store, listWanted]);

  /** The session's saved messages: the ones loaded, or fetched now and kept. */
  const loadSessionMessages = useCallback(
    (sessionId: string): Promise<ChatMessage[]> => {
      const loaded = store.sessionsRef.current.find((s) => s.id === sessionId);
      if (loaded?.messagesLoaded) return Promise.resolve(loaded.messages);
      const inFlight = store.messageLoads.current.get(sessionId);
      if (inFlight) return inFlight;
      store.messagesFetched.current.add(sessionId);
      const load = apiGetSession(sessionId)
        .then((detail) => {
          const messages = detail.messages.map(serverMessageToLocal);
          store.rememberTurn(sessionId, detail);
          const update = (s: AgentChatSession): AgentChatSession =>
            // Never over what the chat already shows: a turn may have updated it meanwhile.
            s.id === sessionId && !s.messagesLoaded
              ? {
                  ...s,
                  title: detail.title,
                  ...(detail.context
                    ? fromServerContext(detail.context)
                    : {
                        context: s.context,
                        investigation: s.investigation ?? null,
                      }),
                  messages,
                  updatedAt: toTimestamp(detail.updated_at),
                  messagesLoaded: true,
                  branch: fromServerBranch(detail.branch),
                }
              : s;
          store.sessionsRef.current = store.sessionsRef.current.map(update);
          store.setSessions((prev) => prev.map(update));
          return store.sessionsRef.current.find((s) => s.id === sessionId)?.messages ?? messages;
        })
        .catch((error: unknown) => {
          store.messagesFetched.current.delete(sessionId);
          throw error;
        })
        .finally(() => {
          store.messageLoads.current.delete(sessionId);
        });
      store.messageLoads.current.set(sessionId, load);
      return load;
    },
    [store],
  );

  useEffect(() => {
    if (!activeSessionId) return;
    if (store.messagesFetched.current.has(activeSessionId)) return;
    loadSessionMessages(activeSessionId).catch(() => {
      // Asked again the next time the chat is opened.
    });
  }, [store, activeSessionId, loadSessionMessages]);

  const activeSession = useMemo(
    () => sessions.find((s) => s.id === activeSessionId) ?? null,
    [sessions, activeSessionId],
  );

  const switchSession = useCallback(
    (sessionId: string | null) => {
      store.setActiveSessionId(sessionId);
    },
    [store],
  );

  const createNewSession = useCallback(
    (context: TaskChatContext | null = null, options: NewSessionOptions = {}): string => {
      const id = generateId();
      const ts = Date.now();
      const local: AgentChatSession = {
        id,
        title: options.title ?? (context ? contextTitle(context) : DEFAULT_TITLE),
        context,
        investigation: options.investigation ?? null,
        messages: [],
        createdAt: ts,
        updatedAt: ts,
        messagesLoaded: true,
      };
      store.messagesFetched.current.add(id);
      store.sessionsRef.current = [local, ...store.sessionsRef.current];
      store.setSessions((prev) => [local, ...prev]);
      store.setActiveSessionId(id);
      const createPromise = apiCreateSession(local)
        .then(() => {
          store.pendingCreates.current.delete(id);
        })
        .catch((err) => {
          store.pendingCreates.current.delete(id);
          // Roll back if the server refused (e.g. duplicate id).
          store.setSessions((prev) => prev.filter((s) => s.id !== id));
          store.messagesFetched.current.delete(id);
          store.setActiveSessionId((current) => (current === id ? null : current));
          throw err;
        });
      store.pendingCreates.current.set(id, createPromise);
      return id;
    },
    [store],
  );

  const hasSession = useCallback(
    (sessionId: string) => store.sessionsRef.current.some((s) => s.id === sessionId),
    [store],
  );

  const findSessionByContext = useCallback(
    (context: TaskChatContext) => sessions.find((s) => sameContext(s.context, context)) ?? null,
    [sessions],
  );

  const deleteSession = useCallback(
    (sessionId: string) => {
      store.controllers.current.get(sessionId)?.abort();
      // The API stops the deleted chat's turn; nothing of it is restored.
      const who = store.ownerRef.current;
      if (typeof who === "string") forgetStoredTurn(who, sessionId);
      store.endedTurns.current.delete(sessionId);
      store.setDetachedTurns((prev) => withoutKey(prev, sessionId));
      // Its steers go with it, also from the tab's storage.
      store.updateSteers(sessionId, () => []);
      for (const key of store.toReconcile.current) {
        if (key.startsWith(`${sessionId}\0`)) store.toReconcile.current.delete(key);
      }
      store.setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      store.setActiveSessionId((current) => (current === sessionId ? null : current));
      store.messagesFetched.current.delete(sessionId);
      (async () => {
        try {
          await store.awaitCreate(sessionId);
          await apiDeleteSession(sessionId);
        } catch {
          // If delete failed, the session may still exist server-side. Reload.
          apiListSessions().then((list) => {
            store.setSessions(list.map(summaryToSession));
          });
        }
      })();
    },
    [store],
  );

  const renameSession = useCallback(
    (sessionId: string, title: string) => {
      const trimmed = title.trim();
      if (!trimmed) return;
      const update = (s: AgentChatSession): AgentChatSession =>
        s.id === sessionId ? { ...s, title: trimmed } : s;
      store.sessionsRef.current = store.sessionsRef.current.map(update);
      store.setSessions((prev) => prev.map(update));
      (async () => {
        await store.awaitCreate(sessionId);
        apiUpdateSession(sessionId, { title: trimmed }).catch(() => {
          /* swallow — local state is the source of truth until reload */
        });
      })();
    },
    [store],
  );

  const saveTranscript = useCallback(
    (
      sessionId: string,
      messages: ChatMessage[],
      patch: { messages: ServerMessage[]; title?: string },
      seq: number,
    ) => {
      let queue = store.saveQueues.current.get(sessionId);
      if (!queue) {
        queue = { running: false, next: null };
        store.saveQueues.current.set(sessionId, queue);
      }
      const owner = store.ownerRef.current;
      const waiting = queue.next;
      // A derived title the waiting snapshot carried goes with the one replacing it.
      const title = patch.title ?? (waiting?.owner === owner ? waiting?.patch.title : undefined);
      queue.next = {
        owner,
        messages,
        seq,
        patch: title === undefined ? patch : { ...patch, title },
      };
      if (queue.running) return;
      const q = queue;
      q.running = true;
      void (async () => {
        try {
          while (q.next) {
            const job = q.next;
            q.next = null;
            // Saved only for the user who wrote it: never under another sign-in.
            if (job.owner !== store.ownerRef.current) continue;
            try {
              await store.awaitCreate(sessionId);
              if (job.owner !== store.ownerRef.current) continue;
              await apiUpdateSession(sessionId, job.patch);
            } catch {
              // Local state is the source of truth until reload; a steer this save
              // held stays recoverable (see PendingSteer.saving).
              continue;
            }
            store.savedTranscript.current(sessionId, job.messages, job.seq);
          }
        } finally {
          q.running = false;
          if (!q.next && store.saveQueues.current.get(sessionId) === q) {
            store.saveQueues.current.delete(sessionId);
          }
        }
      })();
    },
    [store],
  );

  const updateSessionMessages: UpdateSessionMessages = useCallback(
    (sessionId: string, messages: ChatMessage[], options: { save?: boolean } = {}) => {
      // Derive a sidebar title from the first user message while the session
      // still has the default placeholder, and send it in the same PATCH.
      const session = store.sessionsRef.current.find((s) => s.id === sessionId);
      let derivedTitle: string | undefined;
      if (session?.title === DEFAULT_TITLE) {
        const firstUser = messages.find((m) => m.role === "user");
        if (firstUser?.content) derivedTitle = firstUser.content.slice(0, 50);
      }
      const update = (s: AgentChatSession): AgentChatSession =>
        s.id === sessionId
          ? {
              ...s,
              title: derivedTitle ?? s.title,
              messages,
              updatedAt: Date.now(),
              messagesLoaded: true,
            }
          : s;
      store.sessionsRef.current = store.sessionsRef.current.map(update);
      store.setSessions((prev) => prev.map(update));
      // Shown only: a restore folds the turn over the saved chat and saves once it can.
      if (options.save === false) return;

      const seq = (store.transcriptSeq.current.get(sessionId) ?? 0) + 1;
      store.transcriptSeq.current.set(sessionId, seq);
      const patch: { messages: ServerMessage[]; title?: string } = {
        messages: messages.map(localMessageToServer),
      };
      if (derivedTitle !== undefined) patch.title = derivedTitle;
      saveTranscript(sessionId, messages, patch, seq);
    },
    [store, saveTranscript],
  );

  const setMessageFeedback = useCallback(
    (sessionId: string, index: number, feedback: AnswerFeedback | null) => {
      const session = store.sessionsRef.current.find((s) => s.id === sessionId);
      const message = session?.messages[index];
      if (!session || !message || message.role !== "assistant") return;
      const updated = withFeedback(message, feedback);
      if (!updated) return;
      updateSessionMessages(
        sessionId,
        session.messages.map((m, i) => (i === index ? updated : m)),
      );
    },
    [store, updateSessionMessages],
  );

  return {
    loadSessionMessages,
    activeSession,
    switchSession,
    createNewSession,
    hasSession,
    findSessionByContext,
    deleteSession,
    renameSession,
    updateSessionMessages,
    setMessageFeedback,
  };
}
