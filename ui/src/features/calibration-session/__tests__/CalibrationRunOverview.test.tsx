import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { CalibrationRunOverview } from "@/features/calibration-session/CalibrationRunOverview";
import { workflowOverviewFixture } from "@/features/execution/__tests__/workflowOverviewFixture";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

afterEach(cleanup);

const renderOverview = () =>
  renderWithRouter(
    <CalibrationRunOverview
      overview={workflowOverviewFixture()}
      executionHref={(id) => `/execution/64Q/${id}`}
    />,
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
    expect(coherence).toHaveTextContent("running");
    expect(rb).toHaveTextContent("not started");
    expect(schedule).toHaveTextContent("not started");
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
