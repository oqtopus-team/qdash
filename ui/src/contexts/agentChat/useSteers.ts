"use client";

import { useCallback, useEffect, useRef } from "react";
import { buildHeaders } from "@/lib/agentChat/sseUtils";
import { createRequestId } from "@/lib/utils/requestId";
import {
  advanceSteer,
  patchSteer,
  placeLateSteer,
  type PendingSteer,
  type SteerReply,
} from "@/lib/agentChat/agentSteer";
import {
  forgetOtherOwners,
  forgetStoredSessions,
  forgetStoredSteers,
  readStoredSteers,
  restoreSteer,
} from "@/lib/agentChat/agentSteerStore";
import { forgetStoredTurn, forgetStoredTurns } from "@/lib/agentChat/agentTurnStore";
import { STEER_CHECK_DELAYS_MS, UNMOUNTED } from "@/contexts/agentChat/constants";
import { apiSteer, apiSteerStatus } from "@/contexts/agentChat/api";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { UpdateSessionMessages } from "@/contexts/agentChat/useSessions";
import type { AgentChatSession } from "@/contexts/agentChat/types";

/**
 * Steers: messages sent to a turn while it streams. Tracks where each one stands,
 * places the ones the runtime read in the saved conversation, and keeps them across
 * a reload for the signed-in user.
 */
