import { cleanup, fireEvent, render, screen } from "@testing-library/react";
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

  it("does not copy while disabled", () => {
    render(<CopyLinkButton disabled />);
    const button = screen.getByRole("button", { name: "Copy link" });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mocks.copyText).not.toHaveBeenCalled();
  });
});
