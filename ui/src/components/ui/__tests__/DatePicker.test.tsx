import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { DatePicker } from "@/components/ui/DatePicker";
import { dateToDateInput } from "@/lib/utils/datetime";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function trigger(name: RegExp | string = /^Start date/) {
  return screen.getByRole("combobox", { name });
}

function dayButton(label: RegExp) {
  return screen.getByRole("button", { name: label });
}

describe("DatePicker", () => {
  it("shows the day and emits a picked day, closing the calendar", () => {
    const onChange = vi.fn();
    render(<DatePicker label="Start date" value="2026-08-01" onChange={onChange} />);

    expect(trigger("Start date 2026-08-01")).toHaveTextContent("2026-08-01");
    fireEvent.click(trigger());
    expect(screen.getByRole("dialog")).toHaveAccessibleName("Choose Start date");

    fireEvent.click(dayButton(/August 5th, 2026/));

    expect(onChange).toHaveBeenCalledWith("2026-08-05");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("sets today's day in the display time zone", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-08-10T03:00:00Z"));
    const onChange = vi.fn();
    render(<DatePicker label="Start date" value="" onChange={onChange} />);

    fireEvent.click(trigger());
    fireEvent.click(screen.getByRole("button", { name: "Today" }));

    expect(onChange).toHaveBeenCalledWith(dateToDateInput(new Date()));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("clears the value only when clearable", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <DatePicker label="Start date" value="2026-08-01" onChange={onChange} />,
    );
    fireEvent.click(trigger());
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    rerender(<DatePicker label="Start date" value="2026-08-01" onChange={onChange} clearable />);
    fireEvent.click(trigger());
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onChange).toHaveBeenCalledWith("");

    rerender(<DatePicker label="Start date" value="" onChange={onChange} clearable />);
    expect(trigger("Start date Not set")).toBeInTheDocument();
    fireEvent.click(trigger());
    expect(screen.getByRole("button", { name: "Clear" })).toBeDisabled();
  });

  it("disables days and Today outside min and max", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-15T03:00:00Z"));
    render(
      <DatePicker
        label="Start date"
        value="2026-08-10"
        min="2026-08-05"
        max="2026-08-12"
        onChange={vi.fn()}
      />,
    );
    fireEvent.click(trigger());

    expect(dayButton(/August 4th, 2026/)).toBeDisabled();
    expect(dayButton(/August 5th, 2026/)).toBeEnabled();
    expect(dayButton(/August 12th, 2026/)).toBeEnabled();
    expect(dayButton(/August 13th, 2026/)).toBeDisabled();
    expect(screen.getByRole("button", { name: "Today" })).toBeDisabled();
  });

  it("opens with ArrowDown and returns focus to the trigger on Escape", () => {
    // Radix restores focus to the trigger in a deferred timer after the popover unmounts.
    vi.useFakeTimers();
    render(<DatePicker label="Start date" value="2026-08-01" onChange={vi.fn()} />);
    const field = trigger();
    field.focus();

    fireEvent.keyDown(field, { key: "ArrowDown" });
    const dialog = screen.getByRole("dialog");
    expect(field).toHaveAttribute("aria-expanded", "true");

    fireEvent.keyDown(dialog, { key: "Escape" });
    act(() => {
      vi.runOnlyPendingTimers();
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(field).toHaveAttribute("aria-expanded", "false");
    expect(field).toHaveFocus();
  });

  it("does not open when disabled", () => {
    render(<DatePicker label="Start date" value="" onChange={vi.fn()} disabled />);

    expect(trigger()).toBeDisabled();
    fireEvent.click(trigger());
    fireEvent.keyDown(trigger(), { key: "ArrowDown" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("takes its name from an external label and forwards validation state", () => {
    render(
      <>
        <label htmlFor="due">Due</label>
        <DatePicker
          id="due"
          value=""
          onChange={vi.fn()}
          size="xs"
          error
          ariaInvalid
          ariaRequired
          ariaDescribedBy="due-error"
        />
        <p id="due-error">Required</p>
      </>,
    );

    const field = screen.getByLabelText("Due");
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAttribute("aria-required", "true");
    expect(field).toHaveAccessibleDescription("Required");
    expect(field).toHaveClass("input-xs", "input-error");
  });

  it("has no accessibility violations open or closed", async () => {
    render(<DatePicker ariaLabel="Start date" value="2026-08-01" onChange={vi.fn()} clearable />);
    await expectNoA11yViolations();

    fireEvent.click(trigger());
    await expectNoA11yViolations();
  });
});
