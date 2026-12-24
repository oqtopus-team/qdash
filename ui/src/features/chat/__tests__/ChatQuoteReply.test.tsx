import { cleanup, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { expectNoA11yViolations } from "@/test/a11y";
import { AssistantMessage } from "../ChatMessages";

vi.mock("@/components/charts/ExpandablePlotlyChart", () => ({ ExpandablePlotlyChart: () => null }));

afterEach(() => {
  window.getSelection()?.removeAllRanges();
  cleanup();
});

const answer = (text: string, extra: Record<string, unknown> = {}) =>
  JSON.stringify({ blocks: [{ type: "text", content: text, chart: null }], ...extra });

function renderAnswer(content: string, quotable = true) {
  const onQuote = vi.fn();
  const view = render(
    <TooltipProvider>
      <AssistantMessage
        message={{ role: "assistant", content }}
        isLast
        canRetry={false}
        onRetry={vi.fn()}
        onAnswer={vi.fn()}
        onDecide={vi.fn()}
        onOther={vi.fn()}
        onRate={vi.fn()}
        onQuote={quotable ? onQuote : undefined}
      />
      <p>Outside the answer</p>
    </TooltipProvider>,
  );
  return { ...view, onQuote };
}

const select = (node: Node) => {
  const range = document.createRange();
  range.selectNodeContents(node);
  window.getSelection()!.removeAllRanges();
  window.getSelection()!.addRange(range);
};

describe("quote-reply from an answer", () => {
  it("quotes the whole answer when nothing in it is selected", async () => {
    const { container, onQuote } = renderAnswer(answer("T1 is 45 us.\n\nT2 is 30 us."));
    const button = screen.getByRole("button", { name: "Quote in reply" });
    expect(button).toHaveAccessibleDescription(/text you selected/);
    // Text selected outside the answer is not part of it.
    select(screen.getByText("Outside the answer"));
    fireEvent.click(button);
    expect(onQuote).toHaveBeenCalledWith("> T1 is 45 us.\n>\n> T2 is 30 us.");
    await expectNoA11yViolations(container);
  });

  it("quotes only the text selected inside the answer, and keeps the selection on press", () => {
    const { onQuote } = renderAnswer(answer("T1 is 45 us.\n\nT2 is 30 us."));
    select(screen.getByText("T2 is 30 us."));
    const button = screen.getByRole("button", { name: "Quote in reply" });
    const down = createEvent.mouseDown(button);
    fireEvent(button, down);
    expect(down.defaultPrevented).toBe(true);
    fireEvent.click(button);
    expect(onQuote).toHaveBeenCalledWith("> T2 is 30 us.");
  });

  it("quotes a plain-text answer", () => {
    const { onQuote } = renderAnswer("Plain answer");
    fireEvent.click(screen.getByRole("button", { name: "Quote in reply" }));
    expect(onQuote).toHaveBeenCalledWith("> Plain answer");
  });

  it("is offered only for a finished answer with text, where the surface can quote", () => {
    renderAnswer(answer("Still writing", { in_progress: true }));
    expect(screen.queryByRole("button", { name: "Quote in reply" })).toBeNull();
    cleanup();
    renderAnswer(answer("T1 is 45 us."), false);
    expect(screen.queryByRole("button", { name: "Quote in reply" })).toBeNull();
  });
});
