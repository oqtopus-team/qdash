import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { CalibrationRunOverview } from "@/features/calibration-session/CalibrationRunOverview";
import {
  failedBarrierOverviewFixture,
  twoCallOverviewFixture,
  workflowOverviewFixture,
} from "@/features/execution/__tests__/workflowOverviewFixture";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

afterEach(cleanup);

const renderOverview = (overview = workflowOverviewFixture()) =>
  renderWithRouter(
    <CalibrationRunOverview overview={overview} executionHref={(id) => `/execution/64Q/${id}`} />,
  );

describe("CalibrationRunOverview", () => {
  it("lists segments and barriers in order, apart from each other", async () => {
    const { container } = renderOverview();
    const items = [
      ...screen
        .getByRole("list", { name: "Workflow" })
        .querySelectorAll<HTMLElement>(":scope > li"),
    ];
    expect(items.map((item) => item.dataset.testid)).toEqual([
      "workflow-barrier",
      "workflow-segment",
      "workflow-barrier",
      "workflow-segment",
      "workflow-barrier",
    ]);
    expect(within(items[0]).getByText("Hardware mode barrier")).toBeTruthy();
    expect(within(items[2]).getByText("Target selection barrier")).toBeTruthy();
    expect(within(items[1]).queryByText(/barrier/)).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("shows what each segment did and which steps have not started", () => {
    renderOverview();
    const [configure, filter, schedule] = screen.getAllByTestId("workflow-barrier");
    const [, running] = screen.getAllByTestId("workflow-segment");
    expect(configure).toHaveTextContent("Backend: qubex · ge-ef-cr");
    expect(filter).toHaveTextContent("Candidates: 14 → 12 qubits");
    expect(screen.getByText("14 targets · 2 excluded")).toHaveAttribute(
      "title",
      "Planner: identity\nSelected: 0, 1 and 12 more\nExcluded 2: no resonator",
    );

    const steps = within(running).getByRole("list", { name: "Steps of Segment 2" });
    const [coherence, rb] = within(steps).getAllByRole("listitem");
    expect(coherence).toHaveTextContent("8/12 tasks completed · 1 failed · 3 runningrunning");
    expect(rb).toHaveTextContent("not started");
    expect(schedule).toHaveTextContent("not started");
  });

  it("shows a barrier's own outcome, not that of the execution that completed around it", () => {
    renderOverview(failedBarrierOverviewFixture());
    const [configure] = screen.getAllByTestId("workflow-barrier");
    expect(configure).toHaveTextContent("1/2 tasks completed · 1 failed");
    expect(within(configure).getByText("failed")).toBeTruthy();
    expect(within(configure).queryByText("completed")).toBeNull();
  });

  it("lists each call of a Python flow apart", async () => {
    const { container } = renderOverview(twoCallOverviewFixture());
    for (const call of ["call 1", "call 2"]) {
      const list = screen.getByRole("list", { name: `Workflow, ${call}` });
      expect(within(list).getByRole("list", { name: "Steps of Segment 1" })).toBeTruthy();
      expect(within(list).getByTestId("workflow-barrier")).toHaveTextContent("3. filter_by_t1");
    }
    expect(container.textContent).not.toContain("call-1:");
    await expectNoA11yViolations(container);
  });

  it("links each started segment to its execution, and none that has not started", () => {
    renderOverview();
    expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      "/execution/64Q/exec-0",
      "/execution/64Q/exec-1",
      "/execution/64Q/exec-2",
      "/execution/64Q/exec-3",
    ]);
  });
});
