import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { expectNoA11yViolations } from "@/test/a11y";

type Props = Partial<Parameters<typeof ConfirmDialog>[0]>;

function renderDialog(props: Props = {}) {
  const onConfirm = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <ConfirmDialog
      open
      title="Delete schedule?"
      description="This action cannot be undone."
      confirmLabel="Delete schedule"
      onConfirm={onConfirm}
      onOpenChange={onOpenChange}
      {...props}
    />,
  );
  return { onConfirm, onOpenChange };
}

// Radix attaches its outside-pointer listener on a zero-delay timer after the dialog mounts,
// and defers a primary-button press until the click that follows it.
async function pressOutside() {
  act(() => {
    vi.runOnlyPendingTimers();
  });
  fireEvent.pointerDown(document.body, { button: 0 });
  fireEvent.click(document.body, { button: 0 });
  await act(async () => {
    vi.runOnlyPendingTimers();
    await Promise.resolve();
  });
}

describe("ConfirmDialog", () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("confirms or cancels the requested action", () => {
    const { onConfirm, onOpenChange } = renderDialog({ destructive: true });

    fireEvent.click(screen.getByRole("button", { name: "Delete schedule" }));
    expect(onConfirm).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("names and describes the dialog and moves focus into it", async () => {
    renderDialog({ destructive: true });

    const dialog = screen.getByRole("dialog", { name: "Delete schedule?" });
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog).toHaveAccessibleDescription("This action cannot be undone.");
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(screen.getByRole("button", { name: "Delete schedule" })).toHaveClass("btn-error");
    await expectNoA11yViolations();
  });

  it("closes on Escape when idle", () => {
    const { onOpenChange } = renderDialog();

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("closes on an outside pointer press when idle", async () => {
    vi.useFakeTimers();
    const { onOpenChange } = renderDialog();

    await pressOutside();

    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("ignores an outside pointer press while pending", async () => {
    vi.useFakeTimers();
    const { onOpenChange } = renderDialog({ pending: true });

    await pressOutside();

    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("locks actions and dismissal while confirmation is pending", () => {
    const { onOpenChange } = renderDialog({ pending: true, pendingLabel: "Deleting..." });

    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    const confirm = screen.getByRole("button", { name: "Deleting..." });
    expect(confirm).toBeDisabled();
    expect(confirm.querySelector(".loading-spinner")).toHaveAttribute("data-icon", "inline-start");

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("renders custom labels, tone, icon, and body content", async () => {
    renderDialog({
      tone: "warning",
      destructive: true,
      cancelLabel: "Keep",
      confirmDisabled: true,
      confirmIcon: <svg data-testid="confirm-icon" aria-hidden="true" />,
      children: (
        <ul aria-label="Targets">
          <li>alpha</li>
        </ul>
      ),
    });

    const confirm = screen.getByRole("button", { name: "Delete schedule" });
    // An explicit tone wins over the destructive shorthand.
    expect(confirm).toHaveClass("btn-warning");
    expect(confirm).toBeDisabled();
    expect(screen.getByTestId("confirm-icon")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled();
    expect(screen.getByRole("list", { name: "Targets" })).toHaveTextContent("alpha");
    await expectNoA11yViolations();
  });
});
