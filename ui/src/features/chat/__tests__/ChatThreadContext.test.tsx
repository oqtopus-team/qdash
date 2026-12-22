import { QueryClient } from "@tanstack/react-query";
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
  retryLast: vi.fn(),
  continueLast: vi.fn(),
  queryClient: undefined as unknown,
}));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: () => ({ data: undefined }),
  useGetAgentChatContext: (_sessionId: string, options: { query: { enabled: boolean } }) => ({
    data: options.query.enabled && chat.usage ? { data: chat.usage } : undefined,
    refetch: chat.refetch,
  }),
  getGetAgentChatContextQueryKey: (sessionId: string) => [
    `/agent/chat/sessions/${sessionId}/context`,
  ],
  // Runs the hook's own success callback, as TanStack Query does, with the test's client.
  useCompactAgentChatContext: (options?: {
    mutation?: {
      onSuccess?: (data: unknown, variables: unknown, result: unknown, context: unknown) => unknown;
    };
  }) => ({
    mutateAsync: async (variables: unknown) => {
      const response = await chat.compact(variables);
      await options?.mutation?.onSuccess?.(response, variables, undefined, {
        client: chat.queryClient,
      });
      return response;
    },
  }),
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
    retryLast: chat.retryLast,
    canRetryLast: true,
    continueLast: chat.continueLast,
    canContinue: true,
    canEditMessage: () => true,
    canBranchAt: () => false,
    startChat: chat.startChat,
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({ useChatSuggestions: () => [] }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "" }) }));
vi.mock("@/features/chat/ChatMessages", () => ({
  AssistantMessage: ({
    message,
    canRetry,
    canContinue,
  }: {
    message: { content: string };
    canRetry: boolean;
    canContinue: boolean;
  }) => (
    <p data-can-retry={String(canRetry)} data-can-continue={String(canContinue)}>
      {message.content}
    </p>
  ),
  LiveAssistantMessage: () => null,
  UserMessage: ({ message, canEdit }: { message: { content: string }; canEdit: boolean }) => (
    <p data-can-edit={String(canEdit)}>{message.content}</p>
  ),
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
  queryClient = new QueryClient();
  vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue(undefined);
  chat.queryClient = queryClient;
  chat.handoff.mockReset();
});
afterEach(cleanup);

let queryClient: QueryClient;
const renderThread = () => render(<ChatThread variant="page" />);
const contextKey = (sessionId: string) => ({
  queryKey: [`/agent/chat/sessions/${sessionId}/context`],
});
/** A compaction that stays pending until its `finish` is called. */
function pendingCompaction() {
  let finish: () => void = () => {};
  chat.compact.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = () => resolve({ data: { compacted: true, summary: "s", context: USAGE } });
      }),
  );
  return { finish: () => act(async () => finish()) };
}

