"use client";

import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { buildHeaders } from "@/lib/agentChat/sseUtils";
import { storeSessionSteers } from "@/lib/agentChat/agentSteerStore";
import type { PendingSteer, SteerAnchor } from "@/lib/agentChat/agentSteer";
import { parseRecordedTurn, type RecordedTurn } from "@/lib/agentChat/agentObservedTurn";
import type { ChatMessage, ChatTurnEvent, DetachedTurn } from "@/types/agentChat";
import { UNMOUNTED } from "@/contexts/agentChat/constants";
import type {
  AgentChatSession,
  LoadedSessionDetail,
  ServerMessage,
  SessionRun,
} from "@/contexts/agentChat/types";

/** A mutable cell read by stream code, which outlives the render that started it. */
interface Box<T> {
  current: T;
}

type Setter<T> = Dispatch<SetStateAction<T>>;

interface SaveJob {
  owner: string | null | undefined;
  messages: ChatMessage[];
  seq: number;
  patch: { messages: ServerMessage[]; title?: string };
}

/**
 * The provider's mutable state and its state setters, shared by the chat hooks. It is
 * created once per provider, so callbacks that read it stay stable across renders.
 */
export interface ChatStore {
  /** The signed-in user (see AgentChatSessionProvider's `owner`). */
  ownerRef: Box<string | null | undefined>;
  /** The open project (see AgentChatSessionProvider's `project`). */
  projectRef: Box<string | null | undefined>;
  /** Whether the session list came from the server: only then is a session missing from it gone. */
  sessionsListed: Box<boolean>;
  sessionsRef: Box<AgentChatSession[]>;
  /** Sessions whose messages have already been fetched (or are in flight). */
  messagesFetched: Box<Set<string>>;
  /**
   * The latest turn the server records for each session, as last loaded with its
   * messages, and the project it was loaded in: the server names it only there.
   */
  recordedTurns: Box<Map<string, { project: string | null; turn: RecordedTurn | null }>>;
  /** Detail requests in flight, by session, so the active chat and a restore share one. */
  messageLoads: Box<Map<string, Promise<ChatMessage[]>>>;
  /**
   * POST /sessions in-flight per id. PATCH/DELETE await this so we never
   * hit a 404 from racing against the create.
   */
  pendingCreates: Box<Map<string, Promise<void>>>;
  controllers: Box<Map<string, AbortController>>;
  /** The project each streaming turn was sent from. */
  turnProjects: Box<Map<string, string | null>>;
  /** Turns whose stream ended, by session: their pointer goes once a save holding the end lands. */
  endedTurns: Box<Map<string, { requestId: string; seq: number }>>;
  /** How many transcript updates each session had; a save reports the one it holds. */
  transcriptSeq: Box<Map<string, number>>;
  /** The newest snapshot of each session whose save was acknowledged (see savedTranscript). */
  savedSeq: Box<Map<string, number>>;
  /**
   * Transcript saves by session: at most one PATCH in flight, and the newest
   * snapshot waiting behind it. Each save replaces the whole transcript and the
   * server keeps no version, so an older snapshot must never land after a newer
   * one; one still waiting is replaced by the newer, which holds what it held.
   */
  saveQueues: Box<Map<string, { running: boolean; next: SaveJob | null }>>;
  /** A save of `messages` was acknowledged: the steers it holds are saved with it. */
  savedTranscript: Box<(sessionId: string, messages: ChatMessage[], seq: number) => void>;
  detachedRef: Box<Record<string, DetachedTurn>>;
  /** Sessions whose stream follows a turn another window or tab started (TurnPlan.observe). */
  observed: Box<Set<string>>;
  /**
   * The turn of each session this window last followed to its end: never followed again,
   * also when the runtime still reports it in the moment before it lets go of it.
   */
  followedTurns: Box<Map<string, string>>;
  /**
   * Sessions showing the end of a followed turn that no saved copy confirmed yet: a
   * shorter saved copy does not replace it (the server may not have saved its end yet).
   */
  unconfirmedFold: Box<Set<string>>;
  /** Reload the saved chat once a followed turn ended (see useFollowElsewhere). */
  afterObserved: Box<(sessionId: string) => void>;
  /** Who hears the turns' notable moments (see subscribeChatEvents). */
  chatEventListeners: Box<Set<(event: ChatTurnEvent) => void>>;
  steersRef: Box<Record<string, PendingSteer[]>>;
  /** The user whose stored steers were restored into `steers`. */
  restoredForRef: Box<string | null>;
  /** The stream each steer was sent to, by request ID: a reply after it ended has no stream to report it. */
  steerStreams: Box<Map<string, AbortController>>;
  /** Steer requests whose reply has not come back yet. */
  steerPosts: Box<Set<string>>;
  /** Where the turn streaming in each session starts in its conversation. */
  turnAnchors: Box<Map<string, SteerAnchor>>;
  /** The request ID of the turn streaming in each session; a steer names it. */
  turnRequests: Box<Map<string, string>>;
  /** Steers restored after a reload, by session and request ID, to ask about once the session's messages load. */
  toReconcile: Box<Set<string>>;
  /**
   * After a stream ended: ask about the steers it left unconfirmed, and place the
   * ones the runtime read that no stream placed (see useSteers).
   */
  afterStream: Box<(sessionId: string, controller: AbortController) => void>;
  /** The user whose other users' stored turns were removed. */
  restoredTurnsFor: Box<string | null>;
  /** Sessions whose stored turn is being restored now. */
  resuming: Box<Set<string>>;
  /** Pointers whose turn is being looked up because the saved chat did not hold it. */
  locating: Box<Set<string>>;
  /** Pointers whose lookup waits to be asked again: the restore leaves them to it. */
  locateRetries: Box<Set<string>>;
  /** Follow the turn another window runs in a session (see useFollowElsewhere). */
  followRef: Box<(sessionId: string) => Promise<void>>;

