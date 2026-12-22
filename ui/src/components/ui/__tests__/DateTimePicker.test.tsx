import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { DateTimePicker } from "@/components/ui/DateTimePicker";
import { dateTimeLocalToDate, toDateTimeLocal, toIsoSeconds } from "@/lib/utils/datetime";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function openPicker(name: RegExp) {
  fireEvent.click(screen.getByRole("button", { name }));
  return screen.getByRole("dialog");
}

function dayButton(label: RegExp) {
  return screen.getByRole("button", { name: label });
}

describe("DateTimePicker", () => {
  it("shows an ISO value in the display time zone and emits ISO with an offset", () => {
    const onChange = vi.fn();
    const value = "2026-08-01T03:00:00+00:00";
    const local = toDateTimeLocal(value);
    render(<DateTimePicker label="From" value={value} onChange={onChange} />);

    const trigger = screen.getByRole("button", { name: /^From / });
    expect(trigger).toHaveTextContent(local.replace("T", " "));

    openPicker(/^From /);
    fireEvent.click(dayButton(/August 5th, 2026/));

    expect(onChange).toHaveBeenCalledWith(toIsoSeconds(`2026-08-05T${local.slice(11)}`));
  });

  it("shows and emits datetime-local values verbatim in local mode (issue #1107)", () => {
    const onChange = vi.fn();
    render(
      <DateTimePicker
        label="From"
        ariaLabel="Start date and time"
        valueFormat="local"
        value="2026-08-01T09:30"
        onChange={onChange}
      />,
    );

    const trigger = screen.getByRole("button", { name: "Start date and time 2026-08-01 09:30" });
    expect(trigger).toHaveTextContent("2026-08-01 09:30");

    openPicker(/^Start date and time/);
    fireEvent.click(dayButton(/August 5th, 2026/));
    expect(onChange).toHaveBeenLastCalledWith("2026-08-05T09:30");

    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "18:45" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T18:45");
  });

  it("sets the time with quick buttons and keeps a partial time until it is complete", () => {
    const onChange = vi.fn();
    render(
      <DateTimePicker
        label="To"
        valueFormat="local"
        value="2026-08-01T09:30"
        onChange={onChange}
      />,
    );
    openPicker(/^To /);

    fireEvent.click(screen.getByRole("button", { name: "23:59" }));
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T23:59");
    fireEvent.click(screen.getByRole("button", { name: "00:00" }));
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T00:00");

    onChange.mockClear();
    const time = screen.getByLabelText("Time");
    fireEvent.change(time, { target: { value: "" } });
    expect(onChange).not.toHaveBeenCalled();
    expect(time).toHaveValue("");
  });

  it("disables days outside min and max", () => {
    render(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-10T00:00"
        min="2026-08-05T00:00"
        max="2026-08-12T00:00"
        onChange={vi.fn()}
      />,
    );
    openPicker(/^From /);

    expect(dayButton(/August 4th, 2026/)).toBeDisabled();
    expect(dayButton(/August 5th, 2026/)).toBeEnabled();
    expect(dayButton(/August 12th, 2026/)).toBeEnabled();
    expect(dayButton(/August 13th, 2026/)).toBeDisabled();
  });

  it("does not open when disabled and shows a placeholder for an empty value", () => {
    render(<DateTimePicker label="From" value="" onChange={vi.fn()} disabled />);

    const trigger = screen.getByRole("button", { name: "From Not set" });
    expect(trigger).toBeDisabled();
    fireEvent.click(trigger);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes with Done and has no accessibility violations open or closed", async () => {
    render(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-01T09:30"
        onChange={vi.fn()}
      />,
    );
    await expectNoA11yViolations();

    const dialog = openPicker(/^From /);
    expect(dialog).toHaveAccessibleName("Choose From");
    await expectNoA11yViolations();

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("clamps same-day time edits and day picks to the full min and max datetimes", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-01T10:00"
        min="2026-08-01T09:00"
        max="2026-08-01T17:00"
        onChange={onChange}
      />,
    );
    openPicker(/^From /);

    const time = screen.getByLabelText("Time");
    fireEvent.change(time, { target: { value: "08:00" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T09:00");
    fireEvent.change(time, { target: { value: "18:00" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T17:00");
    fireEvent.change(time, { target: { value: "12:30" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T12:30");

    rerender(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-03T08:00"
        min="2026-08-01T09:00"
        onChange={onChange}
      />,
    );
    fireEvent.click(dayButton(/August 1st, 2026/));
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T09:00");
  });

  it("disables quick-set buttons whose datetime falls outside min and max", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(dateTimeLocalToDate("2026-08-01T12:00")!);
    const onChange = vi.fn();
    const { rerender } = render(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-01T10:00"
        min="2026-08-01T09:00"
        max="2026-08-01T17:00"
        onChange={onChange}
      />,
    );
    openPicker(/^From /);

    expect(screen.getByRole("button", { name: "00:00" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "23:59" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Now" }));
    expect(onChange).toHaveBeenLastCalledWith("2026-08-01T12:00");

    rerender(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-01T10:00"
        max="2026-08-01T11:00"
        onChange={onChange}
      />,
    );
    expect(screen.getByRole("button", { name: "Now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "00:00" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "23:59" })).toBeDisabled();
  });

  it("drops a cleared time draft on Done and on quick-set so the committed time shows", () => {
    render(
      <DateTimePicker
        label="From"
        valueFormat="local"
        value="2026-08-01T09:30"
        onChange={vi.fn()}
      />,
    );
    openPicker(/^From /);
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "" } });
    expect(screen.getByLabelText("Time")).toHaveValue("");

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    openPicker(/^From /);
    expect(screen.getByLabelText("Time")).toHaveValue("09:30");

    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "00:00" }));
    expect(screen.getByLabelText("Time")).toHaveValue("09:30");
  });

  it("takes its name from an external label and forwards size and validation state", async () => {
    render(
      <>
        <label htmlFor="period-start">Start</label>
        <DateTimePicker
          id="period-start"
          valueFormat="local"
          value="2026-08-01T09:30"
          onChange={vi.fn()}
          size="sm"
          error
          ariaInvalid
          ariaDescribedBy="period-error"
        />
        <p id="period-error">Start must be before end</p>
      </>,
    );

    const field = screen.getByRole("button", { name: "Start" });
    expect(field).toHaveTextContent("2026-08-01 09:30");
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAccessibleDescription("Start must be before end");
    expect(field).toHaveClass("input-sm", "input-error");
    await expectNoA11yViolations();
  });
});