export function useSteers(
  store: ChatStore,
  owner: string | null | undefined,
  isLoadingSessions: boolean,
  updateSessionMessages: UpdateSessionMessages,
) {
  const { updateSteers } = store;

  const findSteer = useCallback(
    (sessionId: string, requestId: string) =>
      (store.steersRef.current[sessionId] ?? []).find((s) => s.requestId === requestId),
    [store],
  );

  /** Whether the stream a steer was sent to still runs, and so will report where it landed. */
  const streamLive = useCallback(
    (sessionId: string, requestId: string) => {
      const sentTo = store.steerStreams.current.get(requestId);
      return sentTo !== undefined && store.controllers.current.get(sessionId) === sentTo;
    },
    [store],
  );

  /**
   * Put a steer the runtime read into the saved conversation, once, if no stream
   * placed it. While a stream runs in the session it waits for that stream's end:
   * the stream rewrites the conversation from what it started with.
   */
  const placeDelivered = useCallback(
    (sessionId: string, requestId: string) => {
      if (store.controllers.current.has(sessionId)) return;
      const pending = findSteer(sessionId, requestId);
      if (!pending || pending.status !== "delivered" || pending.unplaced || pending.saving) return;
      const session = store.sessionsRef.current.find((s) => s.id === sessionId);
      const placed = session ? placeLateSteer(session.messages, pending) : null;
      if (!placed) {
        updateSteers(sessionId, (list) => patchSteer(list, requestId, { unplaced: true }));
        return;
      }
      // Kept until a save holding it is acknowledged; saved also when the chat
      // already shows it, which may not be saved yet.
      updateSteers(sessionId, (list) => patchSteer(list, requestId, { saving: true }));
      store.steerStreams.current.delete(requestId);
      updateSessionMessages(sessionId, placed);
    },
    [store, findSteer, updateSessionMessages, updateSteers],
  );

  store.savedTranscript.current = (sessionId, messages, seq) => {
    if (seq > (store.savedSeq.current.get(sessionId) ?? 0)) {
      store.savedSeq.current.set(sessionId, seq);
    }
    // The turn's end is saved: a reload has nothing of it left to restore.
    const ended = store.endedTurns.current.get(sessionId);
    if (ended && seq >= ended.seq && !store.controllers.current.has(sessionId)) {
      store.endedTurns.current.delete(sessionId);
      const who = store.ownerRef.current;
      if (typeof who === "string") forgetStoredTurn(who, sessionId, ended.requestId);
    }
    const saved = new Set(messages.flatMap((m) => (m.steer ? [m.steer.requestId] : [])));
    if (
      !(store.steersRef.current[sessionId] ?? []).some((s) => s.saving && saved.has(s.requestId))
    ) {
      return;
    }
    updateSteers(sessionId, (list) => list.filter((s) => !(s.saving && saved.has(s.requestId))));
  };

  const checkSteerRef = useRef<(sessionId: string, requestId: string, attempt: number) => void>(
    () => {},
  );

  /**
   * What a steer request or a status lookup reported. While the steer's stream runs,
   * it reports where the steer lands; after it ended, queued means the runtime has
   * not settled it yet, so the chat asks again.
   */
  const applyReply = useCallback(
    (sessionId: string, requestId: string, reply: SteerReply, attempt: number) => {
      const live = streamLive(sessionId, requestId);
      let { status } = reply;
      if (status === "queued" && !live) status = "unconfirmed";
      if (status === "unconfirmed" && live) status = "sending";
      updateSteers(sessionId, (list) =>
        patchSteer(advanceSteer(list, requestId, status, reply.reason, reply.entryId), requestId, {
          checking: false,
        }),
      );
      if (status === "delivered") {
        if (!live) placeDelivered(sessionId, requestId);
      } else if (reply.status === "queued" && !live) {
        if (attempt < STEER_CHECK_DELAYS_MS.length) {
          updateSteers(sessionId, (list) => patchSteer(list, requestId, { checking: true }));
          setTimeout(
            () => checkSteerRef.current(sessionId, requestId, attempt + 1),
            STEER_CHECK_DELAYS_MS[attempt],
          );
        }
      } else if (reply.status === "unconfirmed" && attempt === 0) {
        // The request got no answer: ask the store, which fences the request ID if it never landed.
        checkSteerRef.current(sessionId, requestId, 1);
      }
    },
    [placeDelivered, streamLive, updateSteers],
  );

  /** Ask the runtime's store where a steer stands. Never sends it, and never starts a run. */
  const checkSteerAt = useCallback(
    (sessionId: string, requestId: string, attempt: number) => {
      const pending = findSteer(sessionId, requestId);
      if (!pending || (pending.status !== "unconfirmed" && pending.status !== "sending")) return;
      updateSteers(sessionId, (list) => patchSteer(list, requestId, { checking: true }));
      void apiSteerStatus(sessionId, requestId, pending.projectId).then((reply) =>
        applyReply(sessionId, requestId, reply, Math.max(attempt, 1)),
      );
    },
    [applyReply, findSteer, updateSteers],
  );
  checkSteerRef.current = checkSteerAt;

  const checkSteer = useCallback(
    (sessionId: string, requestId: string) => checkSteerAt(sessionId, requestId, 1),
    [checkSteerAt],
  );

  // After a stream ended: ask about the steers it left unconfirmed, and place the
  // ones the runtime read that no stream placed (also those that waited for it).
  store.afterStream.current = (sessionId, controller) => {
    for (const pending of store.steersRef.current[sessionId] ?? []) {
      const sentHere = store.steerStreams.current.get(pending.requestId) === controller;
      if (pending.status === "delivered") placeDelivered(sessionId, pending.requestId);
      else if (
        sentHere &&
        (pending.status === "unconfirmed" || pending.status === "sending") &&
        !pending.checking &&
        !store.steerPosts.current.has(pending.requestId)
      ) {
        // A steer whose request is still on its way is settled by its reply instead.
        checkSteerAt(sessionId, pending.requestId, 0);
      }
    }
  };

  // Another user signed in, or the user signed out: nothing of theirs stays here.
  const previousOwner = useRef(owner);
  useEffect(() => {
    const previous = previousOwner.current;
    previousOwner.current = owner;
    if (previous === owner || typeof previous !== "string") return;
    store.restoredForRef.current = null;
    store.setRestoredFor(null);
    store.steersRef.current = {};
    store.setSteers({});
    store.steerStreams.current.clear();
    store.toReconcile.current.clear();
    // No stream of theirs goes on showing; their turns run on in the runtime.
    for (const controller of store.controllers.current.values()) controller.abort(UNMOUNTED);
    store.endedTurns.current.clear();
    store.restoredTurnsFor.current = null;
    store.resuming.current.clear();
    store.setDetachedTurns({});
    if (owner === null) {
      forgetStoredSteers(previous);
      forgetStoredTurns(previous);
    }
  }, [store, owner]);

  // Restore the steers a reload left unresolved, once the user and their sessions are known.
  useEffect(() => {
    if (typeof owner !== "string" || isLoadingSessions || store.restoredForRef.current === owner)
      return;
    forgetOtherOwners(owner);
    const stored = readStoredSteers(owner);
    const listed = new Set(store.sessionsRef.current.map((s) => s.id));
    const gone: string[] = [];
    for (const [sessionId, list] of Object.entries(stored)) {
      // Only into a session this user's list holds; one the server no longer lists is gone.
      if (!listed.has(sessionId)) {
        if (store.sessionsListed.current) gone.push(sessionId);
        continue;
      }
      const restored = list.map(restoreSteer);
      updateSteers(sessionId, (current) => {
        const known = new Set(current.map((s) => s.requestId));
        return [...restored.filter((s) => !known.has(s.requestId)), ...current];
      });
      for (const s of restored) store.toReconcile.current.add(`${sessionId}\0${s.requestId}`);
    }
    if (gone.length) forgetStoredSessions(owner, gone);
    store.restoredForRef.current = owner;
    // Steers sent before this kept in memory only, or merged with the stored ones: store them now.
    for (const sessionId of Object.keys(store.steersRef.current)) {
      updateSteers(sessionId, (list) => list);
    }
    store.setRestoredFor(owner);
  }, [store, owner, isLoadingSessions, updateSteers]);

  const steer = useCallback(
    (sessionId: string, text: string) => {
      const trimmed = text.trim();
      const controller = store.controllers.current.get(sessionId);
      const turnRequestId = store.turnRequests.current.get(sessionId);
      if (!trimmed || !controller || !turnRequestId) return false;
      const requestId = createRequestId();
      // Every later request about this steer names the project it was sent from.
      const projectId = buildHeaders()["X-Project-Id"] ?? null;
      store.steerStreams.current.set(requestId, controller);
      updateSteers(sessionId, (list) => [
        ...list,
        {
          requestId,
          text: trimmed,
          status: "sending",
          projectId,
          anchor: store.turnAnchors.current.get(sessionId),
        },
      ]);
      store.steerPosts.current.add(requestId);
      void apiSteer(sessionId, requestId, turnRequestId, trimmed, projectId).then((reply) => {
        store.steerPosts.current.delete(requestId);
        applyReply(sessionId, requestId, reply, 0);
      });
      return true;
    },
    [store, applyReply, updateSteers],
  );

  const dismissSteer = useCallback(
    (sessionId: string, requestId: string) => {
      store.steerStreams.current.delete(requestId);
      updateSteers(sessionId, (list) => list.filter((s) => s.requestId !== requestId));
    },
    [store, updateSteers],
  );

  return { findSteer, placeDelivered, checkSteerAt, checkSteer, steer, dismissSteer };
}

