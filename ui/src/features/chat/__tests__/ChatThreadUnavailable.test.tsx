import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { ChatThread } from "../ChatThread";

const mocks = vi.hoisted(() => ({
  messages: [] as object[],
  branch: null as object | null,
  send: vi.fn(() => true),
  skillsEnabled: undefined as boolean | undefined,
  contextEnabled: undefined as boolean | undefined,
}));

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);
vi.mock("@/client/agent/agent", async () => ({
  ...(await import("@/test/chatContextMocks")).chatContextClientMocks,
  useGetAgentChatContext: (_sessionId: string, options: { query: { enabled: boolean } }) => {
    mocks.contextEnabled = options.query.enabled;
    return { data: undefined, refetch: () => Promise.resolve() };
  },
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: (options: { query: { enabled: boolean } }) => {
    mocks.skillsEnabled = options.query.enabled;
    return { data: undefined };
  },
}));
vi.mock("@/hooks/useAgentChat", () => ({
  replyAfter: () => undefined,
  useAgentChat: () => ({
    session: { id: "s1", context: null, branch: mocks.branch },
    messages: mocks.messages,
    isLoadingMessages: false,
    isStreaming: false,
    liveTurn: null,
    model: { options: [], selected: { key: "default" }, select: vi.fn() },
    thinking: { choice: "auto", select: vi.fn(), modelDefault: null },
    send: mocks.send,
    stop: vi.fn(),
    steers: [],
    steer: vi.fn(),
    resendSteer: vi.fn(),
    dismissSteer: vi.fn(),
    notice: null,
    dismissNotice: vi.fn(),
    retryLast: vi.fn(),
    canRetryLast: true,
    continueLast: vi.fn(),
    canContinue: true,
    canEditMessage: () => true,
    canBranchAt: () => true,
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({
  useChatSuggestions: () => [{ text: "Summarize the chip", Icon: () => null }],
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "" }) }));
vi.mock("@/features/chat/ChatMessages", () => ({
  AssistantMessage: (props: { canRetry: boolean; canContinue: boolean; canBranch: boolean }) => (
    <p>{`Answer: ${[props.canRetry, props.canContinue, props.canBranch].join()}`}</p>
  ),
  LiveAssistantMessage: () => null,
  UserMessage: ({ canEdit }: { canEdit: boolean }) => <p>{`Question: ${canEdit}`}</p>,
}));

beforeEach(() => {
  mocks.messages = [];
  mocks.branch = null;
  mocks.send.mockClear();
});
afterEach(() => {
  cleanup();
  resetFeatures();
});

describe("ChatThread without the Agent Runtime", () => {
  it.each(["page", "panel", "compact"] as const)(
    "gives the reason and takes no message on the %s surface",
    async (variant) => {
      setFeatureUnavailable("agent_runtime", "Docker Compose only.");
      render(<ChatThread variant={variant} />);

      const notice = screen.getByRole("note");
      expect(notice).toHaveTextContent("Docker Compose only.");
      const box = screen.getByLabelText("Message");
      expect(box).toBeDisabled();
      expect(box).toHaveAttribute("placeholder", "Agent is not available");
      expect(screen.queryByRole("button", { name: "Summarize the chip" })).toBeNull();
      expect(mocks.skillsEnabled).toBe(false);
      // Scoped to the notice: happy-dom applies no CSS, so axe would flag the composer's
      // display:none file input.
      await expectNoA11yViolations(notice);
    },
  );

  it("keeps a stored chat readable but offers nothing that starts a turn", () => {
    mocks.messages = [
      { role: "user", content: "Q1" },
      { role: "assistant", content: "A1", entryId: "5" },
    ];
    const { rerender } = render(<ChatThread variant="page" />);
    expect(screen.getByText("Question: true")).toBeInTheDocument();
    expect(screen.getByText("Answer: true,true,true")).toBeInTheDocument();
    expect(screen.queryByRole("note")).toBeNull();
    expect(mocks.contextEnabled).toBe(true);

    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    rerender(<ChatThread variant="page" />);
    expect(screen.getByText("Question: false")).toBeInTheDocument();
    expect(screen.getByText("Answer: false,false,false")).toBeInTheDocument();
    // The context lives in the runtime: asking for it would only fail.
    expect(mocks.contextEnabled).toBe(false);
  });
});

describe("ChatThread without the agent sandbox", () => {
  const REASON = "Shell and file tools need Docker Compose.";

  it.each(["page", "panel", "compact"] as const)(
    "says so on the %s surface and still takes messages",
    async (variant) => {
      setFeatureUnavailable("agent_sandbox", REASON);
      render(<ChatThread variant={variant} />);

      const notice = screen.getByRole("note");
      expect(notice).toHaveTextContent("Shell and file tools are not available on this server");
      expect(notice).toHaveTextContent(REASON);
      expect(screen.getByLabelText("Message")).toBeEnabled();
      expect(mocks.skillsEnabled).toBe(true);
      fireEvent.click(screen.getByRole("button", { name: "Summarize the chip" }));
      expect(mocks.send).toHaveBeenCalledWith("Summarize the chip", []);
      await expectNoA11yViolations(notice);
    },
  );

  it("does not offer to run Python", () => {
    const { rerender } = render(<ChatThread variant="panel" />);
    expect(screen.getByText(/run Python/)).toBeInTheDocument();
    expect(screen.queryByRole("note")).toBeNull();

    setFeatureUnavailable("agent_sandbox", REASON);
    rerender(<ChatThread variant="panel" />);
    expect(screen.queryByText(/Python/)).toBeNull();
    expect(
      screen.getByText("I can fetch parameters, analyze trends, and plot charts."),
    ).toBeInTheDocument();
  });

  it("keeps the notice in a started chat and names no workspace files of a branch", () => {
    mocks.messages = [{ role: "user", content: "Q1" }];
    mocks.branch = { sessionId: "s0" };
    const { rerender } = render(<ChatThread variant="page" />);
    expect(screen.getByText(/shares that chat's workspace files/)).toBeInTheDocument();

    setFeatureUnavailable("agent_sandbox", REASON);
    rerender(<ChatThread variant="page" />);
    expect(screen.getByRole("note")).toHaveTextContent(REASON);
    expect(screen.getByText(/Branched from another chat/)).toBeInTheDocument();
    expect(screen.queryByText(/workspace files/)).toBeNull();
  });

  it("shows only the Agent Runtime's notice when both are missing", () => {
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    setFeatureUnavailable("agent_sandbox", REASON);
    render(<ChatThread variant="page" />);
    expect(screen.getByRole("note")).toHaveTextContent("Docker Compose only.");
    expect(screen.queryByText(REASON)).toBeNull();
  });
});
