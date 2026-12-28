import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { expectNoA11yViolations } from "@/test/a11y";
import { AssistantMessage } from "../ChatMessages";

vi.mock("@/components/charts/ExpandablePlotlyChart", () => ({ ExpandablePlotlyChart: () => null }));

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), success: vi.fn(), error: vi.fn() }));
vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.success, error: mocks.error }),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

function renderError(content: string, isLast = true) {
  render(
    <TooltipProvider>
      <AssistantMessage
        message={{ role: "assistant", content }}
        isLast={isLast}
        canRetry
        onRetry={vi.fn()}
        onAnswer={vi.fn()}
        onDecide={vi.fn()}
        onOther={vi.fn()}
        onRate={vi.fn()}
      />
    </TooltipProvider>,
  );
}

describe("reporting a chat error", () => {
  it("drafts a reviewable report for a server fault and keeps the failure shown", () => {
    renderError("Error: HTTP 500: Traceback at http://10.0.0.5/v1 token=abc");
    // The failure stays visible as it was; nothing claims the turn ran.
    expect(screen.getByText(/HTTP 500: Traceback/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Report this error" }));
    const draft = screen.getByRole("textbox", { name: "Bug report draft" }) as HTMLTextAreaElement;
    expect(draft.readOnly).toBe(true);
    expect(draft.value).toContain("HTTP status: 500");
    expect(draft.value).not.toContain("10.0.0.5");
    expect(draft.value).not.toContain("token=abc");
    const link = screen.getByRole("link", { name: /Open the GitHub bug form/ });
    expect(link.getAttribute("href")).toBe(
      "https://github.com/oqtopus-team/qdash/issues/new?template=BUG_REPORT.yaml",
    );
    expect(screen.getByText(/QDash does not file issues/)).toBeInTheDocument();
  });

  it("confirms a copied draft on the button and reports a failed copy", async () => {
    renderError("Error: HTTP 500: boom");
    fireEvent.click(screen.getByRole("button", { name: "Report this error" }));
    const button = screen.getByRole("button", { name: "Copy draft" });

    mocks.copyText.mockRejectedValueOnce(new Error("denied"));
    fireEvent.click(button);
    await waitFor(() => expect(mocks.error).toHaveBeenCalledWith("Failed to copy to clipboard"));
    expect(button.querySelector('[data-state="copied"]')).toBeNull();

    mocks.copyText.mockResolvedValueOnce(undefined);
    fireEvent.click(button);
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("Report draft copied"));
    expect(button.querySelector('[data-state="copied"]')).not.toBeNull();
    await expectNoA11yViolations();
  });

  it("keeps the displayed draft identical to the copied one through the feedback", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    renderError("Error: HTTP 500: boom");
    fireEvent.click(screen.getByRole("button", { name: "Report this error" }));
    const textarea = screen.getByRole("textbox", { name: "Bug report draft" });
    const draft = (textarea as HTMLTextAreaElement).value;
    const button = screen.getByRole("button", { name: "Copy draft" });

    // Move the clock so a regenerated draft would carry another timestamp.
    vi.advanceTimersByTime(5000);
    await act(async () => {
      fireEvent.click(button);
    });
    expect(button.querySelector('[data-state="copied"]')).not.toBeNull();
    expect(mocks.copyText).toHaveBeenCalledWith(draft);
    expect(textarea).toHaveValue(draft);

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(button.querySelector('[data-state="idle"]')).not.toBeNull();
    expect(textarea).toHaveValue(draft);
  });

  it("offers no report for a refused or correctable request, or an older error", () => {
    renderError("Error: HTTP 422: policy.quality_gates: name each gate's task");
    expect(screen.queryByRole("button", { name: "Report this error" })).toBeNull();
    cleanup();
    renderError("Error: HTTP 500: boom", false);
    expect(screen.queryByRole("button", { name: "Report this error" })).toBeNull();
  });
});
