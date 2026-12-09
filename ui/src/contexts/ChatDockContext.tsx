"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useLocation } from "@tanstack/react-router";
import { useAgentChatSessionContext } from "@/contexts/AgentChatSessionContext";
import type {
  EditProposal,
  InvestigationTarget,
  PageContext,
  TaskChatContext,
} from "@/types/agentChat";
import { matchesEditTarget } from "@/lib/agentEditTarget";
import {
  sameInvestigation,
  investigationKey,
  investigationPrompt,
  investigationTitle,
} from "@/lib/agentInvestigation";

/**
 * What a page tells the chat about itself. A page registers one while it is
 * mounted; without one the dock still names the route and title, so the
 * assistant always knows where the user is.
 */
export interface PageContextProvider {
  /** Read at the moment a turn is sent, so an editor's buffer is current. */
  current(): PageContext | null;
  /**
   * Replace the page's editable code, for an edit the assistant proposed. Returns false when
   * the page refused it (e.g. a dashboard draft that does not parse); the page says why.
   */
  applyCode?(code: string): void | boolean;
  /**
   * Bring the code just applied into view and move focus to it, after the chat stepped aside
   * so the page could be seen. Without it, the page is shown as it is.
   */
  revealAppliedCode?(): void;
  /** Requests the empty chat offers on this page instead of the general ones. */
  suggestions?(): string[];
}

/**
 * What the chat shows about the page next to its composer: the route, title, and whether a
 * turn sent now carries an editor's code. Unlike the page context, it holds no code, so an
 * editor keystroke leaves it unchanged.
 */
export interface PageContextSummary {
  path: string;
  title: string;
  withEditorCode: boolean;
  /** What the editor code is, when it is not a file: a dashboard's draft. */
  editorKind?: "dashboard";
  /** The page's own starter requests for an empty chat. */
  suggestions?: string[];
}

function summarizePage(
  page: PageContext | null,
  suggestions: string[] | undefined,
): PageContextSummary | null {
  return page
    ? {
        path: page.path,
        title: page.title,
        withEditorCode: Boolean(page.flow || page.metricScript || page.dashboard),
        ...(page.dashboard && !page.flow && !page.metricScript
          ? { editorKind: "dashboard" as const }
          : {}),
        ...(suggestions?.length ? { suggestions } : {}),
      }
    : null;
}

function sameSummary(a: PageContextSummary | null, b: PageContextSummary | null): boolean {
  if (a === null || b === null) return a === b;
  return (
    a.path === b.path &&
    a.title === b.title &&
    a.withEditorCode === b.withEditorCode &&
    a.editorKind === b.editorKind &&
    (a.suggestions ?? []).join("\n") === (b.suggestions ?? []).join("\n")
  );
}

/**
 * Where the in-app chat is shown outside the /chat page: the docked sidebar or
 * the floating window that sits above modals. Both render the active session
 * of AgentChatSessionProvider, so a chat moves between them mid-stream.
 */
/** Where an investigation opens: the docked sidebar on a page, the floating window above a modal. */
export type InvestigationSurface = "sidebar" | "mini";

interface ChatDockValue {
  /** Resume the chat about this result, or start one, without opening a surface. */
  focusTaskChat: (context: TaskChatContext) => void;
  isOpen: boolean;
  openTaskChat: (context: TaskChatContext) => void;
  openGeneralChat: () => void;
  /** Show the active session in the sidebar. */
  openSidebar: () => void;
  closeSidebar: () => void;

  miniChat: { isOpen: boolean };
  openMiniChat: (context: TaskChatContext) => void;
  /** Show this session in the floating window, e.g. to follow a streaming answer. */
  openMiniChatForSession: (sessionId: string) => void;
  closeMiniChat: () => void;

  /**
   * Start an AI investigation of a failure, or resume the one already started
   * for it. The first turn is sent once, here; a rerender sends nothing. A
   * resumed chat that turns out to hold no turn is asked again.
   */
  investigate: (target: InvestigationTarget, surface?: InvestigationSurface) => void;
  /**
   * The user left this chat with New chat. When it is an investigation, the
   * next Investigate click for that failure starts a fresh run; the chat itself
   * stays in the history.
   */
  endInvestigation: (sessionId: string | null | undefined) => void;

