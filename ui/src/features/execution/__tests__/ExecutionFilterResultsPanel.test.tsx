import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ExecutionFilterResultsPanel } from "@/features/execution/ExecutionFilterResultsPanel";
import { readFilterResults } from "@/features/execution/executionFilterResults";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

const note = {
  filter_results: {
    filter_by_metric: {
      condition: "metric",
      source_step: "coherence",
      source_call_id: "CheckT1",
      metric: "t1",
      threshold: 0,
      input_qids: ["0", "1", "10", "2", "3"],
      eligible_qids: ["10", "2"],
      excluded: [
        { target: "1", reason: "CheckT1 failed" },
        { target: "0", reason: "CheckT1 failed" },
      ],
      pending_qids: ["3"],
      counts: { input: 5, eligible: 2, excluded: 2, pending: 1 },
    },
    filter_by_status: {
      condition: "status",
      source_step: "rabi",
      input_qids: ["2"],
      eligible_qids: ["2"],
    },
  },
};

describe("ExecutionFilterResultsPanel", () => {
  it("shows what each filter decided, and whom it left out and why", async () => {
    const { container } = render(<ExecutionFilterResultsPanel results={readFilterResults(note)} />);
    const metric = screen.getByRole("heading", { name: "filter_by_metric" }).closest("li")!;
    // A threshold of zero is a value, not a missing one.
    expect(metric).toHaveTextContent("t1 ≥ 0, reads coherence.CheckT1");
    expect(metric).toHaveTextContent("2 of 5 qubits passed · 2 excluded · 1 undecided");
    expect(
      within(screen.getByRole("list", { name: "filter_by_metric passed qubits" }))
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["2", "10"]);
    fireEvent.click(within(metric).getByRole("button", { name: /CheckT1 failed/ }));
    expect(
      screen.getByRole("list", { name: "filter_by_metric targets excluded: CheckT1 failed" }),
    ).toHaveTextContent("01");

    const status = screen.getByRole("heading", { name: "filter_by_status" }).closest("li")!;
    expect(status).toHaveTextContent("succeeded, reads rabi");
    expect(status).toHaveTextContent("1 of 1 qubit passed");
    expect(status).not.toHaveTextContent("Excluded");
    await expectNoA11yViolations(container);
  });

  it.each([null, {}, { filter_results: [] }, { filter_results: { f: { input_qids: "0" } } }])(
    "renders nothing for a note without a readable result: %j",
    (unreadable) => {
      const { container } = render(
        <ExecutionFilterResultsPanel results={readFilterResults(unreadable)} />,
      );
      expect(container).toBeEmptyDOMElement();
    },
  );
});
