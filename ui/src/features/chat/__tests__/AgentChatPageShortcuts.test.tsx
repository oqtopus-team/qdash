import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { AgentChatPage } from "../AgentChatPage";

const switchSession = vi.hoisted(() => vi.fn());

vi.mock("@/contexts/AgentChatSessionContext", () => ({
  useAgentChatSessionContext: () => ({
    sessions: [],
    activeSession: {
      id: "s1",
      title: "Readout drift",
      messages: [{ role: "user", content: "q" }],
      messagesLoaded: false,
      context: null,
      investigation: null,
    },
    activeSessionId: "s1",
    isLoadingSessions: false,
    runs: {},
    detachedTurns: {},
    switchSession,
    deleteSession: vi.fn(),
    renameSession: vi.fn(),
  }),
}));
vi.mock("@/contexts/ChatDockContext", () => ({ useOptionalChatDock: () => null }));
vi.mock("@/features/chat/ChatSidebar", () => ({
  ChatSidebar: () => null,
  RenameInput: () => null,
  SessionMenu: () => null,
}));
vi.mock("@/features/chat/ChatShareDialog", () => ({ ChatShareDialog: () => null }));
vi.mock("@/features/chat/ChatThread", () => ({
  ChatThread: () => <textarea aria-label="Message" />,
}));
vi.mock("@/features/chat/ChatTurnStatus", () => ({
  ChatStatusLine: () => null,
  useChatStatus: () => null,
}));
vi.mock("@/lib/viewTransition", () => ({ withViewTransition: (update: () => void) => update() }));

afterEach(() => {
  cleanup();
  switchSession.mockClear();
});

describe("AgentChatPage shortcuts", () => {
  it("starts a new chat with Mod+Shift+O, from the message field too", () => {
    const view = render(<AgentChatPage />);
    const field = view.getByRole("textbox", { name: "Message" });
    field.focus();

    // Tests pin a non-Mac platform, where Mod is Control.
    fireEvent.keyDown(field, { key: "O", ctrlKey: true, shiftKey: true, bubbles: true });

    expect(switchSession).toHaveBeenCalledWith(null);
  });

  it("ignores the chord without Shift", () => {
    render(<AgentChatPage />);

    fireEvent.keyDown(document.body, { key: "o", ctrlKey: true, bubbles: true });

    expect(switchSession).not.toHaveBeenCalled();
  });
});