  /** Tell the chat what this page shows; returns the unregister function for unmount. */
  registerPage: (provider: PageContextProvider) => () => void;
  /**
   * Tell the chat the registered page's state may have changed, e.g. after each commit of its
   * editor. Cheap to call often: the chat rerenders only when its page summary changes.
   */
  refreshPage: () => void;
  /** Subscribe to page summary changes; returns the unsubscribe function. */
  subscribePage: (listener: () => void) => () => void;
  /** The summary of currentPage(), the same object until a shown field changes. */
  pageSummary: () => PageContextSummary | null;
  /** The page a turn sent now would describe; null on the chat page itself. */
  currentPage: () => PageContext | null;
  /** Hand proposed code to the open editor; false when no page takes code. */
  applyCode: (edit: EditProposal) => boolean;
  canApplyCode: boolean;
}

const ChatDockCtx = createContext<ChatDockValue | null>(null);

/**
 * Where the docked sidebar covers the whole page instead of sitting beside it: below the `lg`
 * breakpoint, the exact complement of the `lg:` and `max-lg:` variants AgentDockSidebar uses.
 */
export const SIDEBAR_COVERS_PAGE_QUERY = "not all and (min-width: 64rem)";

function sidebarCoversPage(): boolean {
  return (
    typeof window !== "undefined" && Boolean(window.matchMedia?.(SIDEBAR_COVERS_PAGE_QUERY).matches)
  );
}

