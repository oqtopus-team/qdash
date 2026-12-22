import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import type { AgentChatContextResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { ChatThread } from "../ChatThread";

const chat = vi.hoisted(() => ({
  streaming: false,
  sessionId: "s1",
  send: vi.fn(),
  startChat: vi.fn(),
  usage: undefined as AgentChatContextResponse | undefined,
  refetch: vi.fn(),
  compact: vi.fn(),
  handoff: vi.fn(),
}));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: () => ({ data: undefined }),
  useGetAgentChatContext: (_sessionId: string, options: { query: { enabled: boolean } }) => ({
    data: options.query.enabled && chat.usage ? { data: chat.usage } : undefined,
    refetch: chat.refetch,
  }),
  useCompactAgentChatContext: () => ({ mutateAsync: chat.compact, isPending: false }),
  useHandoffAgentChatSession: () => ({ mutateAsync: chat.handoff, isPending: false }),
}));
vi.mock("@/hooks/useAgentChat", () => ({
  replyAfter: () => undefined,
  useAgentChat: () => ({
    session: { id: chat.sessionId, context: null },
    messages: [
      { role: "user", content: "Q1" },
      { role: "assistant", content: "A1", entryId: "5" },
      { role: "user", content: "Q2" },
      { role: "assistant", content: "A2", entryId: "19" },
    ],
    isLoadingMessages: false,
    isStreaming: chat.streaming,
    liveTurn: chat.streaming ? { steps: [], startedAt: 0 } : null,
    model: { options: [], selected: { key: "default" }, select: vi.fn() },
    thinking: { choice: "auto", select: vi.fn(), modelDefault: null },
    send: chat.send,
    stop: vi.fn(),
    steers: [],
    steer: vi.fn(() => true),
    resendSteer: vi.fn(),
    dismissSteer: vi.fn(),
    notice: null,
    dismissNotice: vi.fn(),
    continueLast: vi.fn(),
    canContinue: false,
    canEditMessage: () => false,
    canBranchAt: () => false,
    startChat: chat.startChat,
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({ useChatSuggestions: () => [] }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "" }) }));
vi.mock("@/features/chat/ChatMessages", () => ({
  AssistantMessage: ({ message }: { message: { content: string } }) => <p>{message.content}</p>,
  LiveAssistantMessage: () => null,
  UserMessage: ({ message }: { message: { content: string } }) => <p>{message.content}</p>,
}));
vi.mock("@/lib/viewTransition", () => ({ withViewTransition: (update: () => void) => update() }));

const USAGE: AgentChatContextResponse = {
  estimated_tokens: 150_000,
  context_window: 200_000,
  utilization: 0.75,
  active_message_count: 4,
  compaction_count: 2,
  // The summary (21) is written after the entries it keeps, from Q2's entry (11) on.
  latest_compaction: {
    entry_id: "21",
    first_kept_entry_id: "11",
    summary: "## Goal\n- Compare T1 on Q12",
  },
  model: { provider: "anthropic", name: "claude-test" },
};

function before(first: Node, second: Node) {
  return Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function typeAndSend(text: string) {
  const box = screen.getByRole("textbox", { name: "Message" });
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

beforeEach(() => {
  localStorage.clear();
  chat.streaming = false;
  chat.sessionId = "s1";
  chat.usage = USAGE;
  chat.send.mockReset().mockReturnValue(true);
  chat.startChat.mockReset();
  chat.refetch.mockReset().mockResolvedValue(undefined);
  chat.compact.mockReset();
  chat.handoff.mockReset();
});
afterEach(cleanup);

describe("ChatThread context", () => {
  it("shows the context meter and the compaction boundary before the first kept entry", () => {
    render(<ChatThread variant="page" />);

    expect(screen.getByRole("button", { name: /Context: 75% used/ }).className).toMatch(
      /text-warning/,
    );
    const banner = screen.getByText(/Earlier messages were summarized \(2 times\)/);
    // After A1 (entry 5); the kept Q2 and A2 (entry 19) stay below it, though the summary
    // entry (21) is newer than A2.
    expect(before(screen.getByText("A1"), banner)).toBe(true);
    expect(before(banner, screen.getByText("Q2"))).toBe(true);
    expect(before(banner, screen.getByText("A2"))).toBe(true);
    fireEvent.click(banner);
    expect(screen.getByText(/Compare T1 on Q12/)).toBeVisible();
  });

  it("puts the boundary inside a turn whose question was summarized", () => {
    chat.usage = {
      ...USAGE,
      latest_compaction: { entry_id: "21", first_kept_entry_id: "19", summary: "s" },
    };
    render(<ChatThread variant="page" />);

    const banner = screen.getByText(/Earlier messages were summarized/);
    expect(before(screen.getByText("Q2"), banner)).toBe(true);
    expect(before(banner, screen.getByText("A2"))).toBe(true);
  });

  it("shows neither before the context is known", () => {
    chat.usage = undefined;
    render(<ChatThread variant="page" />);
    expect(screen.queryByRole("button", { name: /Context:/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Earlier messages were summarized/)).not.toBeInTheDocument();
  });

  it("compacts on /compact with its focus instead of sending a message", async () => {
    chat.compact.mockResolvedValue({ data: { compacted: true, summary: "s", context: USAGE } });
    render(<ChatThread variant="page" />);

    typeAndSend("/compact keep chip IDs");
    await waitFor(() =>
      expect(chat.compact).toHaveBeenCalledWith({
        sessionId: "s1",
        data: { instructions: "keep chip IDs" },
      }),
    );
    expect(chat.send).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("");
    expect(
      await screen.findByText("Earlier messages were summarized to free up context."),
    ).toBeInTheDocument();
    expect(chat.refetch).toHaveBeenCalled();

    chat.compact.mockResolvedValue({ data: { compacted: false, summary: null, context: USAGE } });
    typeAndSend("/compact");
    await waitFor(() =>
      expect(chat.compact).toHaveBeenLastCalledWith({ sessionId: "s1", data: {} }),
    );
    expect(await screen.findByText(/Nothing to compact yet/)).toBeInTheDocument();
  });

  it("refuses /compact while an answer streams and reports a refused compaction", async () => {
    chat.streaming = true;
    const { rerender } = render(<ChatThread variant="page" />);

    typeAndSend("/compact");
    expect(
      await screen.findByText("Wait for the answer to finish before compacting."),
    ).toBeInTheDocument();
    expect(chat.compact).not.toHaveBeenCalled();
    // Kept in the composer, to send once the answer is done.
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("/compact");

    chat.streaming = false;
    rerender(<ChatThread variant="page" />);
    chat.compact.mockRejectedValue({
      response: { data: { detail: "The chat is answering. Try again when it has finished." } },
    });
    typeAndSend("/compact");
    expect(
      await screen.findByText("The chat is answering. Try again when it has finished."),
    ).toBeInTheDocument();
  });

  it("hands off to a new chat with the brief in the composer", async () => {
    chat.handoff.mockResolvedValue({
      data: { prompt: "## Goal\n- Plot T1 of Q12", title: "T1 follow-up" },
    });
    // Starting the chat switches the thread to the new session, as the chat context does.
    chat.startChat.mockImplementation(() => {
      chat.sessionId = "s2";
      return "s2";
    });
    const { rerender } = render(<ChatThread variant="page" />);

    fireEvent.click(screen.getByRole("button", { name: /Context: 75% used/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Handoff to new chat" }));
    const dialog = await screen.findByRole("dialog", { name: "Continue in a new chat" });
    await expectNoA11yViolations();
    fireEvent.change(screen.getByLabelText("What should the new chat focus on?"), {
      target: { value: "plot the trend" },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    });

    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(chat.handoff).toHaveBeenCalledWith({
      sessionId: "s1",
      data: { goal: "plot the trend" },
    });
    expect(chat.startChat).toHaveBeenCalledWith("T1 follow-up");
    rerender(<ChatThread variant="page" />);
    // The brief survives the switch to the new session, unsent.
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue(
        "## Goal\n- Plot T1 of Q12",
      ),
    );
    expect(chat.send).not.toHaveBeenCalled();
    // The chat handed off from keeps no copy of the brief.
    chat.sessionId = "s1";
    rerender(<ChatThread variant="page" />);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("");
  });

  it("keeps the dialog open with the reason when the brief fails", async () => {
    chat.handoff.mockRejectedValue({
      response: { data: { detail: "The model could not write the brief. Try again." } },
    });
    render(<ChatThread variant="page" />);

    fireEvent.click(screen.getByRole("button", { name: /Context: 75% used/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Handoff to new chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start new chat" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The model could not write the brief. Try again.",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(chat.startChat).not.toHaveBeenCalled();
  });
});