  setSessions: Setter<AgentChatSession[]>;
  setActiveSessionId: Setter<string | null>;
  setIsLoadingSessions: Setter<boolean>;
  setRuns: Setter<Record<string, SessionRun>>;
  setSteers: Setter<Record<string, PendingSteer[]>>;
  setNotices: Setter<Record<string, string>>;
  setRestoredFor: Setter<string | null>;
  setDetachedTurns: Setter<Record<string, DetachedTurn>>;
  setResumeTick: Setter<number>;

  /** Update one session's pending steers, and store them for the signed-in user. */
  updateSteers: (sessionId: string, update: (list: PendingSteer[]) => PendingSteer[]) => void;
  /** Update one session's run, or remove it with `null`. */
  setRun: (sessionId: string, update: ((run: SessionRun) => SessionRun) | null) => void;
  /** Show a notice in one session's chat. */
  setNotice: (sessionId: string, notice: string) => void;
  dismissNotice: (sessionId: string) => void;
  /** Wait for the session's create request, if one is in flight. */
  awaitCreate: (sessionId: string) => Promise<void>;
  /** Keep the recorded turn `detail` names, for the project it was asked from. */
  rememberTurn: (sessionId: string, detail: LoadedSessionDetail) => RecordedTurn | null;
  /** The session's recorded turn as last loaded, only while that project is open. */
  recordedTurnOf: (sessionId: string) => RecordedTurn | null;
  subscribeChatEvents: (listener: (event: ChatTurnEvent) => void) => () => void;
}

type ChatStoreSetters = Pick<
  ChatStore,
  | "setSessions"
  | "setActiveSessionId"
  | "setIsLoadingSessions"
  | "setRuns"
  | "setSteers"
  | "setNotices"
  | "setRestoredFor"
  | "setDetachedTurns"
  | "setResumeTick"
>;

function box<T>(current: T): Box<T> {
  return { current };
}

function withoutEntry<T>(prev: Record<string, T>, key: string): Record<string, T> {
  if (!(key in prev)) return prev;
  const { [key]: _removed, ...rest } = prev;
  return rest;
}

