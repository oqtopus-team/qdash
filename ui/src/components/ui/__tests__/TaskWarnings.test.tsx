import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import type { TaskWarning } from "@/schemas";

import {
  TaskWarningsBadge,
  TaskWarningsPanel,
  taskWarningsLabel,
} from "@/components/ui/TaskWarnings";

const WARNINGS: TaskWarning[] = [
  { code: "low_quality_level", message: "Peak SNR is below the accepted level" },
  { code: "frequency_near_window_edge", message: "Fitted frequency sits at the scan edge" },
];

describe("TaskWarningsBadge", () => {
  afterEach(() => cleanup());

  it.each([undefined, null, []])("renders nothing for a clean task (%s)", (warnings) => {
    const { container } = render(<TaskWarningsBadge warnings={warnings} />);

    expect(container.innerHTML).toBe("");
  });

  it("shows the warning count with an accessible name", () => {
    render(<TaskWarningsBadge warnings={WARNINGS} />);

    const badge = screen.getByRole("img", { name: "2 quality warnings" });
    expect(badge.textContent).toBe("2");
    expect(badge.className).toContain("badge-warning");
  });

  it("names a single warning in the singular", () => {
    expect(taskWarningsLabel(1)).toBe("1 quality warning");
  });
});

describe("TaskWarningsPanel", () => {
  afterEach(() => cleanup());

  it.each([undefined, null, []])("renders nothing for a clean task (%s)", (warnings) => {
    const { container } = render(<TaskWarningsPanel warnings={warnings} />);

    expect(container.innerHTML).toBe("");
  });

  it("lists each warning's code and message", () => {
    render(<TaskWarningsPanel warnings={WARNINGS} />);

    const panel = screen.getByRole("region", { name: "Quality warnings" });
    const items = within(panel).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("low_quality_level")).not.toBeNull();
    expect(within(items[0]).getByText("Peak SNR is below the accepted level")).not.toBeNull();
    expect(within(items[1]).getByText("frequency_near_window_edge")).not.toBeNull();
  });
});
