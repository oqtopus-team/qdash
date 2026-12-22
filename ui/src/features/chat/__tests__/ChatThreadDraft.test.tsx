import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { MAX_CHAT_DRAFT_CHARS, returnChatDraft } from "@/lib/chatDrafts";
import { ChatThread } from "../ChatThread";

const { chat, send } = vi.hoisted(() => ({
  chat: { sessionId: "s1", messages: [] as { role: string; content: string }[] },
  send: vi.fn(),
}));
vi.mock("@/client/agent/agent", async () => ({
  ...(await import("@/test/chatContextMocks")).chatContextClientMocks,
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useAgentChat", () => ({
  replyAfter: () => undefined,
  useAgentChat: () => ({
    session: { id: chat.sessionId, context: null },
    messages: chat.messages,
    isLoadingMessages: false,
    isStreaming: false,
    liveTurn: null,
    model: { options: [], selected: { key: "default" }, select: vi.fn() },
    thinking: { choice: "auto", select: vi.fn(), modelDefault: null },
    send,
    stop: vi.fn(),
    steers: [],
    steer: vi.fn(),
    resendSteer: vi.fn(),
    dismissSteer: vi.fn(),
    notice: null,
    dismissNotice: vi.fn(),
    continueLast: vi.fn(),
    canContinue: false,
    canEditMessage: () => false,
    canBranchAt: () => false,
    rateAnswer: vi.fn(),
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({ useChatSuggestions: () => [] }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "alice" }) }));
vi.mock("@/features/chat/ChatMessages", () => ({
  AssistantMessage: ({ onQuote }: { onQuote?: (quote: string) => void }) => (
    <button type="button" onClick={() => onQuote?.("> T1 is 45 us.")}>
      Quote in reply
    </button>
  ),
  LiveAssistantMessage: () => null,
  UserMessage: () => null,
}));
vi.mock("@/lib/viewTransition", () => ({ withViewTransition: (update: () => void) => update() }));

afterEach(cleanup);
beforeEach(() => {
  localStorage.clear();
  chat.sessionId = "s1";
  chat.messages = [];
  send.mockReset();
  send.mockReturnValue(true);
});

const box = () => screen.getByRole("textbox", { name: "Message" });

describe("ChatThread drafts", () => {
  it("keeps each chat's unsent text when switching chats", () => {
    const view = render(<ChatThread variant="page" />);
    fireEvent.change(box(), { target: { value: "draft in s1" } });

    chat.sessionId = "s2";
    view.rerender(<ChatThread variant="page" />);
    expect(box()).toHaveValue("");
    fireEvent.change(box(), { target: { value: "draft in s2" } });

    chat.sessionId = "s1";
    view.rerender(<ChatThread variant="page" />);
    expect(box()).toHaveValue("draft in s1");
  });

  it("restores the draft after a reload and forgets it once sent", () => {
    render(<ChatThread variant="panel" />);
    fireEvent.change(box(), { target: { value: "unsent question" } });
    cleanup();

    render(<ChatThread variant="panel" />);
    expect(box()).toHaveValue("unsent question");
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(send).toHaveBeenCalledWith("unsent question", []);
    expect(box()).toHaveValue("");
    cleanup();

    render(<ChatThread variant="panel" />);
    expect(box()).toHaveValue("");
  });

  it("keeps the draft when the send is refused", () => {
    send.mockReturnValue(false);
    render(<ChatThread variant="compact" />);
    fireEvent.change(box(), { target: { value: "try again later" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(box()).toHaveValue("try again later");
  });
});

describe("ChatThread refused messages and long drafts", () => {
  it("puts a message the server refused back in the composer, ahead of newer text", () => {
    render(<ChatThread variant="page" />);
    fireEvent.change(box(), { target: { value: "What is T1?" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(box()).toHaveValue("");
    fireEvent.change(box(), { target: { value: "And T2?" } });
    act(() => returnChatDraft("s1", "What is T1?"));
    expect(box()).toHaveValue("What is T1?\n\nAnd T2?");
  });

  it("says when the text is not kept as a draft", () => {
    render(<ChatThread variant="page" />);
    fireEvent.change(box(), { target: { value: "x".repeat(MAX_CHAT_DRAFT_CHARS + 1) } });
    expect(screen.getByRole("status")).toHaveTextContent(/not kept as a draft/i);
    fireEvent.change(box(), { target: { value: "short" } });
    expect(screen.queryByRole("status")).toBeNull();
  });
});

describe("ChatThread quote-reply", () => {
  it("adds the quote to the draft and focuses the composer", () => {
    chat.messages = [
      { role: "user", content: "Check Q0" },
      { role: "assistant", content: "T1 is 45 us." },
    ];
    render(<ChatThread variant="page" />);
    fireEvent.change(box(), { target: { value: "Why?" } });
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    fireEvent.click(screen.getByRole("button", { name: "Quote in reply" }));
    expect(box()).toHaveValue("Why?\n\n> T1 is 45 us.\n\n");
    expect(box()).toHaveFocus();
  });
});
