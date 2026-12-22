import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";
import type { ChatMessage as AgentMessage } from "@/types/agentChat";
import { ChatThread } from "../ChatThread";

const chat: {
  sessionId: string;
  messages: AgentMessage[];
  streaming: boolean;
} = { sessionId: "s1", messages: [], streaming: false };
const stop = vi.fn();

vi.mock("@/client/agent/agent", async () => ({
  ...(await import("@/test/chatContextMocks")).chatContextClientMocks,
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useAgentChat", () => ({
  replyAfter: () => undefined,
  answerFeedback: () => null,
  useAgentChat: () => ({
    session: { id: chat.sessionId, context: null },
    messages: chat.messages,
    isLoadingMessages: false,
    isStreaming: chat.streaming,
    liveTurn: null,
    model: { options: [], selected: { key: "default" }, select: vi.fn() },
    thinking: { choice: "auto", select: vi.fn(), modelDefault: null },
    send: vi.fn(),
    stop,
    steers: [],
    steer: vi.fn(),
    resendSteer: vi.fn(),
    dismissSteer: vi.fn(),
    notice: null,
    dismissNotice: vi.fn(),
    continueLast: vi.fn(),
    canContinue: false,
    canRetryLast: false,
    canEditMessage: () => false,
    canBranchAt: () => false,
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({ useChatSuggestions: () => [] }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "" }) }));
vi.mock("@/lib/viewTransition", () => ({ withViewTransition: (update: () => void) => update() }));
vi.mock("@/components/charts/ExpandablePlotlyChart", () => ({
  ExpandablePlotlyChart: () => <div data-testid="plot" />,
}));

const SIDE_QUERY = "(min-width: 1024px)";
const originalMatchMedia = window.matchMedia;
function setWide(wide: boolean) {
  window.matchMedia = (query: string) =>
    ({ ...originalMatchMedia(query), matches: wide && query === SIDE_QUERY }) as MediaQueryList;
}

beforeEach(() => {
  chat.sessionId = "s1";
  chat.streaming = false;
  stop.mockClear();
  setWide(true);
});
afterEach(() => {
  cleanup();
  window.matchMedia = originalMatchMedia;
});

const user = (content: string): AgentMessage => ({ role: "user", content });
/** An answer with some text and one composed view titled `title`. */
const uiAnswer = (title: string): AgentMessage => ({
  role: "assistant",
  content: JSON.stringify({
    assessment: null,
    blocks: [
      { type: "text", content: `About ${title}`, chart: null },
      {
        type: "ui",
        content: null,
        chart: null,
        ui: {
          version: 1,
          fallback: `${title} as text`,
          spec: {
            root: "c",
            elements: {
              c: { type: "Card", props: { title }, children: ["m"] },
              m: { type: "Metric", props: { label: "T1", value: 42 }, children: [] },
            },
          },
        },
      },
    ],
  }),
});
const textAnswer = (text: string): AgentMessage => ({ role: "assistant", content: text });

const panel = () => screen.queryByRole("region", { name: "Pinned view" });
const openButtons = () => screen.getAllByRole("button", { name: "Open in panel" });

function renderThread(variant: "page" | "panel" = "page") {
  const view = renderWithRouter(<ChatThread variant={variant} />);
  return { ...view, rerenderThread: () => view.rerender(<ChatThread variant={variant} />) };
}

describe("artifact panel on a wide page", () => {
  it("keeps the block inline and shows it beside the conversation", async () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();
    expect(panel()).toBeNull();

    fireEvent.click(openButtons()[0]);

    const region = panel();
    expect(region).not.toBeNull();
    expect(within(region!).getByRole("heading", { name: "Q01 summary" })).toBeInTheDocument();
    expect(within(region!).getByText(/does not refresh/)).toBeInTheDocument();
    // The inline view stays, and its action now closes the panel.
    expect(screen.getAllByRole("heading", { name: "Q01 summary" })).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Close panel" })).toBeInTheDocument();
    expect(screen.getByRole("separator", { name: "Resize pinned view" })).toBeInTheDocument();
    expect(within(region!).getByRole("heading", { name: "Pinned view" })).toHaveFocus();
    // Scoped to what this feature adds; the composer is checked with its own tests.
    await expectNoA11yViolations(region!);
    await expectNoA11yViolations(screen.getAllByTestId("chat-ui-block")[0]);
  });

  it("switches to a block from an earlier reply and stays as new messages arrive", () => {
    chat.messages = [user("q1"), uiAnswer("Q01 summary"), user("q2"), uiAnswer("Q02 summary")];
    const { rerenderThread } = renderThread();

    fireEvent.click(openButtons()[1]);
    expect(within(panel()!).getByRole("heading", { name: "Q02 summary" })).toBeInTheDocument();

    fireEvent.click(openButtons()[0]);
    expect(within(panel()!).getByRole("heading", { name: "Q01 summary" })).toBeInTheDocument();
    expect(within(panel()!).queryByRole("heading", { name: "Q02 summary" })).toBeNull();

    chat.messages = [...chat.messages, user("q3"), textAnswer("A later answer")];
    rerenderThread();
    expect(screen.getByText("A later answer")).toBeInTheDocument();
    expect(within(panel()!).getByRole("heading", { name: "Q01 summary" })).toBeInTheDocument();
  });

  it("closes from its button, from the inline action, and on Escape without stopping the answer", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    chat.streaming = true;
    renderThread();

    fireEvent.click(openButtons()[0]);
    fireEvent.click(within(panel()!).getByRole("button", { name: "Close pinned view" }));
    expect(panel()).toBeNull();

    fireEvent.click(openButtons()[0]);
    fireEvent.click(screen.getByRole("button", { name: "Close panel" }));
    expect(panel()).toBeNull();

    fireEvent.click(openButtons()[0]);
    fireEvent.keyDown(within(panel()!).getByRole("heading", { name: "Pinned view" }), {
      key: "Escape",
    });
    expect(panel()).toBeNull();
    expect(stop).not.toHaveBeenCalled();
  });

  it("clears the selection when the chat switches", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    const { rerenderThread } = renderThread();
    fireEvent.click(openButtons()[0]);

    chat.sessionId = "s2";
    chat.messages = [user("other"), uiAnswer("Q09 summary")];
    rerenderThread();
    expect(panel()).toBeNull();

    // Coming back does not bring the old selection back.
    chat.sessionId = "s1";
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    rerenderThread();
    expect(panel()).toBeNull();
  });

  it("clears the selection when its block disappears or its answer is replaced", () => {
    chat.messages = [user("q1"), uiAnswer("Q01 summary"), user("q2"), uiAnswer("Q02 summary")];
    const { rerenderThread } = renderThread();
    fireEvent.click(openButtons()[1]);

    // An edit of the earlier message drops everything after it.
    chat.messages = chat.messages.slice(0, 2);
    rerenderThread();
    expect(panel()).toBeNull();

    fireEvent.click(openButtons()[0]);
    expect(panel()).not.toBeNull();
    // A regenerated answer at the same place is another answer, not the one opened.
    chat.messages = [user("q1"), uiAnswer("Q01 regenerated")];
    rerenderThread();
    expect(panel()).toBeNull();
  });

  it("keeps the selection when only the answer's rating changes", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    const { rerenderThread } = renderThread();
    fireEvent.click(openButtons()[0]);

    const rated = JSON.parse(chat.messages[1].content) as Record<string, unknown>;
    chat.messages = [
      chat.messages[0],
      { ...chat.messages[1], content: JSON.stringify({ ...rated, feedback: { rating: "up" } }) },
    ];
    rerenderThread();
    expect(within(panel()!).getByRole("heading", { name: "Q01 summary" })).toBeInTheDocument();
  });

  it.each([
    [
      "its close button",
      () => fireEvent.click(within(panel()!).getByRole("button", { name: "Close pinned view" })),
    ],
    [
      "Escape",
      () =>
        fireEvent.keyDown(within(panel()!).getByRole("heading", { name: "Pinned view" }), {
          key: "Escape",
        }),
    ],
  ])("returns focus to the opening button after %s", async (_, dismiss) => {
    chat.messages = [user("q1"), uiAnswer("Q01 summary"), user("q2"), uiAnswer("Q02 summary")];
    renderThread();

    const opener = openButtons()[0];
    opener.focus();
    fireEvent.click(opener);
    expect(within(panel()!).getByRole("heading", { name: "Pinned view" })).toHaveFocus();
    await expectNoA11yViolations(panel()!);

    act(() => dismiss());
    expect(panel()).toBeNull();
    expect(opener).toHaveFocus();
  });

  it("restores focus without scrolling the conversation", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    const opener = openButtons()[0];
    opener.focus();
    fireEvent.click(opener);
    const focus = vi.spyOn(opener, "focus");
    fireEvent.click(within(panel()!).getByRole("button", { name: "Close pinned view" }));
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
    expect(opener).toHaveFocus();
  });

  it("keeps the opener when the layout switches to the full-screen view", async () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    const { rerenderThread } = renderThread();

    const opener = openButtons()[0];
    opener.focus();
    fireEvent.click(opener);
    expect(within(panel()!).getByRole("heading", { name: "Pinned view" })).toHaveFocus();

    setWide(false);
    rerenderThread();
    const dialog = screen.getByRole("dialog", { name: "Pinned view" });
    expect(panel()).toBeNull();

    act(() => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Back to chat" }));
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("keeps focus on the inline action that closes the panel", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    fireEvent.click(openButtons()[0]);
    const inlineClose = screen.getByRole("button", { name: "Close panel" });
    inlineClose.focus();
    fireEvent.click(inlineClose);
    expect(panel()).toBeNull();
    expect(inlineClose).toHaveFocus();
  });

  it("falls back to the composer when nothing focusable opened the side panel", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    (document.activeElement as HTMLElement | null)?.blur();
    fireEvent.click(openButtons()[0]);
    fireEvent.click(within(panel()!).getByRole("button", { name: "Close pinned view" }));
    expect(screen.getByPlaceholderText("Ask a question")).toHaveFocus();
  });

  it("offers no panel for a block that falls back to text", () => {
    chat.messages = [
      user("q"),
      {
        role: "assistant",
        content: JSON.stringify({
          assessment: null,
          blocks: [
            {
              type: "ui",
              content: null,
              chart: null,
              ui: { version: 99, spec: {}, fallback: "Newer view as text" },
            },
          ],
        }),
      },
    ];
    renderThread();
    expect(screen.getByText("Newer view as text")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open in panel" })).toBeNull();
  });
});

