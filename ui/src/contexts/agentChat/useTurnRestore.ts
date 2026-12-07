"use client";

import { useCallback, useEffect, useRef } from "react";
import {
  forgetOtherTurnOwners,
  forgetStoredTurn,
  readStoredTurns,
  type StoredTurn,
} from "@/lib/agentChat/agentTurnStore";
import {
  observedTurnPlacement,
  parseTurnStart,
  recordedTurnPlacement,
} from "@/lib/agentChat/agentObservedTurn";
import type { ChatMessage, DetachedTurn } from "@/types/agentChat";
import {
  ACTIVE_TURN_POLL_MS,
  BASE_URL,
  DETACHED,
  FOLLOW_RETRY_DELAYS_MS,
  RESTORE_GRACE_MS,
  RESTORE_UNPLACEABLE_MESSAGE,
  UNKNOWN_RETRY_DELAYS_MS,
} from "@/contexts/agentChat/constants";
import { apiActiveTurn, apiGetSession, headersFor } from "@/contexts/agentChat/api";
import { serverMessageToLocal, withLocalAttachments, withoutKey } from "@/contexts/agentChat/wire";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { UpdateSessionMessages } from "@/contexts/agentChat/useSessions";
import type { TurnPlan } from "@/contexts/agentChat/types";

interface TurnRestoreDeps {
  owner: string | null | undefined;
  project: string | null | undefined;
  isLoadingSessions: boolean;
  resumeTick: number;
  runTurn: (plan: TurnPlan) => void;
  loadSessionMessages: (sessionId: string) => Promise<ChatMessage[]>;
  updateSessionMessages: UpdateSessionMessages;
}

/**
 * Running turns across reloads, remounts, and projects: follow again each turn this
 * tab started that no stream follows now, from the pointer stored for it.
 */
