import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { Select } from "@/components/ui/Select";
import { expectNoA11yViolations } from "@/test/a11y";

const METRICS = [
  { value: "t1", label: "T1" },
  { value: "t2", label: "T2 echo" },
];

afterEach(cleanup);

function ControlledSelect() {
  const [value, setValue] = useState<string | null>(null);
  return (
    <>
      <Select
        aria-label="Metric"
        options={METRICS}
        value={value}
        onValueChange={setValue}
        placeholder="Select metric"
      />
      <output data-testid="value">{value ?? "none"}</output>
    </>
  );
}

// Base UI commits a mouse click on an item only after a pointerdown on that item.
function pickOption(name: string) {
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  fireEvent.click(option);
}

function openSelect() {
  fireEvent.click(screen.getByRole("combobox", { name: "Metric" }));
}

describe("Select", () => {
  it("shows the placeholder until an option is picked", () => {
    render(<ControlledSelect />);

    expect(screen.getByRole("combobox", { name: "Metric" }).textContent).toContain("Select metric");
  });

  it("sizes the trigger as a DaisyUI field so it lines up with inputs and buttons", () => {
    render(<ControlledSelect />);

    expect(screen.getByRole("combobox", { name: "Metric" }).classList).toContain("input");
  });

  it("selects an option and shows its label", () => {
    render(<ControlledSelect />);
    openSelect();
    pickOption("T2 echo");

    expect(screen.getByTestId("value").textContent).toBe("t2");
    expect(screen.getByRole("combobox", { name: "Metric" }).textContent).toContain("T2 echo");
  });

  it("renders grouped options under their headings", () => {
    render(
      <Select
        aria-label="Metric"
        options={[
          { label: "1Q", options: [METRICS[0]] },
          { label: "2Q", options: [{ value: "zx90", label: "ZX90" }] },
        ]}
        value="zx90"
        onValueChange={vi.fn()}
      />,
    );
    openSelect();

    const group = screen.getByRole("group", { name: "2Q" });
    expect(within(group).getByRole("option", { name: "ZX90" })).toBeTruthy();
  });

  it("does not open when disabled", () => {
    render(
      <Select
        aria-label="Metric"
        options={METRICS}
        value={null}
        onValueChange={vi.fn()}
        disabled
      />,
    );
    openSelect();

    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("describes the trigger with the element its aria-describedby names", () => {
    render(
      <>
        <Select
          aria-label="Metric"
          aria-describedby="metric-help"
          options={METRICS}
          value={null}
          onValueChange={vi.fn()}
        />
        <p id="metric-help">The metric the chart plots.</p>
      </>,
    );

    expect(screen.getByRole("combobox", { name: "Metric" })).toHaveAccessibleDescription(
      "The metric the chart plots.",
    );
  });

  it("marks the trigger while open so the chevron turns with it", () => {
    render(<ControlledSelect />);
    const trigger = screen.getByRole("combobox", { name: "Metric" });
    expect(trigger).toHaveClass("group/select-trigger");
    expect(trigger.querySelector("svg")).toHaveClass(
      "group-data-[popup-open]/select-trigger:rotate-180",
      "motion-reduce:transition-none",
    );
    expect(trigger).not.toHaveAttribute("data-popup-open");

    openSelect();
    expect(trigger).toHaveAttribute("data-popup-open");
    pickOption("T1");
    expect(trigger).not.toHaveAttribute("data-popup-open");
  });

  it("renders its options inside an enclosing dialog, where they stay usable", () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>Settings</DialogTitle>
          <DialogDescription>Pick a metric</DialogDescription>
          <ControlledSelect />
        </DialogContent>
      </Dialog>,
    );
    openSelect();

    // A modal dialog makes everything outside it inert; happy-dom does not enforce that, so
    // containment stands in for a real click.
    expect(screen.getByRole("dialog").contains(screen.getByRole("listbox"))).toBe(true);
    pickOption("T2 echo");
    expect(screen.getByTestId("value").textContent).toBe("t2");
  });

  it("portals its options to the body outside a dialog", () => {
    const { container } = render(<ControlledSelect />);
    openSelect();

    const listbox = screen.getByRole("listbox");
    expect(container.contains(listbox)).toBe(false);
    expect(document.body.contains(listbox)).toBe(true);
  });

  it("has no blocking accessibility violations while open", async () => {
    render(<ControlledSelect />);
    openSelect();

    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});