describe("ChatThread context", () => {
  it("shows the context meter and the compaction boundary before the first kept entry", () => {
    renderThread();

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
    renderThread();

    const banner = screen.getByText(/Earlier messages were summarized/);
    expect(before(screen.getByText("Q2"), banner)).toBe(true);
    expect(before(banner, screen.getByText("A2"))).toBe(true);
  });

  it("shows neither before the context is known", () => {
    chat.usage = undefined;
    renderThread();
    expect(screen.queryByRole("button", { name: /Context:/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Earlier messages were summarized/)).not.toBeInTheDocument();
  });

  it("compacts on /compact with its focus instead of sending a message", async () => {
    chat.compact.mockResolvedValue({ data: { compacted: true, summary: "s", context: USAGE } });
    renderThread();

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
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith(contextKey("s1"));

    chat.compact.mockResolvedValue({ data: { compacted: false, summary: null, context: USAGE } });
    typeAndSend("/compact");
    await waitFor(() =>
      expect(chat.compact).toHaveBeenLastCalledWith({ sessionId: "s1", data: {} }),
    );
    expect(await screen.findByText(/Nothing to compact yet/)).toBeInTheDocument();
  });

  it("refuses /compact while an answer streams and reports a refused compaction", async () => {
    chat.streaming = true;
    const { rerender } = renderThread();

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
    const { rerender } = renderThread();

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
    renderThread();

    fireEvent.click(screen.getByRole("button", { name: /Context: 75% used/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Handoff to new chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start new chat" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The model could not write the brief. Try again.",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(chat.startChat).not.toHaveBeenCalled();
  });

  it("starts no turn while a compaction holds the chat, and offers turns once it ends", async () => {
    const compaction = pendingCompaction();
    const { rerender } = renderThread();
    typeAndSend("/compact");
    expect(await screen.findByText("Compacting context…")).toBeInTheDocument();

    typeAndSend("Plot T1 of Q12");
    expect(chat.send).not.toHaveBeenCalled();
    // Kept, to send once the compaction is done.
    const box = screen.getByRole("textbox", { name: "Message" });
    expect(box).toHaveValue("Plot T1 of Q12");
    expect(box).toBeEnabled();
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(screen.getByText("A2")).toHaveAttribute("data-can-retry", "false");
    expect(screen.getByText("A2")).toHaveAttribute("data-can-continue", "false");
    expect(screen.getByText("Q2")).toHaveAttribute("data-can-edit", "false");

    await compaction.finish();
    rerender(<ChatThread variant="page" />);
    expect(screen.queryByText("Compacting context…")).not.toBeInTheDocument();
    expect(screen.getByText("A2")).toHaveAttribute("data-can-retry", "true");
    expect(screen.getByText("Q2")).toHaveAttribute("data-can-edit", "true");
    typeAndSend("Plot T1 of Q12");
    expect(chat.send).toHaveBeenCalledWith("Plot T1 of Q12", []);
  });

  it("tracks the compactions of two chats running at once apart", async () => {
    const first = pendingCompaction();
    const second = pendingCompaction();
    const { rerender } = renderThread();
    typeAndSend("/compact");
    await waitFor(() => expect(chat.compact).toHaveBeenCalledTimes(1));

    chat.sessionId = "s2";
    rerender(<ChatThread variant="page" />);
    // s1's compaction holds only s1.
    expect(screen.queryByText("Compacting context…")).not.toBeInTheDocument();
    typeAndSend("/compact");
    await waitFor(() =>
      expect(chat.compact).toHaveBeenLastCalledWith({ sessionId: "s2", data: {} }),
    );
    expect(screen.getByText("Compacting context…")).toBeInTheDocument();

    chat.sessionId = "s1";
    rerender(<ChatThread variant="page" />);
    expect(screen.getByText("Compacting context…")).toBeInTheDocument();
    expect(screen.getByText("A2")).toHaveAttribute("data-can-retry", "false");

    await second.finish();
    expect(screen.getByText("Compacting context…")).toBeInTheDocument();
    await first.finish();
    expect(screen.queryByText("Compacting context…")).not.toBeInTheDocument();
    expect(screen.getByText("A2")).toHaveAttribute("data-can-retry", "true");
  });

  it("reads the context again after a turn that replaced the last answer", () => {
    const { rerender } = renderThread();
    expect(chat.refetch).not.toHaveBeenCalled();

    // A retry streams and ends with as many messages as before.
    chat.streaming = true;
    rerender(<ChatThread variant="page" />);
    expect(chat.refetch).not.toHaveBeenCalled();
    chat.streaming = false;
    rerender(<ChatThread variant="page" />);
    expect(chat.refetch).toHaveBeenCalledTimes(1);

    rerender(<ChatThread variant="page" />);
    expect(chat.refetch).toHaveBeenCalledTimes(1);
  });

  it("keeps a compaction that ends after a switch in its own chat: notice and cached context", async () => {
    const compaction = pendingCompaction();
    const { rerender } = renderThread();
    typeAndSend("/compact");
    await waitFor(() => expect(chat.compact).toHaveBeenCalledTimes(1));
    chat.sessionId = "s2";
    rerender(<ChatThread variant="page" />);

    await compaction.finish();
    expect(screen.queryByText(/Earlier messages were summarized to free/)).not.toBeInTheDocument();
    // s1's cached context is marked stale, so returning to s1 reads it again; s2's is kept.
    expect(queryClient.invalidateQueries).toHaveBeenCalledTimes(1);
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith(contextKey("s1"));

    chat.sessionId = "s1";
    rerender(<ChatThread variant="page" />);
    expect(
      screen.getByText("Earlier messages were summarized to free up context."),
    ).toBeInTheDocument();
  });
});
