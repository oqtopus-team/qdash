import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ExecutionRunContext } from "@/features/execution/ExecutionRunContext";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { workflowOverviewFixture } from "./workflowOverviewFixture";

afterEach(cleanup);

const renderStrip = (executionId: string) =>
  renderWithRouter(
    <ExecutionRunContext
      overview={workflowOverviewFixture()}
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

  it("claims no position for an execution the workflow does not list", () => {
    renderStrip("exec-other");
    const strip = screen.getByRole("navigation", { name: "Workflow of this run" });
    expect(strip).not.toHaveTextContent("of 5");
    expect(within(strip).getAllByRole("link")).toHaveLength(4);
  });
});
