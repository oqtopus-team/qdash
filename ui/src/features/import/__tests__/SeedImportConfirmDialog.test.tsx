import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { SeedImportConfirmDialog } from "@/features/import/SeedImportConfirmDialog";
import type { ImportEntry } from "@/features/import/seedParameters";
import { expectNoA11yViolations } from "@/test/a11y";

const entries: ImportEntry[] = [
  {
    parameterName: "readout_frequency",
    qid: "0",
    value: 5.1,
    yamlValue: 5.1,
    currentValue: 5,
    currentUnit: "GHz",
    unit: "GHz",
    edited: false,
  },
  {
    parameterName: "readout_frequency",
    qid: "3",
    value: 10.5,
    yamlValue: 10.0005,
    currentValue: null,
    currentUnit: "",
    unit: "GHz",
    edited: true,
  },
];

function renderDialog(isPending = false) {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  render(
    <SeedImportConfirmDialog
      selectedChip="chip-1"
      entries={entries}
      isPending={isPending}
      onConfirm={onConfirm}
      onCancel={onCancel}
    />,
  );
  return { onConfirm, onCancel };
}

afterEach(() => cleanup());

describe("SeedImportConfirmDialog", () => {
  it("previews the values to apply and confirms the import", async () => {
    const { onConfirm } = renderDialog();

    const dialog = screen.getByRole("dialog", { name: "Review calibration updates" });
    expect(dialog).toHaveAccessibleDescription(
      "Apply 2 value(s) to chip-1. 1 existing value(s) will be overwritten.",
    );
    expect(dialog.contains(document.activeElement)).toBe(true);
    // Header row plus one row per entry.
    expect(within(dialog).getAllByRole("row")).toHaveLength(3);
    expect(within(dialog).getByText("Edited")).toBeInTheDocument();
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Apply 2 values" }));
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("cancels on Escape when idle", () => {
    const { onCancel } = renderDialog();

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("locks the dialog while the import is pending", () => {
    const { onCancel } = renderDialog(true);

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Importing..." })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onCancel).not.toHaveBeenCalled();
  });
});