function createChatStore(
  setters: ChatStoreSetters,
  owner: string | null | undefined,
  project: string | null | undefined,
): ChatStore {
  const store: ChatStore = {
    ownerRef: box(owner),
    projectRef: box(project),
    sessionsListed: box(false),
    sessionsRef: box([]),
    messagesFetched: box(new Set()),
    recordedTurns: box(new Map()),
    messageLoads: box(new Map()),
    pendingCreates: box(new Map()),
    controllers: box(new Map()),
    turnProjects: box(new Map()),
    endedTurns: box(new Map()),
    transcriptSeq: box(new Map()),
    savedSeq: box(new Map()),
    saveQueues: box(new Map()),
    savedTranscript: box(() => {}),
    detachedRef: box({}),
    observed: box(new Set()),
    followedTurns: box(new Map()),
    unconfirmedFold: box(new Set()),
    afterObserved: box(() => {}),
    chatEventListeners: box(new Set()),
    steersRef: box({}),
    restoredForRef: box(null),
    steerStreams: box(new Map()),
    steerPosts: box(new Set()),
    turnAnchors: box(new Map()),
    turnRequests: box(new Map()),
    toReconcile: box(new Set()),
    afterStream: box(() => {}),
    restoredTurnsFor: box(null),
    resuming: box(new Set()),
    locating: box(new Set()),
    locateRetries: box(new Set()),
    followRef: box(async () => {}),
    ...setters,

    updateSteers: (sessionId, update) => {
      const apply = (prev: Record<string, PendingSteer[]>) => {
        const list = update(prev[sessionId] ?? []);
        if (list.length === 0) return withoutEntry(prev, sessionId);
        return { ...prev, [sessionId]: list };
      };
      store.steersRef.current = apply(store.steersRef.current);
      setters.setSteers(apply);
      // Stored before any request about it is sent, so a reload finds it.
      const who = store.ownerRef.current;
      if (typeof who === "string") {
        storeSessionSteers(
          who,
          sessionId,
          store.steersRef.current[sessionId] ?? [],
          store.restoredForRef.current !== who,
        );
      }
    },

    setRun: (sessionId, update) => {
      setters.setRuns((prev) => {
        if (update === null) return withoutEntry(prev, sessionId);
        const run = prev[sessionId];
        return run ? { ...prev, [sessionId]: update(run) } : prev;
      });
    },

    setNotice: (sessionId, notice) => {
      setters.setNotices((prev) => ({ ...prev, [sessionId]: notice }));
    },

    dismissNotice: (sessionId) => {
      setters.setNotices((prev) => withoutEntry(prev, sessionId));
    },

    awaitCreate: async (sessionId) => {
      const promise = store.pendingCreates.current.get(sessionId);
      if (promise) {
        try {
          await promise;
        } catch {
          // create errored; rollback happens in createNewSession's catch
        }
      }
    },

    rememberTurn: (sessionId, detail) => {
      const turn = parseRecordedTurn(detail.turn);
      store.recordedTurns.current.set(sessionId, { project: detail.askedProject, turn });
      return turn;
    },

    recordedTurnOf: (sessionId) => {
      const kept = store.recordedTurns.current.get(sessionId);
      const open = buildHeaders()["X-Project-Id"] ?? null;
      return kept && kept.project === open ? kept.turn : null;
    },

    subscribeChatEvents: (listener) => {
      store.chatEventListeners.current.add(listener);
      return () => {
        store.chatEventListeners.current.delete(listener);
      };
    },
  };
  return store;
}

/**
 * The provider's state and the store its hooks share. The refs that mirror props and
 * state are refreshed on every render, so async stream code never reads a stale closure.
 */
export function useChatStore(
  owner: string | null | undefined,
  project: string | null | undefined,
  deferSessionList = false,
) {
  const [sessions, setSessions] = useState<AgentChatSession[]>([]);
  // Whether the session list should be fetched: at once, or once a chat surface asks for it.
  const [sessionsWanted, setSessionsWanted] = useState(!deferSessionList);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [isLoadingSessions, setIsLoadingSessions] = useState(true);
  const [runs, setRuns] = useState<Record<string, SessionRun>>({});
  const [steers, setSteers] = useState<Record<string, PendingSteer[]>>({});
  const [notices, setNotices] = useState<Record<string, string>>({});
  // The user whose stored steers were restored into `steers`.
  const [restoredFor, setRestoredFor] = useState<string | null>(null);
  // Turns of this tab not streamed now (see DetachedTurn).
  const [detachedTurns, setDetachedTurns] = useState<Record<string, DetachedTurn>>({});
  // Bumped when a detached stream has ended, so the restore runs again.
  const [resumeTick, setResumeTick] = useState(0);

  const [store] = useState(() =>
    createChatStore(
      {
        setSessions,
        setActiveSessionId,
        setIsLoadingSessions,
        setRuns,
        setSteers,
        setNotices,
        setRestoredFor,
        setDetachedTurns,
        setResumeTick,
      },
      owner,
      project,
    ),
  );
  store.ownerRef.current = owner;
  store.projectRef.current = project;
  store.sessionsRef.current = sessions;
  store.detachedRef.current = detachedTurns;
  store.steersRef.current = steers;

  // Unmounted (signed out, layout gone): stop watching every turn, so no stream
  // keeps reconnecting with nobody to show it. The turns themselves run on.
  useEffect(() => {
    const live = store.controllers.current;
    return () => {
      for (const controller of live.values()) controller.abort(UNMOUNTED);
    };
  }, [store]);

  return {
    store,
    sessions,
    activeSessionId,
    isLoadingSessions,
    sessionsWanted,
    setSessionsWanted,
    runs,
    steers,
    notices,
    restoredFor,
    detachedTurns,
    resumeTick,
  };
}