describe("artifact panel on a narrow screen", () => {
  beforeEach(() => setWide(false));

  it("opens full screen with a way back to the chat", async () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    fireEvent.click(openButtons()[0]);
    const dialog = screen.getByRole("dialog", { name: "Pinned view" });
    expect(within(dialog).getByRole("heading", { name: "Q01 summary" })).toBeInTheDocument();
    expect(screen.queryByRole("separator")).toBeNull();
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Back to chat" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes on Escape without stopping the answer", () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    chat.streaming = true;
    renderThread();

    fireEvent.click(openButtons()[0]);
    const dialog = screen.getByRole("dialog", { name: "Pinned view" });
    act(() => {
      fireEvent.keyDown(dialog, { key: "Escape" });
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(stop).not.toHaveBeenCalled();
  });

  it.each([
    [
      "Back to chat",
      (dialog: HTMLElement) =>
        fireEvent.click(within(dialog).getByRole("button", { name: "Back to chat" })),
    ],
    ["Escape", (dialog: HTMLElement) => fireEvent.keyDown(dialog, { key: "Escape" })],
  ])("returns focus to the opening button after %s", async (_, dismiss) => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    const opener = openButtons()[0];
    opener.focus();
    fireEvent.click(opener);
    const dialog = screen.getByRole("dialog", { name: "Pinned view" });
    await waitFor(() => expect(dialog).toContainElement(document.activeElement as HTMLElement));

    act(() => dismiss(dialog));
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("restores focus to the opener without scrolling the conversation", async () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    const opener = openButtons()[0];
    opener.focus();
    fireEvent.click(opener);
    const dialog = screen.getByRole("dialog", { name: "Pinned view" });
    await waitFor(() => expect(dialog).toContainElement(document.activeElement as HTMLElement));
    const focus = vi.spyOn(opener, "focus");

    act(() => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Back to chat" }));
    });
    await waitFor(() => expect(focus).toHaveBeenCalledWith({ preventScroll: true }));
    expect(opener).toHaveFocus();
  });

  it("falls back to the composer when nothing focusable opened it", async () => {
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread();

    (document.activeElement as HTMLElement | null)?.blur();
    fireEvent.click(openButtons()[0]);
    fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
    await waitFor(() => expect(screen.getByPlaceholderText("Ask a question")).toHaveFocus());
  });

  it("uses the full-screen view in the docked panel even on a wide screen", () => {
    setWide(true);
    chat.messages = [user("q"), uiAnswer("Q01 summary")];
    renderThread("panel");

    fireEvent.click(openButtons()[0]);
    expect(screen.getByRole("dialog", { name: "Pinned view" })).toBeInTheDocument();
    expect(panel()).toBeNull();
  });
});
