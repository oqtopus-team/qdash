"use client";

import { useCallback, useEffect, useRef } from "react";
import { buildHeaders } from "@/lib/agentChat/sseUtils";
import { readStoredTurns } from "@/lib/agentChat/agentTurnStore";
import {
  observedTurnPlacement,
  parseTurnStart,
  recordedTurnPlacement,
  type TurnStart,
} from "@/lib/agentChat/agentObservedTurn";
import {
  ACTIVE_TURN_POLL_MS,
  BASE_URL,
  FOLLOW_RETRY_DELAYS_MS,
  OBSERVED_REFRESH_DELAYS_MS,
  ORPHANED_TURN_MS,
  TURN_CHANNEL,
} from "@/contexts/agentChat/constants";
import { apiActiveTurn, apiGetSession, headersFor } from "@/contexts/agentChat/api";
import {
  sameTranscript,
  serverMessageToLocal,
  withLocalAttachments,
} from "@/contexts/agentChat/wire";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { UpdateSessionMessages } from "@/contexts/agentChat/useSessions";
import type { TurnPlan } from "@/contexts/agentChat/types";

interface FollowElsewhereDeps {
  owner: string | null | undefined;
  project: string | null | undefined;
  isLoadingSessions: boolean;
  activeSessionId: string | null;
  runTurn: (plan: TurnPlan) => void;
  updateSessionMessages: UpdateSessionMessages;
}

/**
 * Turns another window or tab started: follow the one running in the open chat, and
 * take the saved chat when another window changed it while no turn ran here.
 */
