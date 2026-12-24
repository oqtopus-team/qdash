import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  copyText: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}));

vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.success, error: mocks.error }),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("CopyLinkButton", () => {
  it("copies the given link and confirms it", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    render(<CopyLinkButton url="https://qdash.example/chat/shared/x?project=p" />);
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await vi.waitFor(() => expect(mocks.success).toHaveBeenCalledWith("Link copied"));
    expect(mocks.copyText).toHaveBeenCalledWith("https://qdash.example/chat/shared/x?project=p");
  });

  it("copies the current page by default and reports a failure", async () => {
    mocks.copyText.mockRejectedValue(new Error("denied"));
    render(<CopyLinkButton />);
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await vi.waitFor(() => expect(mocks.error).toHaveBeenCalledWith("Failed to copy the link"));
    expect(mocks.copyText).toHaveBeenCalledWith(window.location.href);
  });

  it("is a named, non-submitting button with a decorative icon", async () => {
    render(<CopyLinkButton label="Copy run link" className="btn btn-ghost btn-sm shrink-0" />);
    const button = screen.getByRole("button", { name: "Copy run link" });
    expect(button).toHaveAttribute("type", "button");
    expect(button).toHaveClass("btn-ghost", "shrink-0");
    expect(button.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    await expectNoA11yViolations();
  });

  it("reserves the width of both texts so the swap does not shift the layout", () => {
    render(<CopyLinkButton label="Copy run link" />);
    const idle = screen.getByText("Copy run link");
    const copied = screen.getByText("Copied");
    expect(idle.parentElement).toBe(copied.parentElement);
    expect(idle.parentElement).toHaveClass("inline-grid");
    expect(idle).toHaveClass("[grid-area:1/1]");
    expect(copied).toHaveClass("[grid-area:1/1]", "invisible");
    expect(copied).toHaveAttribute("aria-hidden", "true");
  });

  it("does not copy while disabled", () => {
    render(<CopyLinkButton disabled />);
    const button = screen.getByRole("button", { name: "Copy link" });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mocks.copyText).not.toHaveBeenCalled();
  });

  it("confirms the copy in place and resets after two seconds", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    render(<CopyLinkButton />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    });
    const button = screen.getByRole("button", { name: "Copied" });
    // The toast is the only announcement; the inline text swaps without a live region.
    expect(button.querySelector("[aria-live]")).toBeNull();
    expect(screen.getByText("Copy link")).toHaveClass("invisible");
    expect(screen.getByText("Copy link")).toHaveAttribute("aria-hidden", "true");
    expect(button.querySelector('[data-state="copied"] svg')).toHaveClass("text-success");

    act(() => {
      vi.advanceTimersByTime(1999);
    });
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.getByRole("button", { name: "Copy link" })).toBeInTheDocument();
  });

  it("keeps the copied state accessible", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    render(<CopyLinkButton />);
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await screen.findByRole("button", { name: "Copied" });
    await expectNoA11yViolations();
  });

  it("does not show the confirmation when the copy fails", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockRejectedValue(new Error("denied"));
    render(<CopyLinkButton />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    });
    expect(mocks.error).toHaveBeenCalledWith("Failed to copy the link");
    expect(screen.getByRole("button", { name: "Copy link" })).toBeInTheDocument();
    expect(screen.getByText("Copied")).toHaveClass("invisible");
  });

  it("cancels the reset timer on unmount", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    const { unmount } = render(<CopyLinkButton />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    });

    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
