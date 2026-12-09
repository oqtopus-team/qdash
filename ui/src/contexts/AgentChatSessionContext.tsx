"use client";

import React, { createContext, useContext, useMemo } from "react";
import { useChatStore } from "@/contexts/agentChat/store";
import { useSessions } from "@/contexts/agentChat/useSessions";
import { useRunTurn } from "@/contexts/agentChat/useRunTurn";
import { useTurnActions } from "@/contexts/agentChat/useTurnActions";
import { useSteerReconcile, useSteers } from "@/contexts/agentChat/useSteers";
import { useTurnRestore } from "@/contexts/agentChat/useTurnRestore";
import { useFollowElsewhere } from "@/contexts/agentChat/useFollowElsewhere";
import { useBranching } from "@/contexts/agentChat/useBranching";
import type { AgentChatSessionContextValue } from "@/contexts/agentChat/types";

export type { AgentChatSession, SessionRun } from "@/contexts/agentChat/types";
/** @public The provider's options types, kept importable from the context module. */
export type { NewSessionOptions, SendOptions } from "@/contexts/agentChat/types";
export { STREAM_SILENCE_MS } from "@/contexts/agentChat/constants";

const AgentChatSessionCtx = createContext<AgentChatSessionContextValue | null>(null);

export function AgentChatSessionProvider({
  children,
  owner,
  project,
}: {
  children: React.ReactNode;
  /**
   * The signed-in user, to keep unresolved steers and running turns across a reload
   * for them only: null while not known yet, undefined to keep them in memory only.
   */
  owner?: string | null;
  /**
   * The project the user has open. A turn is followed only in the project it was sent
   * from: null while not known yet (nothing is restored), undefined to follow every turn.
   */
  project?: string | null;
}) {
  // The hooks below run in this order on purpose: their effects keep the order in which
  // the provider loads sessions, resets on sign-in, restores turns, and reconciles steers.
  const {
    store,
    sessions,
    activeSessionId,
    isLoadingSessions,
    runs,
    steers,
    notices,
    restoredFor,
    detachedTurns,
    resumeTick,
  } = useChatStore(owner, project);
  const {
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
  } = useSessions(store, sessions, activeSessionId);
  const runTurn = useRunTurn(store, updateSessionMessages);
  const { sendMessage, stop } = useTurnActions(
    store,
    activeSessionId,
    createNewSession,
    runTurn,
    updateSessionMessages,
  );
  const { findSteer, placeDelivered, checkSteerAt, checkSteer, steer, dismissSteer } = useSteers(
    store,
    owner,
    isLoadingSessions,
    updateSessionMessages,
  );
  useTurnRestore(store, {
    owner,
    project,
    isLoadingSessions,
    resumeTick,
    runTurn,
    loadSessionMessages,
    updateSessionMessages,
  });
  useFollowElsewhere(store, {
    owner,
    project,
    isLoadingSessions,
    activeSessionId,
    runTurn,
    updateSessionMessages,
  });
  useSteerReconcile(store, sessions, steers, restoredFor, {
    findSteer,
    placeDelivered,
    checkSteerAt,
  });
  const { branchFrom, branching } = useBranching(store);

  const steersReady = owner === undefined || (owner !== null && restoredFor === owner);
  const { dismissNotice, subscribeChatEvents } = store;

  const value = useMemo(
    () => ({
      sessions,
      isLoadingSessions,
      activeSessionId,
      activeSession,
      runs,
      switchSession,
      createNewSession,
      hasSession,
      deleteSession,
      renameSession,
      setMessageFeedback,
      findSessionByContext,
      sendMessage,
      stop,
      steers,
      steer,
      checkSteer,
      dismissSteer,
      steersReady,
      notices,
      dismissNotice,
      branchFrom,
      branching,
      detachedTurns,
      subscribeChatEvents,
    }),
    [
      sessions,
      isLoadingSessions,
      activeSessionId,
      activeSession,
      runs,
      switchSession,
      createNewSession,
      hasSession,
      deleteSession,
      renameSession,
      setMessageFeedback,
      findSessionByContext,
      sendMessage,
      stop,
      steers,
      steer,
      checkSteer,
      dismissSteer,
      steersReady,
      notices,
      dismissNotice,
      branchFrom,
      branching,
      detachedTurns,
      subscribeChatEvents,
    ],
  );

  return <AgentChatSessionCtx.Provider value={value}>{children}</AgentChatSessionCtx.Provider>;
}

export function useAgentChatSessionContext() {
  const ctx = useContext(AgentChatSessionCtx);
  if (!ctx) {
    throw new Error("useAgentChatSessionContext must be used within AgentChatSessionProvider");
  }
  return ctx;
}