export function useTurnRestore(store: ChatStore, deps: TurnRestoreDeps) {
  const {
    owner,
    project,
    isLoadingSessions,
    resumeTick,
    runTurn,
    loadSessionMessages,
    updateSessionMessages,
  } = deps;

  /**
   * Reattach to turn `stored` over `placement`, its place in the saved chat: with its
   * request ID, which submits nothing. The runtime streams a running turn from its
   * start, then live, replays an ended one from its store, or says it never got it.
   */
  const reattachStored = useCallback(
    (
      stored: StoredTurn,
      placement: { history: ChatMessage[]; shown: ChatMessage[]; userAt: number },
      continuing: boolean,
      messages: ChatMessage[],
    ) => {
      const { sessionId } = stored;
      if (store.controllers.current.has(sessionId)) return;
      const { history, shown, userAt } = placement;
      // What the turn saved after its start (its answer so far, steers it placed, a
      // failed attempt's error) is not shown under the live answer: the reattached
      // stream replays the turn from its start and places it again.
      if (shown.length !== messages.length || shown.some((m, i) => m !== messages[i])) {
        updateSessionMessages(sessionId, shown, { save: false });
      }
      const controller = new AbortController();
      store.controllers.current.set(sessionId, controller);
      runTurn({
        sessionId,
        controller,
        requestId: stored.requestId,
        projectId: stored.projectId,
        history,
        shown,
        userAt,
        continuing,
        original: messages,
        startedAt: stored.startedAt,
        lastUpdateAt: stored.lastUpdateAt ?? stored.startedAt,
        url: `${BASE_URL}/agent/chat/stream`,
        body: {
          session_id: sessionId,
          request_id: stored.requestId,
          message: "",
          conversation_history: [],
        },
        reattach: true,
        restored: true,
        notified: stored.notified,
      });
    },
    [store, runTurn, updateSessionMessages],
  );

  // Bumped on every project switch: a lookup begun before one never acts after it,
  // even once the user is back in the turn's project (A -> B -> A).
  const projectEpoch = useRef(0);
  const lookupMounted = useRef(true);
  const lookupTimers = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  useEffect(() => {
    lookupMounted.current = true;
    const timers = lookupTimers.current;
    const retries = store.locateRetries.current;
    return () => {
      lookupMounted.current = false;
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
      retries.clear();
    };
  }, [store]);

  const locateRef = useRef<(stored: StoredTurn, attempt?: number) => Promise<void>>(async () => {});

  /**
   * The saved chat held nothing of turn `stored`: ask the runtime whether it runs it
   * (read-only). Running: reload the saved chat, place the turn by its identity or
   * the start the runtime reports, and reattach. Not running: a turn sent a moment
   * ago may not have reached the server yet, so it is asked once more; otherwise the
   * pointer goes, with a notice only when nothing of the turn exists anywhere.
   */
  const locateTurn = useCallback(
    async (stored: StoredTurn, attempt = 0): Promise<void> => {
      const { sessionId } = stored;
      const who = store.ownerRef.current;
      if (
        !lookupMounted.current ||
        typeof who !== "string" ||
        store.locating.current.has(sessionId)
      )
        return;
      const epoch = projectEpoch.current;
      // Only in the project the turn was sent from: elsewhere the restore parks it.
      const inItsProject = () =>
        store.projectRef.current === undefined || store.projectRef.current === stored.projectId;
      const current = () =>
        lookupMounted.current &&
        store.ownerRef.current === who &&
        projectEpoch.current === epoch &&
        inItsProject() &&
        readStoredTurns(who)[sessionId]?.requestId === stored.requestId &&
        !store.controllers.current.has(sessionId);
      // Only the entry this lookup set: one the restore parked meanwhile (the user
      // switched project) stays.
      const settled = () =>
        store.setDetachedTurns((prev) =>
          prev[sessionId]?.requestId === stored.requestId && prev[sessionId].reason === "restoring"
            ? withoutKey(prev, sessionId)
            : prev,
        );
      if (!current()) {
        // A retry that is no longer this chat's to make: the reconnecting state it
        // kept goes; the restore deals with whatever holds the chat now.
        if (attempt > 0) {
          settled();
          store.setResumeTick((tick) => tick + 1);
        }
        return;
      }
      store.locating.current.add(sessionId);
      // The chat says it reconnects meanwhile, and takes no new message that would race the turn.
      store.setDetachedTurns((prev) => ({
        ...prev,
        [sessionId]: {
          reason: "restoring",
          requestId: stored.requestId,
          projectId: stored.projectId,
          startedAt: stored.startedAt,
          activity: stored.activity ?? null,
          lastUpdateAt: stored.lastUpdateAt ?? null,
        },
      }));
      // A reply that came after a project switch is dropped unread; the restore, run
      // again, parks the turn or looks it up afresh in its own project.
      const dropped = () => {
        settled();
        if (store.ownerRef.current === who) store.setResumeTick((tick) => tick + 1);
      };
      const retry = (delays: number[], repeat = false) => {
        if (!lookupMounted.current) return false;
        if (attempt >= delays.length && !repeat) return false;
        store.locateRetries.current.add(sessionId);
        const timer = setTimeout(() => {
          lookupTimers.current.delete(timer);
          store.locateRetries.current.delete(sessionId);
          void locateRef.current(stored, attempt + 1);
        }, delays[attempt] ?? ACTIVE_TURN_POLL_MS);
        lookupTimers.current.add(timer);
        return true;
      };
      const giveUp = (notice: string | null) => {
        settled();
        forgetStoredTurn(who, sessionId, stored.requestId);
        if (notice) store.setNotice(sessionId, notice);
        // Whatever turn runs the chat now (another window's) is followed at once.
        void store.followRef.current(sessionId);
      };
      try {
        const reply = await apiActiveTurn(sessionId, headersFor(stored.projectId)).catch(
          () => null,
        );
        if (!current()) return dropped();
        if (reply?.running && reply.turn_request_id === stored.requestId) {
          const detail = await apiGetSession(sessionId, stored.projectId);
          if (!current()) return dropped();
          const recorded = store.rememberTurn(sessionId, detail);
          const local = store.sessionsRef.current.find((s) => s.id === sessionId)?.messages ?? [];
          const messages = withLocalAttachments(detail.messages.map(serverMessageToLocal), local);
          const continuing = reply.continuing === true;
          const found = recordedTurnPlacement(messages, stored.requestId, continuing, recorded);
          if (found?.state === "ended") {
            updateSessionMessages(sessionId, messages, { save: false });
            giveUp(null);
            return;
          }
          const placement =
            found ?? observedTurnPlacement(messages, continuing, parseTurnStart(reply.turn_start));
          if (placement) {
            settled();
            store.messagesFetched.current.add(sessionId);
            reattachStored(stored, placement, found ? found.continuing : continuing, messages);
            return;
          }
          // The runtime runs it but the saved chat lacks its start: asked again shortly.
          if (!retry(FOLLOW_RETRY_DELAYS_MS)) giveUp(RESTORE_UNPLACEABLE_MESSAGE);
          return;
        }
        // Sent a moment ago: its start may not have reached the server yet.
        if (Date.now() - stored.startedAt < RESTORE_GRACE_MS && retry(FOLLOW_RETRY_DELAYS_MS)) {
          return;
        }
        if (reply === null) {
          // Not known whether the turn runs (the API or the runtime is unreachable, or
          // answered unexpectedly): never taken for gone. The pointer, and what the
          // chat shows, stay; short retries are followed by periodic checks until it can reconnect.
          retry(UNKNOWN_RETRY_DELAYS_MS, true);
          return;
        }
        // Another turn runs the chat now: that one is followed, and nothing is claimed
        // about this one. Nothing runs and nothing was saved: the turn is gone.
        giveUp(reply.running ? null : RESTORE_UNPLACEABLE_MESSAGE);
      } catch {
        // Not reachable now: the pointer stays, and it is asked again shortly.
        if (!current()) dropped();
        else retry(UNKNOWN_RETRY_DELAYS_MS, true);
      } finally {
        store.locating.current.delete(sessionId);
      }
    },
    [store, reattachStored, updateSessionMessages],
  );
  locateRef.current = locateTurn;

  /**
   * Follow a turn this tab started, from its pointer, over the session's saved
   * messages. The turn is found by its identity, the request ID every message the
   * server records for it carries, never by the position the pointer remembers: a
   * steer, a recovered run, or another window's later turn moves it.
   *
   * - Saved as running: reattach (`reattachStored`), which submits nothing.
   * - Saved as ended, or replaced by a later turn: the saved chat already shows it;
   *   the pointer goes, and whatever runs the chat now is followed.
   * - Not in the saved chat: ask the runtime (`locateTurn`).
   */
  const resumeTurn = useCallback(
    (stored: StoredTurn, messages: ChatMessage[]) => {
      const { sessionId } = stored;
      if (store.controllers.current.has(sessionId)) return;
      const who = store.ownerRef.current;
      const recorded = store.recordedTurnOf(sessionId);
      const found = recordedTurnPlacement(messages, stored.requestId, stored.continuing, recorded);
      if (found?.state === "ended") {
        if (typeof who === "string") forgetStoredTurn(who, sessionId, stored.requestId);
        void store.followRef.current(sessionId);
        return;
      }
      if (found) {
        reattachStored(stored, found, found.continuing, messages);
        return;
      }
      // A turn an older page saved carries no request ID: its pointer's position is
      // all there is, and only over a chat that holds no recorded turn from there on.
      const legacy =
        !messages.slice(stored.start).some((m) => m.turnRequestId) &&
        (stored.continuing
          ? messages.length >= stored.start
          : messages.length > stored.start &&
            messages[stored.start].role === "user" &&
            !messages[stored.start].steer);
      if (legacy && (recorded === null || recorded.requestId === stored.requestId)) {
        const history = messages.slice(0, stored.start);
        reattachStored(
          stored,
          {
            history,
            shown: stored.continuing ? history : messages.slice(0, stored.start + 1),
            userAt: stored.continuing ? -1 : stored.start,
          },
          stored.continuing,
          messages,
        );
        return;
      }
      void locateTurn(stored);
    },
    [store, reattachStored, locateTurn],
  );

  // Switched to another project: stop showing turns sent from the previous one. They
  // run on, and the restore below follows them again once the user is back.
  useEffect(() => {
    projectEpoch.current += 1;
    if (typeof project !== "string" || typeof owner !== "string") return;
    const stored = readStoredTurns(owner);
    for (const [sessionId, controller] of store.controllers.current) {
      const sentFrom = store.turnProjects.current.get(sessionId);
      // Only a turn the chat can find again: one whose pointer is stored.
      if (
        sentFrom !== undefined &&
        sentFrom !== project &&
        (store.observed.current.has(sessionId) ||
          stored[sessionId]?.requestId === store.turnRequests.current.get(sessionId))
      ) {
        // A followed turn is found again by asking the runtime once back in its project.
        controller.abort(DETACHED);
      }
    }
    store.setResumeTick((tick) => tick + 1);
  }, [store, project, owner]);

  // Restore the turns this tab started that no stream follows now, once the user,
  // their sessions, and the open project are known: after a reload, a remount, a
  // project switch back, or a detached stream's end.
  useEffect(() => {
    if (typeof owner !== "string" || isLoadingSessions || project === null) return;
    if (store.restoredTurnsFor.current !== owner) {
      forgetOtherTurnOwners(owner);
      store.restoredTurnsFor.current = owner;
    }
    const stored = readStoredTurns(owner);
    const listed = new Set(store.sessionsRef.current.map((s) => s.id));
    const parked: Record<string, DetachedTurn> = {};
    const detachedFor = (turn: StoredTurn, reason: DetachedTurn["reason"]): DetachedTurn => ({
      reason,
      requestId: turn.requestId,
      projectId: turn.projectId,
      startedAt: turn.startedAt,
      activity: turn.activity ?? null,
      lastUpdateAt: turn.lastUpdateAt ?? null,
    });
    const { resuming } = store;
    for (const turn of Object.values(stored)) {
      const { sessionId } = turn;
      // Only into a session this user's list holds; one the server no longer lists is gone.
      if (!listed.has(sessionId)) {
        if (store.sessionsListed.current) forgetStoredTurn(owner, sessionId, turn.requestId);
        continue;
      }
      if (store.controllers.current.has(sessionId)) continue;
      // Ended here, its end shown and being saved: nothing to restore.
      if (store.endedTurns.current.get(sessionId)?.requestId === turn.requestId) continue;
      if (project !== undefined && turn.projectId !== project) {
        parked[sessionId] = detachedFor(turn, "other_project");
        continue;
      }
      if (resuming.current.has(sessionId)) continue;
      if (store.locating.current.has(sessionId) || store.locateRetries.current.has(sessionId)) {
        parked[sessionId] = detachedFor(turn, "restoring");
        continue;
      }
      resuming.current.add(sessionId);
      parked[sessionId] = detachedFor(turn, "restoring");
      void loadSessionMessages(sessionId)
        .then((messages) => {
          if (!resuming.current.delete(sessionId) || store.ownerRef.current !== owner) return;
          const open = store.projectRef.current;
          if (open !== undefined && open !== turn.projectId) {
            store.setDetachedTurns((prev) => ({
              ...prev,
              [sessionId]: detachedFor(turn, "other_project"),
            }));
            return;
          }
          store.setDetachedTurns((prev) => withoutKey(prev, sessionId));
          // Still this turn's pointer: a newer turn, a deletion, or a sign-out wins.
          if (readStoredTurns(owner)[sessionId]?.requestId !== turn.requestId) return;
          resumeTurn(turn, messages);
        })
        .catch(() => {
          // The chat could not be loaded: the pointer stays for the next attempt.
          resuming.current.delete(sessionId);
          store.setDetachedTurns((prev) => withoutKey(prev, sessionId));
        });
    }
    store.setDetachedTurns((prev) => {
      const next: Record<string, DetachedTurn> = { ...parked };
      // A restore still loading keeps its entry until it streams.
      for (const [sessionId, turn] of Object.entries(prev)) {
        if (turn.reason === "restoring" && resuming.current.has(sessionId) && !next[sessionId]) {
          next[sessionId] = turn;
        }
      }
      const same =
        Object.keys(next).length === Object.keys(prev).length &&
        Object.entries(next).every(
          ([id, turn]) =>
            prev[id]?.requestId === turn.requestId && prev[id]?.reason === turn.reason,
        );
      return same ? prev : next;
    });
  }, [store, owner, project, isLoadingSessions, resumeTick, loadSessionMessages, resumeTurn]);
}
