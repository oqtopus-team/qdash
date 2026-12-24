import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import type { AgentChatContextResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { ChatContextMeter } from "../ChatContextMeter";

const USAGE: AgentChatContextResponse = {
  estimated_tokens: 84_000,
  context_window: 200_000,
  utilization: 0.42,
  active_message_count: 12,
  compaction_count: 1,
  latest_compaction: { entry_id: "17", summary: "## Goal\n- Compare T1 on Q12" },
  model: { provider: "anthropic", name: "claude-test" },
};

function renderMeter(overrides: Partial<Parameters<typeof ChatContextMeter>[0]> = {}) {
  const props = {
    usage: USAGE,
    isStreaming: false,
    isCompacting: false,
    onCompact: vi.fn(),
    onHandoff: vi.fn(),
    ...overrides,
  };
  render(<ChatContextMeter {...props} />);
  return props;
}

afterEach(cleanup);

describe("ChatContextMeter", () => {
  it("shows the share of the window and colors it as the context fills", () => {
    renderMeter();
    const pill = screen.getByRole("button", { name: /Context: 42% used/ });
    expect(pill).toHaveTextContent("42%");
    expect(pill.className).not.toMatch(/text-(warning|error)/);
    cleanup();

    renderMeter({ usage: { ...USAGE, utilization: 0.8 } });
    expect(screen.getByRole("button", { name: /Context: 80% used/ }).className).toMatch(
      /text-warning/,
    );
    cleanup();

    renderMeter({ usage: { ...USAGE, utilization: 0.95 } });
    expect(screen.getByRole("button", { name: /Context: 95% used/ }).className).toMatch(
      /text-error/,
    );
    cleanup();

    renderMeter({ usage: { ...USAGE, context_window: null, utilization: null } });
    expect(screen.getByRole("button", { name: /Context: 84k tokens used/ })).toBeInTheDocument();
  });

  it("opens the details with the latest summary and both actions", async () => {
    const props = renderMeter();
    fireEvent.click(screen.getByRole("button", { name: /Context: 42% used/ }));

    expect(await screen.findByText("84k of 200k tokens · claude-test")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Context used" })).toHaveAttribute(
      "value",
      "42",
    );
    expect(screen.getByText("Messages in context").nextSibling).toHaveTextContent("12");
    expect(screen.getByText("Compactions").nextSibling).toHaveTextContent("1");
    fireEvent.click(screen.getByText("Latest summary"));
    expect(screen.getByText(/Compare T1 on Q12/)).toBeInTheDocument();
    await expectNoA11yViolations();

    fireEvent.click(screen.getByRole("button", { name: "Compact context" }));
    expect(props.onCompact).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByRole("button", { name: /Context: 42% used/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Handoff to new chat" }));
    expect(props.onHandoff).toHaveBeenCalledOnce();
  });

  it("does not compact while an answer streams or a compaction runs", async () => {
    renderMeter({ isStreaming: true });
    fireEvent.click(screen.getByRole("button", { name: /Context: 42% used/ }));
    expect(await screen.findByRole("button", { name: "Compact context" })).toBeDisabled();
    expect(screen.getByText("Compacting waits until the answer finishes.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Handoff to new chat" })).toBeEnabled();
    cleanup();

    renderMeter({ isCompacting: true });
    fireEvent.click(screen.getByRole("button", { name: /Context: 42% used/ }));
    expect(await screen.findByRole("button", { name: "Compacting…" })).toBeDisabled();
  });

  it("warns when the context is nearly full", async () => {
    renderMeter({ usage: { ...USAGE, utilization: 0.93, latest_compaction: null } });
    fireEvent.click(screen.getByRole("button", { name: /Context: 93% used/ }));
    expect(
      await screen.findByText("The context is nearly full. Compact it or continue in a new chat."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Latest summary")).not.toBeInTheDocument();
  });
});