/**
 * Ask where each restored steer stands once its session's messages are loaded and
 * no stream runs there: status only, never sent again. One already in the saved
 * conversation is done; one the runtime read is placed there, approximately.
 */
export function useSteerReconcile(
  store: ChatStore,
  sessions: AgentChatSession[],
  steers: Record<string, PendingSteer[]>,
  restoredFor: string | null,
  actions: Pick<ReturnType<typeof useSteers>, "findSteer" | "placeDelivered" | "checkSteerAt">,
) {
  const { findSteer, placeDelivered, checkSteerAt } = actions;
  const { updateSteers } = store;
  useEffect(() => {
    for (const key of [...store.toReconcile.current]) {
      const [sessionId, requestId] = key.split("\0");
      const session = sessions.find((s) => s.id === sessionId);
      if (!session) {
        store.toReconcile.current.delete(key);
        continue;
      }
      if (!session.messagesLoaded || store.controllers.current.has(sessionId)) continue;
      store.toReconcile.current.delete(key);
      const pending = findSteer(sessionId, requestId);
      if (!pending) continue;
      if (session.messages.some((m) => m.steer?.requestId === requestId)) {
        updateSteers(sessionId, (list) => list.filter((s) => s.requestId !== requestId));
      } else if (pending.status === "delivered") {
        placeDelivered(sessionId, requestId);
      } else if (pending.status === "unconfirmed" && !pending.checking) {
        checkSteerAt(sessionId, requestId, 1);
      }
    }
  }, [store, sessions, steers, restoredFor, findSteer, placeDelivered, checkSteerAt, updateSteers]);
}
