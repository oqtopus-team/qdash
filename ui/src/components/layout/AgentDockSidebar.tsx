"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { lazyComponent } from "@/lib/lazyComponent";
import { useLocation } from "@tanstack/react-router";
import { Bot } from "lucide-react";
import { useChatDock } from "@/contexts/ChatDockContext";
import { useAgentChatSessionContext } from "@/contexts/AgentChatSessionContext";
import {
  clampSidebarWidth,
  clearStoredSidebarWidth,
  DEFAULT_SIDEBAR_WIDTH,
  getStoredSidebarWidth,
  maxSidebarWidth,
  MIN_SIDEBAR_WIDTH,
  setStoredSidebarWidth,
} from "@/lib/chatSidebarWidth";

// The chat UI (markdown, charts, the composer) loads the first time the sidebar opens.
const DockedChatPanel = lazyComponent(
  async () => ({
    default: (await import("@/components/features/chat/DockedChatPanel")).DockedChatPanel,
  }),
  <ChatPanelLoading />,
);

function ChatPanelLoading() {
  return (
    <div className="flex h-full items-center justify-center">
      <span className="loading loading-spinner loading-md" aria-label="Loading chat" />
    </div>
  );
}

/** How far one arrow key moves the edge; with Shift, four times as far. */
const KEY_STEP = 16;

/**
 * The sidebar's width on large screens: remembered, dragged by its left edge
 * or moved with the arrow keys on the focused handle, reset by a double click
 * or Enter, and kept inside the window when that is resized.
 */
function useSidebarWidth() {
  const [width, setWidth] = useState(DEFAULT_SIDEBAR_WIDTH);
  // The widest the window allows; known only in the browser, so set after mount.
  const [limit, setLimit] = useState<number | undefined>(undefined);
  const [dragging, setDragging] = useState(false);
  const widthRef = useRef(width);
  useEffect(() => {
    widthRef.current = width;
  });

  useEffect(() => {
    const stored = getStoredSidebarWidth();
    if (stored !== null) setWidth(clampSidebarWidth(stored, window.innerWidth));
    setLimit(maxSidebarWidth(window.innerWidth));
    // A narrower window must not leave a sidebar wider than it allows.
    const onResize = () => {
      setLimit(maxSidebarWidth(window.innerWidth));
      setWidth((current) => clampSidebarWidth(current, window.innerWidth));
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const startDrag = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = widthRef.current;
    setDragging(true);
    const move = (e: PointerEvent) => {
      // The handle is on the left edge: moving left makes the sidebar wider.
      setWidth(clampSidebarWidth(startWidth + (startX - e.clientX), window.innerWidth));
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      setDragging(false);
      setStoredSidebarWidth(widthRef.current);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  }, []);

  const reset = useCallback(() => {
    setWidth(DEFAULT_SIDEBAR_WIDTH);
    clearStoredSidebarWidth();
  }, []);

  /** Keyboard resizing on the handle: the edge is on the left, so Left widens. */
  const onKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      const max = maxSidebarWidth(window.innerWidth);
      const step = event.shiftKey ? KEY_STEP * 4 : KEY_STEP;
      let next: number | null = null;
      switch (event.key) {
        case "ArrowLeft":
          next = widthRef.current + step;
          break;
        case "ArrowRight":
          next = widthRef.current - step;
          break;
        case "Home":
          next = MIN_SIDEBAR_WIDTH;
          break;
        case "End":
          next = max;
          break;
        case "Enter":
          event.preventDefault();
          reset();
          return;
        default:
          return;
      }
      event.preventDefault();
      const clamped = clampSidebarWidth(next, window.innerWidth);
      setWidth(clamped);
      setStoredSidebarWidth(clamped);
    },
    [reset],
  );

  return { width, limit, dragging, startDrag, reset, onKeyDown };
}

/** The width of the tab the closed sidebar leaves on the right edge, over the page. */
export const AGENT_TAB_WIDTH = "2rem";

/**
 * Whether the Ask Agent tab is on screen: on every page but /chat while the sidebar is closed.
 * The layout reserves room for it at the page's right edge while it is.
 */
export function useAgentTabShown(): boolean {
  const { isOpen } = useChatDock();
  const pathname = useLocation({ select: (location) => location.pathname });
  return pathname !== "/chat" && !isOpen;
}

