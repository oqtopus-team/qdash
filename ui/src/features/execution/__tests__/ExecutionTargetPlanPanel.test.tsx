import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { ExecutionTargetPlanPanel } from "../ExecutionTargetPlanPanel";
import { readTargetPlans } from "../executionTargetPlan";

afterEach(cleanup);

const ids = (start: number, end: number) =>
  Array.from({ length: end - start }, (_, index) => String(start + index));

const plansOf = (target_plan: Record<string, unknown>) => readTargetPlans({ target_plan });

const largeStep = {
  selected_targets: ids(0, 1024),
  excluded: ids(1024, 1224).map((target) => ({ target, reason: "T1 below threshold" })),
  ordering_groups: [ids(0, 512), ids(512, 1024)],
  metadata: { planner_name: "mux_rounds", directionality: "forward" },
};

const tileCount = () => screen.queryAllByRole("listitem").length;
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const selectedTargets = () =>
  within(screen.getByRole("list", { name: "one selected targets" }))
    .getAllByRole("listitem")
    .map((item) => item.textContent);

describe("ExecutionTargetPlanPanel", () => {
  it("renders nothing without a plan", () => {
    const { container } = render(<ExecutionTargetPlanPanel plans={[]} />);

    expect(container).toBeEmptyDOMElement();
  });

  it("summarizes a large step without listing its targets", async () => {
    const { container } = render(<ExecutionTargetPlanPanel plans={plansOf({ one: largeStep })} />);

    expect(screen.getByText("1024 selected")).toBeInTheDocument();
    expect(screen.getByText("200 excluded")).toBeInTheDocument();
    expect(screen.getByText("mux_rounds")).toBeInTheDocument();
    expect(screen.getByText("forward")).toBeInTheDocument();
    expect(screen.getByText("2 groups in sequence")).toBeInTheDocument();
    // 12 selected targets and one exclusion reason.
    expect(tileCount()).toBe(13);
    await expectNoA11yViolations(container);
  });

  it("pages and filters the selected targets on demand", async () => {
    const { container } = render(<ExecutionTargetPlanPanel plans={plansOf({ one: largeStep })} />);
    fireEvent.click(button("Show all one selected targets"));

    expect(selectedTargets()).toEqual(ids(0, 50));
    expect(screen.getByText("1–50 of 1024")).toBeInTheDocument();
    fireEvent.click(button("Next page of one selected targets"));
    expect(selectedTargets()).toEqual(ids(50, 100));

    fireEvent.change(screen.getByRole("searchbox", { name: "Filter one selected targets" }), {
      target: { value: "Q102" },
    });
    expect(selectedTargets()).toEqual(["102", "1020", "1021", "1022", "1023"]);
    await expectNoA11yViolations(container);

    fireEvent.click(button("Show fewer one selected targets"));
    expect(selectedTargets()).toEqual(ids(0, 12));
  });

  it("lists the excluded targets of the reason that is opened", () => {
    render(<ExecutionTargetPlanPanel plans={plansOf({ one: largeStep })} />);
    const reason = button(/T1 below threshold/);
    expect(reason).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("1024", { exact: true })).toBeNull();

    fireEvent.click(reason);

    const list = screen.getByRole("list", { name: "one targets excluded: T1 below threshold" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(12);
    expect(within(list).getByText("1024")).toBeInTheDocument();
  });

  it("pages the reasons when each target has its own", async () => {
    const excluded = ids(0, 1024).map((target) => ({ target, reason: `qubit ${target} dropped` }));
    const { container } = render(
      <ExecutionTargetPlanPanel plans={plansOf({ one: { selected_targets: [], excluded } })} />,
    );
    const reasons = () =>
      within(screen.getByRole("list", { name: "one exclusion reasons" }))
        .getAllByRole("listitem")
        .map((item) => item.textContent);

    expect(screen.getByText("No target was left to run.")).toBeInTheDocument();
    expect(reasons()).toHaveLength(10);
    expect(reasons()[0]).toContain("qubit 0 dropped");
    expect(screen.getByText("Reasons 1–10 of 1024")).toBeInTheDocument();
    expect(button("Previous page of one exclusion reasons")).toBeDisabled();
    await expectNoA11yViolations(container);

    const next = button("Next page of one exclusion reasons");
    fireEvent.click(next);
    expect(reasons()).toHaveLength(10);
    expect(reasons()[0]).toContain("qubit 10 dropped");
    for (let page = 2; page < 103; page += 1) fireEvent.click(next);
    // Earlier pages are replaced, never added to.
    expect(reasons()).toHaveLength(4);
    expect(screen.getByText("Reasons 1021–1024 of 1024")).toBeInTheDocument();
    expect(next).toBeDisabled();

    fireEvent.click(button("Previous page of one exclusion reasons"));
    expect(reasons()[0]).toContain("qubit 1010 dropped");
  });

  it("shows ten reasons without page buttons", () => {
    const excluded = ids(0, 10).map((target) => ({ target, reason: `qubit ${target} dropped` }));
    render(
      <ExecutionTargetPlanPanel plans={plansOf({ one: { selected_targets: [], excluded } })} />,
    );
    expect(tileCount()).toBe(10);
    expect(screen.queryByRole("button", { name: /page of one exclusion/ })).toBeNull();
  });

  it("opens one step of several only when asked", () => {
    render(
      <ExecutionTargetPlanPanel
        plans={plansOf({ one: largeStep, two: { selected_targets: ["7"] } })}
      />,
    );

    expect(tileCount()).toBe(0);
    const details = screen.getByText("two").closest("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(screen.getByRole("list", { name: "two selected targets" })).toHaveTextContent("7");
  });
});
