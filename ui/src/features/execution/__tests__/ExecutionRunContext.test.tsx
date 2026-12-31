import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ExecutionRunContext } from "@/features/execution/ExecutionRunContext";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import {
  failedBarrierOverviewFixture,
  twoCallOverviewFixture,
  workflowOverviewFixture,
} from "./workflowOverviewFixture";

afterEach(cleanup);

const renderStrip = (executionId: string, overview = workflowOverviewFixture()) =>
  renderWithRouter(
    <ExecutionRunContext
      overview={overview}
      runLabel="Run cpr-1"
      executionId={executionId}
      executionHref={(id) => `/execution/64Q/${id}`}
    />,
  );

describe("ExecutionRunContext", () => {
  it("marks the segment shown and links to the others that have started", async () => {
    const { container } = renderStrip("exec-3");
    const strip = screen.getByRole("navigation", { name: "Workflow of this run" });
    expect(strip).toHaveTextContent("Run cpr-1 · 4 of 5");
    const items = within(strip).getAllByRole("listitem");
    const current = items[3].querySelector("[aria-current=step]");
    expect(current).toHaveTextContent("Segment 2");
    expect(strip.querySelectorAll("[aria-current=step]")).toHaveLength(1);
    expect(
      within(strip)
        .getAllByRole("link")
        .map((link) => link.getAttribute("href")),
    ).toEqual(["/execution/64Q/exec-0", "/execution/64Q/exec-1", "/execution/64Q/exec-2"]);
    expect(items[4]).toHaveTextContent("Barrier: cr_schedule");
    expect(items[4]).toHaveTextContent("not started");
    await expectNoA11yViolations(container);
  });

  it("shows a barrier's own outcome, not that of the execution that completed around it", () => {
    renderStrip("exec-3", failedBarrierOverviewFixture());
    const [configure, segment] = screen.getAllByRole("listitem");
    expect(configure).toHaveTextContent("Barrier: configure_allfailed");
    expect(segment).toHaveTextContent("Segment 1completed");
  });

  it("names each call of a Python flow once, before its first segment", async () => {
    const { container } = renderStrip("exec-2", twoCallOverviewFixture());
    const items = screen.getAllByRole("listitem").map((item) => item.textContent);
    expect(items).toEqual([
      "Call 1Segment 1failed",
      "Barrier: filter_by_t1not reached",
      "Call 2Segment 1running",
      "Barrier: filter_by_t1not started",
    ]);
    await expectNoA11yViolations(container);
  });

  it("claims no position for an execution the workflow does not list", () => {
    renderStrip("exec-other");
    const strip = screen.getByRole("navigation", { name: "Workflow of this run" });
    expect(strip).not.toHaveTextContent("of 5");
    expect(within(strip).getAllByRole("link")).toHaveLength(4);
  });
});