export function ChatDockProvider({ children }: { children: React.ReactNode }) {
  const {
    activeSession,
    sessions,
    runs,
    detachedTurns,
    findSessionByContext,
    switchSession,
    createNewSession,
    hasSession,
    sendMessage,
    isLoadingSessions,
    requestSessions,
  } = useAgentChatSessionContext();
  const [isOpen, setIsOpen] = useState(false);
  // Read by applyCode, which keeps one identity across renders.
  const isOpenRef = useRef(isOpen);
  useEffect(() => {
    isOpenRef.current = isOpen;
  }, [isOpen]);
  const [miniOpen, setMiniOpen] = useState(false);
  const pathname = useLocation({ select: (location) => location.pathname });
  const pageProvider = useRef<PageContextProvider | null>(null);
  const [canApplyCode, setCanApplyCode] = useState(false);
  const pageListeners = useRef(new Set<() => void>());

  const refreshPage = useCallback(() => {
    for (const listener of pageListeners.current) listener();
  }, []);

  const subscribePage = useCallback((listener: () => void) => {
    pageListeners.current.add(listener);
    return () => {
      pageListeners.current.delete(listener);
    };
  }, []);

  const registerPage = useCallback(
    (provider: PageContextProvider) => {
      pageProvider.current = provider;
      setCanApplyCode(Boolean(provider.applyCode));
      refreshPage();
      return () => {
        if (pageProvider.current !== provider) return;
        pageProvider.current = null;
        setCanApplyCode(false);
        refreshPage();
      };
    },
    [refreshPage],
  );

  const currentPage = useCallback((): PageContext | null => {
    // The chat page is the chat; there is nothing else on it to describe.
    if (!pathname || pathname.startsWith("/chat")) return null;
    const page = pageProvider.current?.current();
    if (page) return page;
    return {
      path: pathname,
      title: typeof document === "undefined" ? "" : document.title,
    };
  }, [pathname]);

  // The last summary handed out, so an unchanged page returns the same object.
  const lastSummary = useRef<PageContextSummary | null>(null);
  const pageSummary = useCallback((): PageContextSummary | null => {
    const page = currentPage();
    // Page suggestions only while that page's own context is the one a turn describes.
    const next = summarizePage(
      page,
      page && pageProvider.current ? pageProvider.current.suggestions?.() : undefined,
    );
    if (!sameSummary(lastSummary.current, next)) lastSummary.current = next;
    return lastSummary.current;
  }, [currentPage]);

  const applyCode = useCallback((edit: EditProposal): boolean => {
    const provider = pageProvider.current;
    if (!provider?.applyCode || !matchesEditTarget(edit, provider.current())) return false;
    if (provider.applyCode(edit.code) === false) return false;
    // Where the sidebar covers the page, the change applied behind it: step aside so the user
    // sees it. The chat, its session, and the card stay as they are; the tab reopens them. A
    // refused or stale proposal never gets here, so its card stays on screen.
    if (isOpenRef.current && sidebarCoversPage()) {
      isOpenRef.current = false;
      setIsOpen(false);
      provider.revealAppliedCode?.();
    }
    return true;
  }, []);

  // A chat surface on screen needs the session list; it is fetched no earlier.
  useEffect(() => {
    if (isOpen || miniOpen || pathname?.startsWith("/chat")) requestSessions();
  }, [isOpen, miniOpen, pathname, requestSessions]);

  // An action that resumes a chat by looking it up in the session list, held until the list
  // is in. One slot: a second click while it loads replaces the first.
  const afterList = useRef<(() => void) | null>(null);
  const listReady = useRef(!isLoadingSessions);
  const whenListed = useCallback(
    (action: () => void) => {
      if (listReady.current) {
        action();
        return;
      }
      afterList.current = action;
      requestSessions();
    },
    [requestSessions],
  );

  /** Resume the chat about this result, or start one. */
  const resolveContext = useCallback(
    (context: TaskChatContext) => {
      const existing = findSessionByContext(context);
      if (existing) switchSession(existing.id);
      else createNewSession(context);
    },
    [createNewSession, findSessionByContext, switchSession],
  );
  // Read when a held action runs, so it searches the list that arrived, not the empty one.
  const resolveContextRef = useRef(resolveContext);
  useEffect(() => {
    resolveContextRef.current = resolveContext;
  }, [resolveContext]);

  const focusContext = useCallback(
    (context: TaskChatContext) => whenListed(() => resolveContextRef.current(context)),
    [whenListed],
  );

  const openTaskChat = useCallback(
    (context: TaskChatContext) =>
      whenListed(() => {
        resolveContextRef.current(context);
        setMiniOpen(false);
        setIsOpen(true);
      }),
    [whenListed],
  );

  // Whether the active chat has a turn going, streamed or not: reopening the chat shows it.
  const activeBusy = Boolean(
    activeSession && (activeSession.id in runs || activeSession.id in detachedTurns),
  );

  const openGeneralChat = useCallback(() => {
    // Keep the chat the user was in; start fresh only when there is none or it
    // is about a specific result and has no answer going. A running answer is
    // never replaced by an empty chat: the user reopened the chat to see it.
    if (!activeSession || ((activeSession.context || activeSession.investigation) && !activeBusy)) {
      createNewSession(null);
    }
    // One surface at a time: the sidebar replaces the floating window.
    setMiniOpen(false);
    setIsOpen(true);
  }, [activeBusy, activeSession, createNewSession]);

  const openSidebar = useCallback(() => {
    setMiniOpen(false);
    setIsOpen(true);
  }, []);

  const closeSidebar = useCallback(() => setIsOpen(false), []);

  const openMiniChat = useCallback(
    (context: TaskChatContext) =>
      whenListed(() => {
        resolveContextRef.current(context);
        setIsOpen(false);
        setMiniOpen(true);
      }),
    [whenListed],
  );

  const openMiniChatForSession = useCallback(
    (sessionId: string) => {
      switchSession(sessionId);
      setIsOpen(false);
      setMiniOpen(true);
    },
    [switchSession],
  );

  const closeMiniChat = useCallback(() => setMiniOpen(false), []);

  // Investigations started in this tab, by failure. Written in the click handler
  // itself, so a double click resumes the session the first click created.
  const investigations = useRef<Map<string, string>>(new Map());
  // Investigations the user left with New chat: Investigate starts over instead
  // of resuming them, unless the chat is the one on screen.
  const ended = useRef<Set<string>>(new Set());
  const sessionsRef = useRef(sessions);
  const activeIdRef = useRef(activeSession?.id ?? null);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);
  useEffect(() => {
    activeIdRef.current = activeSession?.id ?? null;
  }, [activeSession?.id]);

  const endInvestigation = useCallback((sessionId: string | null | undefined) => {
    if (!sessionId) return;
    const session = sessionsRef.current?.find((s) => s.id === sessionId);
    if (!session?.investigation) return;
    const key = investigationKey(session.investigation);
    // Reset this failure, including older runs loaded from history.
    for (const candidate of sessionsRef.current ?? []) {
      if (sameInvestigation(candidate.investigation, session.investigation)) {
        ended.current.add(candidate.id);
      }
    }
    investigations.current.delete(key);
    // New chat can be followed by Investigate before React renders the switch.
    activeIdRef.current = null;
  }, []);

  // A resumed investigation whose stored chat may hold no turn (its first one
  // was never saved). Checked once its messages are loaded.
  const emptyCheck = useRef<{
    sessionId: string;
    target: InvestigationTarget;
  } | null>(null);

  const askAgainIfEmpty = useCallback(() => {
    const pending = emptyCheck.current;
    if (!pending) return;
    const session = sessionsRef.current?.find((s) => s.id === pending.sessionId);
    if (!session || pending.sessionId !== activeIdRef.current) {
      emptyCheck.current = null;
      return;
    }
    if (!session.messagesLoaded) return;
    emptyCheck.current = null;
    if (session.messages.length > 0) return;
    sendMessage(investigationPrompt(pending.target), {
      sessionId: pending.sessionId,
      page: currentPage(),
    });
  }, [currentPage, sendMessage]);

  useEffect(() => {
    askAgainIfEmpty();
  }, [askAgainIfEmpty, sessions, activeSession?.id]);

  const startInvestigation = useCallback(
    (target: InvestigationTarget, surface: InvestigationSurface = "sidebar") => {
      const key = investigationKey(target);
      const resumable = (id: string) => !ended.current.has(id) || id === activeIdRef.current;
      const known = investigations.current.get(key);
      // Deleting the known run starts fresh instead of reviving older history.
      const resumed =
        known && hasSession(known) && resumable(known)
          ? known
          : known && !hasSession(known)
            ? undefined
            : sessionsRef.current?.find(
                (s) => sameInvestigation(s.investigation, target) && resumable(s.id),
              )?.id;
      if (resumed) {
        investigations.current.set(key, resumed);
        switchSession(resumed);
        // Current before the switch renders, so the check below and a double
        // click see the chat this click opened.
        activeIdRef.current = resumed;
        emptyCheck.current = { sessionId: resumed, target };
        askAgainIfEmpty();
      } else {
        const sessionId = createNewSession(null, {
          title: investigationTitle(target),
          investigation: target,
        });
        investigations.current.set(key, sessionId);
        activeIdRef.current = sessionId;
        emptyCheck.current = null;
        sendMessage(investigationPrompt(target), {
          sessionId,
          page: currentPage(),
        });
      }
      if (surface === "mini") {
        setIsOpen(false);
        setMiniOpen(true);
      } else {
        setMiniOpen(false);
        setIsOpen(true);
      }
    },
    [askAgainIfEmpty, createNewSession, currentPage, hasSession, sendMessage, switchSession],
  );
  const startInvestigationRef = useRef(startInvestigation);
  useEffect(() => {
    startInvestigationRef.current = startInvestigation;
  }, [startInvestigation]);

  /** Resuming needs the listed sessions: until they are in, the investigation waits for them. */
  const investigate = useCallback(
    (target: InvestigationTarget, surface: InvestigationSurface = "sidebar") =>
      whenListed(() => startInvestigationRef.current(target, surface)),
    [whenListed],
  );

  // Run the action held for the list once it is in (or failed: then it starts fresh). The refs
  // above are refreshed first, since effects run in order.
  useEffect(() => {
    listReady.current = !isLoadingSessions;
    if (isLoadingSessions) return;
    const action = afterList.current;
    afterList.current = null;
    action?.();
  }, [isLoadingSessions]);

  const value = useMemo(
    () => ({
      focusTaskChat: focusContext,
      isOpen,
      openTaskChat,
      openGeneralChat,
      openSidebar,
      closeSidebar,
      miniChat: { isOpen: miniOpen },
      openMiniChat,
      openMiniChatForSession,
      closeMiniChat,
      investigate,
      endInvestigation,
      registerPage,
      refreshPage,
      subscribePage,
      pageSummary,
      currentPage,
      applyCode,
      canApplyCode,
    }),
    [
      focusContext,
      isOpen,
      openTaskChat,
      openGeneralChat,
      openSidebar,
      closeSidebar,
      miniOpen,
      openMiniChat,
      openMiniChatForSession,
      closeMiniChat,
      investigate,
      endInvestigation,
      registerPage,
      refreshPage,
      subscribePage,
      pageSummary,
      currentPage,
      applyCode,
      canApplyCode,
    ],
  );

  return <ChatDockCtx.Provider value={value}>{children}</ChatDockCtx.Provider>;
}

export function useChatDock() {
  const ctx = useContext(ChatDockCtx);
  if (!ctx) {
    throw new Error("useChatDock must be used within ChatDockProvider");
  }
  return ctx;
}

/** The dock when there is one; null where the chat renders without it (tests, isolated pages). */
export function useOptionalChatDock(): ChatDockValue | null {
  return useContext(ChatDockCtx);
}

const noDock = () => () => undefined;
const noPage = () => null;

/**
 * The summary of the page a turn sent now would describe, kept current as the page registers,
 * updates, or unregisters and as the route changes; null without a dock or on the chat page.
 */
export function useChatPageSummary(): PageContextSummary | null {
  const dock = useContext(ChatDockCtx);
  const subscribe = dock?.subscribePage ?? noDock;
  const snapshot = dock?.pageSummary ?? noPage;
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
