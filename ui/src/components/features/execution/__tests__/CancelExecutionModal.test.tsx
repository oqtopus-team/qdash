import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CancelExecutionModal } from "@/components/features/execution/CancelExecutionModal";
import { expectNoA11yViolations } from "@/test/a11y";

const confirmText = "Are you sure you want to cancel this execution? This action cannot be undone.";

afterEach(() => {
  cleanup();
});

describe("CancelExecutionModal", () => {
  it("renders nothing when closed", () => {
    const { container } = render(
      <CancelExecutionModal
        isOpen={false}
        isPending={false}
        onConfirm={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(container.firstChild).toBeNull();
    expect(screen.queryByText(confirmText)).toBeNull();
  });

  it("renders the confirmation content when open", async () => {
    render(<CancelExecutionModal isOpen isPending={false} onConfirm={vi.fn()} onClose={vi.fn()} />);

    expect(screen.getByRole("dialog").classList.contains("modal-box")).toBe(false);
    expect(screen.getByText(confirmText)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Cancel Execution" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Close" })).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("calls onConfirm when the confirm button is clicked", () => {
    const onConfirm = vi.fn();
    render(
      <CancelExecutionModal isOpen isPending={false} onConfirm={onConfirm} onClose={vi.fn()} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("calls onClose when the Close button is clicked", () => {
    const onClose = vi.fn();
    render(<CancelExecutionModal isOpen isPending={false} onConfirm={vi.fn()} onClose={onClose} />);

    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("calls onClose when Escape is pressed and not pending", () => {
    const onClose = vi.fn();
    render(<CancelExecutionModal isOpen isPending={false} onConfirm={vi.fn()} onClose={onClose} />);

    fireEvent.keyDown(document, { key: "Escape" });

    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("disables the actions and shows a spinner while pending", () => {
    const onConfirm = vi.fn();
    const onClose = vi.fn();
    const { baseElement } = render(
      <CancelExecutionModal isOpen isPending onConfirm={onConfirm} onClose={onClose} />,
    );

    // Both action buttons are disabled while a cancellation is in flight.
    for (const button of screen.getAllByRole("button")) {
      expect((button as HTMLButtonElement).disabled).toBe(true);
    }
    // The confirm label is replaced by a loading spinner.
    expect(baseElement.querySelector(".loading-spinner")).toBeTruthy();

    // Escape is ignored while pending.
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
  });
});