/**
 * Whether any chat has an answer going, for the closed sidebar's tab: `reconnecting` when a
 * stream is attaching again or a turn is being restored, `working` otherwise, null when none.
 */
function useAgentActivity(): "working" | "reconnecting" | null {
  const { runs, detachedTurns } = useAgentChatSessionContext();
  const live = Object.values(runs ?? {});
  const detached = Object.values(detachedTurns ?? {});
  if (live.length === 0 && detached.length === 0) return null;
  const reconnecting =
    live.some((run) => run.connection?.state === "reconnecting") ||
    detached.some((turn) => turn.reason === "restoring");
  return reconnecting ? "reconnecting" : "working";
}

export function AgentDockSidebar() {
  const { isOpen, openGeneralChat, closeSidebar } = useChatDock();
  const pathname = useLocation({ select: (location) => location.pathname });
  const activity = useAgentActivity();
  const { width, limit, dragging, startDrag, reset, onKeyDown } = useSidebarWidth();

  // The /chat page is the same chat at full size; a second copy beside it is noise.
  if (pathname === "/chat") return null;

  return (
    <>
      {/* Right-edge floating tab — always visible when sidebar is closed */}
      {!isOpen && (
        <button
          onClick={openGeneralChat}
          type="button"
          className="fixed right-0 top-1/2 -translate-y-1/2 z-50 flex flex-col items-center gap-1.5 rounded-l-lg border border-r-0 border-base-300 bg-base-100 py-3 text-base-content/70 shadow-sm transition-colors hover:text-base-content"
          style={{ width: AGENT_TAB_WIDTH }}
          title={
            activity === "reconnecting"
              ? "Ask Agent · reconnecting to an answer"
              : activity
                ? "Ask Agent · an answer is running"
                : "Ask Agent"
          }
          aria-label={
            activity === "reconnecting"
              ? "Ask Agent, reconnecting to an answer"
              : activity
                ? "Ask Agent, an answer is running"
                : "Ask Agent"
          }
          data-activity={activity ?? "idle"}
        >
          {activity && (
            <span
              className={`status status-xs ${activity === "reconnecting" ? "status-warning" : "status-info"}`}
              aria-hidden="true"
            />
          )}
          <Bot className="w-5 h-5" aria-hidden="true" />
          <span className="text-xs font-medium select-none" style={{ writingMode: "vertical-rl" }}>
            Ask Agent
          </span>
        </button>
      )}

      {/* Mobile backdrop */}
      {isOpen && (
        <div
          className="fixed inset-0 z-40 bg-black/40 lg:hidden"
          onClick={closeSidebar}
          aria-hidden="true"
        />
      )}

      {/* Full-screen overlay below lg; inline flex panel of adjustable width at lg+ */}
      <div
        className={`relative bg-base-100 overflow-hidden max-lg:fixed max-lg:inset-y-0 max-lg:right-0 max-lg:z-50 lg:h-screen lg:flex-shrink-0 lg:border-l lg:border-base-300 ${
          dragging ? "" : "transition-[width] duration-300 ease-in-out"
        } ${isOpen ? "max-lg:w-full lg:w-[var(--chat-sidebar-width)]" : "w-0"}`}
        style={{ ["--chat-sidebar-width" as string]: `${isOpen ? width : 0}px` }}
        data-testid="chat-sidebar"
      >
        {isOpen && (
          <>
            {/* Drag handle on the left edge (large screens): a focusable window splitter;
                arrows resize, Home/End go to the limits, Enter and double-click reset. */}
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize chat sidebar"
              aria-valuenow={width}
              aria-valuemin={MIN_SIDEBAR_WIDTH}
              aria-valuemax={limit}
              tabIndex={0}
              title="Drag or use the arrow keys to resize · double-click or Enter to reset"
              onPointerDown={startDrag}
              onDoubleClick={reset}
              onKeyDown={onKeyDown}
              className={`absolute inset-y-0 left-0 z-10 hidden w-1.5 cursor-col-resize lg:block transition-colors hover:bg-primary/40 focus-visible:bg-primary/60 focus-visible:outline-none ${
                dragging ? "bg-primary/60" : "bg-transparent"
              }`}
            />
            <div className="h-full w-screen max-w-full lg:w-[var(--chat-sidebar-width)]">
              <DockedChatPanel onClose={closeSidebar} />
            </div>
          </>
        )}
      </div>
    </>
  );
}