export function useFollowElsewhere(store: ChatStore, deps: FollowElsewhereDeps) {
  const { owner, project, isLoadingSessions, activeSessionId, runTurn, updateSessionMessages } =
    deps;
  // Sessions whose running turn is being looked up now.
  const probing = useRef<Set<string>>(new Set());
  // Orphaned recorded turns this window reattached to once, so the server records their end.
  const healedTurns = useRef<Set<string>>(new Set());
  // Per session, the running turn whose start was not saved yet, and how often it was asked again.
  const followRetries = useRef<Map<string, { turn: string; attempt: number }>>(new Map());

  /** The chat holds nothing that is not saved, and nothing here works on it. */
  const idleHere = useCallback(
    (sessionId: string) => {
      const who = store.ownerRef.current;
      return !(
        store.controllers.current.has(sessionId) ||
        store.resuming.current.has(sessionId) ||
        store.pendingCreates.current.has(sessionId) ||
        store.saveQueues.current.has(sessionId) ||
        Boolean(store.detachedRef.current[sessionId]) ||
        (store.steersRef.current[sessionId]?.length ?? 0) > 0 ||
        (store.transcriptSeq.current.get(sessionId) ?? 0) !==
          (store.savedSeq.current.get(sessionId) ?? 0) ||
        (typeof who === "string" && Boolean(readStoredTurns(who)[sessionId]))
      );
    },
    [store],
  );

  /**
   * Take the saved chat when another window changed it while no turn ran here: a turn
   * that started and ended between two checks is never reported as running. Only over
   * a copy that holds nothing unsaved; the thumbnails of this window's own attachments
   * are kept on the messages that did not change.
   */
  const refreshIdle = useCallback(
    async (sessionId: string) => {
      const before = store.sessionsRef.current.find((s) => s.id === sessionId);
      if (!before?.messagesLoaded || !idleHere(sessionId)) return;
      const detail = await apiGetSession(sessionId);
      store.rememberTurn(sessionId, detail);
      const now = store.sessionsRef.current.find((s) => s.id === sessionId);
      if (!now || now.messages !== before.messages || !idleHere(sessionId)) return;
      const messages = withLocalAttachments(
        detail.messages.map(serverMessageToLocal),
        now.messages,
      );
      // A followed answer shown here stays until a saved copy holds at least as much.
      if (store.unconfirmedFold.current.has(sessionId) && messages.length < now.messages.length) {
        return;
      }
      store.unconfirmedFold.current.delete(sessionId);
      if (sameTranscript(messages, now.messages)) return;
      updateSessionMessages(sessionId, messages, { save: false });
    },
    [store, idleHere, updateSessionMessages],
  );

  /**
   * Follow the turn another window or tab of this user runs in the chat, if one does:
   * ask the runtime which turn runs (read-only), reload the saved chat, and reattach
   * with the turn's request ID, which submits nothing. Never for a chat this tab
   * streams, restores, or holds a pointer for, and only in the project the turn was
   * sent from; the runtime names no turn of another project. The turn is placed only
   * over a saved chat that holds the start the turn was sent from (`turn_start`),
   * which the server saves when it starts the turn; until a load holds it, the lookup
   * is repeated a few times.
   */
  const followElsewhere = useCallback(
    async (sessionId: string) => {
      const who = store.ownerRef.current;
      const where = store.projectRef.current;
      if (who === null || where === null) return;
      const stale = () =>
        store.ownerRef.current !== who ||
        store.projectRef.current !== where ||
        !idleHere(sessionId) ||
        !store.sessionsRef.current.some((s) => s.id === sessionId);
      if (probing.current.has(sessionId) || stale()) return;
      probing.current.add(sessionId);
      try {
        // Every request of the turn names the project it was sent from: the open one.
        const projectId = buildHeaders()["X-Project-Id"] ?? null;
        const found = await apiActiveTurn(sessionId, headersFor(projectId));
        if (!found || stale()) return;
        let turnId: string;
        let continuing: boolean;
        let start: TurnStart | null = null;
        let startedAt = Date.now();
        if (!found.running) {
          followRetries.current.delete(sessionId);
          await refreshIdle(sessionId);
          // The server records a turn as running that the runtime does not run: its API
          // process restarted mid-turn and nobody reattached. Reattaching (which submits
          // nothing) has the server record its end from the runtime's store, or that the
          // runtime never got it, instead of showing its progress as running forever.
          const recorded = store.recordedTurnOf(sessionId);
          if (
            !recorded ||
            recorded.status !== "running" ||
            recorded.projectId !== projectId ||
            recorded.startedAt === null ||
            Date.now() - recorded.startedAt < ORPHANED_TURN_MS ||
            healedTurns.current.has(recorded.requestId) ||
            stale()
          ) {
            return;
          }
          healedTurns.current.add(recorded.requestId);
          turnId = recorded.requestId;
          continuing = recorded.continuing;
          startedAt = recorded.startedAt;
        } else {
          if (!found.turn_request_id) return;
          turnId = found.turn_request_id;
          continuing = found.continuing === true;
          start = parseTurnStart(found.turn_start);
          startedAt = found.started_at ?? startedAt;
        }
        if (store.followedTurns.current.get(sessionId) === turnId) return;
        const messagesOf = () =>
          store.sessionsRef.current.find((s) => s.id === sessionId)?.messages;
        const before = messagesOf();
        const detail = await apiGetSession(sessionId, projectId);
        if (stale() || messagesOf() !== before) return;
        const recorded = store.rememberTurn(sessionId, detail);
        const messages = detail.messages.map(serverMessageToLocal);
        // Placed by the turn's identity in the saved chat; else by the start the runtime
        // reports (a turn the server did not record, sent by an older page).
        const byId = recordedTurnPlacement(messages, turnId, continuing, recorded);
        if (byId?.state === "ended") {
          // It ended between the two lookups: the saved chat shows its end.
          followRetries.current.delete(sessionId);
          await refreshIdle(sessionId);
          return;
        }
        if (byId) continuing = byId.continuing;
        const placement = byId ?? observedTurnPlacement(messages, continuing, start);
        if (!placement) {
          // The other window has not saved the turn's start yet: asked again shortly.
          const retry = followRetries.current.get(sessionId);
          const attempt = retry?.turn === turnId ? retry.attempt : 0;
          if (attempt < FOLLOW_RETRY_DELAYS_MS.length) {
            followRetries.current.set(sessionId, { turn: turnId, attempt: attempt + 1 });
            setTimeout(
              () => void store.followRef.current(sessionId),
              FOLLOW_RETRY_DELAYS_MS[attempt],
            );
          }
          return;
        }
        followRetries.current.delete(sessionId);
        store.messagesFetched.current.add(sessionId);
        updateSessionMessages(sessionId, placement.shown, { save: false });
        const controller = new AbortController();
        store.controllers.current.set(sessionId, controller);
        store.observed.current.add(sessionId);
        store.followedTurns.current.set(sessionId, turnId);
        runTurn({
          sessionId,
          controller,
          requestId: turnId,
          projectId,
          history: placement.history,
          shown: placement.shown,
          userAt: placement.userAt,
          continuing,
          original: messages,
          startedAt,
          lastUpdateAt: Date.now(),
          url: `${BASE_URL}/agent/chat/stream`,
          body: {
            session_id: sessionId,
            request_id: turnId,
            message: "",
            conversation_history: [],
          },
          reattach: true,
          restored: false,
          observe: true,
        });
      } catch {
        // Not reachable now: the next check asks again.
      } finally {
        probing.current.delete(sessionId);
      }
    },
    [store, idleHere, refreshIdle, runTurn, updateSessionMessages],
  );
  store.followRef.current = followElsewhere;

  store.afterObserved.current = (sessionId) => {
    const endedWith = store.sessionsRef.current.find((s) => s.id === sessionId)?.messages;
    const reload = (attempt: number) => {
      if (attempt >= OBSERVED_REFRESH_DELAYS_MS.length) return;
      setTimeout(() => {
        const local = store.sessionsRef.current.find((s) => s.id === sessionId);
        // Changed here since (a new message, a stream, a save): this window's copy wins.
        if (
          !local ||
          local.messages !== endedWith ||
          store.controllers.current.has(sessionId) ||
          store.saveQueues.current.has(sessionId)
        ) {
          return;
        }
        apiGetSession(sessionId)
          .then((detail) => {
            const now = store.sessionsRef.current.find((s) => s.id === sessionId);
            if (!now || now.messages !== endedWith || store.controllers.current.has(sessionId)) {
              return;
            }
            const messages = withLocalAttachments(
              detail.messages.map(serverMessageToLocal),
              endedWith,
            );
            // Not saved there yet (or never, its window gone): keep the answer folded here.
            if (messages.length < endedWith.length) {
              reload(attempt + 1);
              return;
            }
            store.unconfirmedFold.current.delete(sessionId);
            updateSessionMessages(sessionId, messages, { save: false });
          })
          .catch(() => reload(attempt + 1));
      }, OBSERVED_REFRESH_DELAYS_MS[attempt]);
    };
    if (endedWith) reload(0);
  };

  // Ask whether another window runs a turn in the open chat: when it opens, when this
  // window is shown or focused again, and every ACTIVE_TURN_POLL_MS while it is shown.
  useEffect(() => {
    if (owner === null || isLoadingSessions || project === null || !activeSessionId) return;
    const sessionId = activeSessionId;
    const check = () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      void followElsewhere(sessionId);
    };
    check();
    const timer = setInterval(check, ACTIVE_TURN_POLL_MS);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    // Another window of this browser started (or reattached to) a turn of this chat.
    let channel: BroadcastChannel | null = null;
    if (typeof BroadcastChannel !== "undefined") {
      try {
        channel = new BroadcastChannel(TURN_CHANNEL);
        channel.onmessage = (event: MessageEvent) => {
          const data = event.data as { owner?: unknown; sessionId?: unknown } | null;
          if (data?.owner === owner && data?.sessionId === sessionId)
            void followElsewhere(sessionId);
        };
      } catch {
        channel = null;
      }
    }
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
      channel?.close();
    };
  }, [owner, project, isLoadingSessions, activeSessionId, followElsewhere]);
}
