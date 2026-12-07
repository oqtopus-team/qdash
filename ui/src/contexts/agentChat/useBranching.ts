"use client";

import { useCallback, useRef, useState } from "react";
import { apiBranchSession } from "@/contexts/agentChat/api";
import { generateId, serverMessageToLocal, summaryToSession } from "@/contexts/agentChat/wire";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { AgentChatSession, BranchReply } from "@/contexts/agentChat/types";

/** Branch a new chat from an answer of another one, and track the branches in flight. */
export function useBranching(store: ChatStore) {
  // Branch requests in flight, by session and answer: a second click joins the first.
  const branchRequests = useRef<Map<string, Promise<string | null>>>(new Map());
  // The new session's ID for a branch request that may have been made, reused by its retry.
  const branchTargets = useRef<Map<string, string>>(new Map());
  const [branching, setBranching] = useState<Record<string, string>>({});

  const branchFrom = useCallback(
    (sessionId: string, entryId: string): Promise<string | null> => {
      const key = `${sessionId}\0${entryId}`;
      const inFlight = branchRequests.current.get(key);
      if (inFlight) return inFlight;
      const targetId = branchTargets.current.get(key) ?? generateId();
      branchTargets.current.set(key, targetId);
      setBranching((prev) => ({ ...prev, [sessionId]: entryId }));
      store.dismissNotice(sessionId);
      const work = (async () => {
        try {
          await store.awaitCreate(sessionId);
          let reply: BranchReply;
          try {
            reply = await apiBranchSession(sessionId, entryId, targetId);
          } catch {
            // Whatever failed, the branch may have been made: keep the target for the retry.
            reply = { ok: false, message: "Something went wrong. Try again.", retryable: true };
          }
          if (!reply.ok) {
            if (!reply.retryable) branchTargets.current.delete(key);
            store.setNotice(sessionId, `Could not branch from this answer: ${reply.message}`);
            return null;
          }
          branchTargets.current.delete(key);
          const detail = reply.session;
          const local: AgentChatSession = {
            ...summaryToSession(detail),
            messages: detail.messages.map(serverMessageToLocal),
            messagesLoaded: true,
          };
          store.messagesFetched.current.add(local.id);
          const add = (list: AgentChatSession[]) => [
            local,
            ...list.filter((s) => s.id !== local.id),
          ];
          store.sessionsRef.current = add(store.sessionsRef.current);
          store.setSessions(add);
          store.setActiveSessionId(local.id);
          return local.id;
        } finally {
          branchRequests.current.delete(key);
          setBranching((prev) => {
            if (prev[sessionId] !== entryId) return prev;
            const { [sessionId]: _done, ...rest } = prev;
            return rest;
          });
        }
      })();
      branchRequests.current.set(key, work);
      return work;
    },
    [store],
  );

  return { branchFrom, branching };
}
