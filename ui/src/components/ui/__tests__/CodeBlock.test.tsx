import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CodeBlock } from "@/components/ui/CodeBlock";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  copyText: vi.fn(),
  error: vi.fn(),
}));

vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: mocks.error }) }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("CodeBlock", () => {
  it("labels the block with its language, or with a title and the language", () => {
    const { rerender } = render(<CodeBlock language="python">{"x = 1"}</CodeBlock>);
    expect(screen.getByText("python")).toBeInTheDocument();

    rerender(
      <CodeBlock language="python" title="run.py">
        {"x = 1"}
      </CodeBlock>,
    );
    expect(screen.getByText("run.py")).toBeInTheDocument();
    expect(screen.getByText("· python")).toBeInTheDocument();
  });

  it("falls back to a generic label without a language", () => {
    render(<CodeBlock>{"plain"}</CodeBlock>);
    expect(screen.getByText("code")).toBeInTheDocument();
    expect(screen.getByText("plain")).toBeInTheDocument();
  });

  it("copies the source and resets the confirmation after two seconds", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    render(<CodeBlock language="yaml">{"shots: 1024"}</CodeBlock>);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
    });
    expect(mocks.copyText).toHaveBeenCalledWith("shots: 1024");
    expect(screen.getByRole("button", { name: "Code copied" })).toHaveTextContent("Copied");

    expect(screen.getByText("Copied")).toHaveAttribute("aria-live", "polite");
    expect(
      screen.getByRole("button", { name: "Code copied" }).querySelector('[data-state="copied"]'),
    ).not.toBeNull();

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByRole("button", { name: "Copy code" })).toBeInTheDocument();
  });

  it("cancels the reset timer on unmount", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    const { unmount } = render(<CodeBlock language="yaml">{"shots: 1024"}</CodeBlock>);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
    });

    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reports a failed copy", async () => {
    mocks.copyText.mockRejectedValue(new Error("denied"));
    render(<CodeBlock language="yaml">{"shots: 1024"}</CodeBlock>);

    fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
    await vi.waitFor(() => expect(mocks.error).toHaveBeenCalledWith("Failed to copy code"));
    expect(screen.getByRole("button", { name: "Copy code" })).toBeInTheDocument();
  });

  it("hides the writing caret from assistive technology", async () => {
    const { container } = render(
      <CodeBlock compact caret language="python">
        {"x ="}
      </CodeBlock>,
    );
    expect(container.querySelector('[aria-hidden="true"].animate-pulse')).not.toBeNull();
    await expectNoA11yViolations(container);
  });
});
