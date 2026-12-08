import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeleteFlowDialog } from "@/components/features/workflow/editor/WorkflowEditorDialogs";
import { expectNoA11yViolations } from "@/test/a11y";

function renderDialog(isPending = false) {
  const onCancel = vi.fn();
  const onConfirm = vi.fn();
  render(
    <DeleteFlowDialog isPending={isPending} onCancel={onCancel} onConfirm={onConfirm}>
      Are you sure you want to delete <strong>my_flow</strong>?
    </DeleteFlowDialog>,
  );
  return { onCancel, onConfirm };
}

afterEach(() => cleanup());

describe("DeleteFlowDialog", () => {
  it("describes the flow and confirms or cancels", async () => {
    const { onCancel, onConfirm } = renderDialog();

    const dialog = screen.getByRole("dialog", { name: "Delete Flow" });
    expect(dialog).toHaveAccessibleDescription(/delete my_flow/);
    expect(dialog.contains(document.activeElement)).toBe(true);
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(onConfirm).toHaveBeenCalledOnce();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("cancels on Escape when idle", () => {
    const { onCancel } = renderDialog();

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("locks the dialog while the deletion is pending", () => {
    const { onCancel } = renderDialog(true);

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onCancel).not.toHaveBeenCalled();
  });
});
