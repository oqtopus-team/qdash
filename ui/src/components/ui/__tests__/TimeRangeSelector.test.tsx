import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { TimeRangeSelector } from "@/components/ui/TimeRangeSelector";
import { expectNoA11yViolations } from "@/test/a11y";

const props = {
  startDate: "2026-08-01T00:00",
  endDate: "2026-08-08T00:00",
  onStartDateChange: vi.fn(),
  onEndDateChange: vi.fn(),
  onQuickRange: vi.fn(),
};

afterEach(cleanup);

describe("TimeRangeSelector", () => {
  it("reveals custom dates on demand when collapsible", () => {
    render(<TimeRangeSelector {...props} collapsible />);

    expect(document.getElementById("custom-time-range")?.classList.contains("hidden")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Custom" }));

    expect(document.getElementById("custom-time-range")?.classList.contains("grid")).toBe(true);
    expect(screen.getByRole("button", { name: "Custom" }).getAttribute("aria-expanded")).toBe(
      "true",
    );
  });

  it("opens custom dates initially when collapsible and no quick range matches", () => {
    render(
      <TimeRangeSelector
        {...props}
        startDate="2026-08-01T09:00"
        endDate="2026-08-05T18:00"
        collapsible
      />,
    );

    expect(document.getElementById("custom-time-range")?.classList.contains("grid")).toBe(true);
    expect(screen.getByRole("button", { name: "Custom" }).getAttribute("aria-expanded")).toBe(
      "true",
    );
  });

  it("keeps custom dates visible by default for existing consumers", () => {
    render(<TimeRangeSelector {...props} />);

    expect(document.getElementById("custom-time-range")?.classList.contains("grid")).toBe(true);
  });

  it("highlights the quick range button matching the exact span", () => {
    render(
      <TimeRangeSelector {...props} startDate="2026-08-01T00:00" endDate="2026-08-08T00:00" />,
    );

    const sevenDayButton = screen.getByRole("button", { name: "7D" });
    expect(sevenDayButton.getAttribute("aria-pressed")).toBe("true");
    expect(sevenDayButton.className).toContain("btn-primary");

    const oneDayButton = screen.getByRole("button", { name: "1D" });
    expect(oneDayButton.getAttribute("aria-pressed")).toBe("false");
    expect(oneDayButton.className).not.toContain("btn-primary");

    const thirtyDayButton = screen.getByRole("button", { name: "30D" });
    expect(thirtyDayButton.getAttribute("aria-pressed")).toBe("false");
  });

  it("highlights no quick range button when the span matches none of them", () => {
    render(
      <TimeRangeSelector {...props} startDate="2026-08-01T00:00" endDate="2026-08-03T00:00" />,
    );

    ["1D", "7D", "30D"].forEach((label) => {
      expect(screen.getByRole("button", { name: label }).getAttribute("aria-pressed")).toBe(
        "false",
      );
    });
  });

  it("highlights no quick range button when the dates are invalid or empty", () => {
    render(<TimeRangeSelector {...props} startDate="" endDate="" />);

    ["1D", "7D", "30D"].forEach((label) => {
      expect(screen.getByRole("button", { name: label }).getAttribute("aria-pressed")).toBe(
        "false",
      );
    });
  });

  it("highlights no quick range button when the start date is a calendar overflow", () => {
    render(
      <TimeRangeSelector {...props} startDate="2026-02-30T00:00" endDate="2026-03-03T00:00" />,
    );

    ["1D", "7D", "30D"].forEach((label) => {
      expect(screen.getByRole("button", { name: label }).getAttribute("aria-pressed")).toBe(
        "false",
      );
    });
  });

  it("shows datetime-local values verbatim without shifting the time zone (issue #1107)", () => {
    render(
      <TimeRangeSelector {...props} startDate="2026-06-21T15:30" endDate="2026-06-22T08:00" />,
    );

    expect(
      screen.getByRole("button", { name: "Start date and time 2026-06-21 15:30" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "End date and time 2026-06-22 08:00" }),
    ).toBeInTheDocument();
  });

  it("emits datetime-local values verbatim from the From and To pickers (issue #1107)", () => {
    const onStartDateChange = vi.fn();
    const onEndDateChange = vi.fn();
    render(
      <TimeRangeSelector
        {...props}
        startDate="2026-08-01T15:30"
        endDate="2026-08-08T09:00"
        onStartDateChange={onStartDateChange}
        onEndDateChange={onEndDateChange}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Start date and time/ }));
    fireEvent.click(screen.getByRole("button", { name: /August 3rd, 2026/ }));
    expect(onStartDateChange).toHaveBeenLastCalledWith("2026-08-03T15:30");
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    fireEvent.click(screen.getByRole("button", { name: /^End date and time/ }));
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "21:15" } });
    expect(onEndDateChange).toHaveBeenLastCalledWith("2026-08-08T21:15");
  });

  it("limits the From picker to days up to the end and the To picker from the start", () => {
    render(<TimeRangeSelector {...props} />);

    fireEvent.click(screen.getByRole("button", { name: /^Start date and time/ }));
    expect(screen.getByRole("button", { name: /August 9th, 2026/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /August 8th, 2026/ })).toBeEnabled();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    fireEvent.click(screen.getByRole("button", { name: /^End date and time/ }));
    expect(screen.getByRole("button", { name: /July 31st, 2026/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /August 1st, 2026/ })).toBeEnabled();
  });

  it("has no accessibility violations", async () => {
    render(<TimeRangeSelector {...props} collapsible />);
    await expectNoA11yViolations();
  });
});
