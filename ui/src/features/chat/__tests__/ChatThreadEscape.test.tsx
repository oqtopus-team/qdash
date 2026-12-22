import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ChatThread } from "../ChatThread";

const chat = vi.hoisted(() => ({ streaming: true, stop: vi.fn() }));

vi.mock("@/client/agent/agent", async () => ({
  ...(await import("@/test/chatContextMocks")).chatContextClientMocks,
  useGetAgentPreferences: () => ({ data: undefined }),
  useListAgentSkills: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useAgentChat", () => ({
  replyAfter: () => undefined,
  useAgentChat: () => ({
    session: { id: "s1", context: null },
    messages: [{ role: "user", content: "q" }],
    isLoadingMessages: false,
    isStreaming: chat.streaming,
    liveTurn: chat.streaming ? { steps: [], startedAt: 0 } : null,
    model: { options: [], selected: { key: "default" }, select: vi.fn() },
    thinking: { choice: "auto", select: vi.fn(), modelDefault: null },
    send: vi.fn(),
    stop: chat.stop,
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
  }),
}));
vi.mock("@/hooks/useChatSuggestions", () => ({ useChatSuggestions: () => [] }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null, username: "" }) }));
vi.mock("@/features/chat/ChatMessages", () => ({
  AssistantMessage: () => null,
  LiveAssistantMessage: () => <div data-testid="live" />,
  UserMessage: () => null,
}));
vi.mock("@/lib/viewTransition", () => ({ withViewTransition: (update: () => void) => update() }));

afterEach(() => {
  cleanup();
  chat.streaming = true;
  chat.stop.mockClear();
  document.body.innerHTML = "";
});

/** Presses Escape on the focused element, so it bubbles to the document as a real press does. */
function pressEscape(init: KeyboardEventInit = {}) {
  return fireEvent.keyDown(document.activeElement ?? document.body, {
    key: "Escape",
    bubbles: true,
    cancelable: true,
    ...init,
  });
}

describe("Escape in a chat thread", () => {
  it("stops the streaming answer, from the composer too", () => {
    render(<ChatThread variant="page" />);

    pressEscape();
    expect(chat.stop).toHaveBeenCalledOnce();

    const composer = document.querySelector("textarea");
    composer?.focus();
    expect(document.activeElement).toBe(composer);
    pressEscape();
    expect(chat.stop).toHaveBeenCalledTimes(2);
  });

  it("does nothing while no answer streams", () => {
    chat.streaming = false;
    render(<ChatThread variant="page" />);

    pressEscape();

    expect(chat.stop).not.toHaveBeenCalled();
  });

  it("leaves Escape to a dialog that holds focus", () => {
    render(<ChatThread variant="page" />);
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    const button = document.createElement("button");
    dialog.appendChild(button);
    document.body.appendChild(dialog);
    button.focus();

    pressEscape();

    expect(chat.stop).not.toHaveBeenCalled();
  });

  it("skips a press an overlay already handled", () => {
    render(<ChatThread variant="page" />);
    const overlay = document.createElement("div");
    overlay.tabIndex = 0;
    overlay.addEventListener("keydown", (event) => event.preventDefault());
    document.body.appendChild(overlay);
    overlay.focus();

    pressEscape();

    expect(chat.stop).not.toHaveBeenCalled();
  });
});
