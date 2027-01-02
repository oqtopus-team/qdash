import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ExecutionRuntimeSummary } from "@/features/execution/ExecutionRuntimeSummary";
import { readExecutionRuntime } from "@/features/execution/executionRuntimeNote";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

const runtime = {
  batches_executed: 128,
  peak_concurrency: 6,
  peak_active: 4,
  sessions_recreated: 0,
  worker_pids: [11, 12, 13, 14],
  worker_ids: ["w-0", "w-1", "w-2"],
  task_runs: 127,
  status_counts: { succeeded: 500, failed: 12 },
  quarantined_resources: [],
};

const fact = (label: string) => screen.getByText(label).nextElementSibling?.textContent;

describe("ExecutionRuntimeSummary", () => {
  it.each(["running", "cancelling"])("claims no worker or batch count while %s", (status) => {
    render(<ExecutionRuntimeSummary status={status} note={{ segment: {} }} />);
    const notice = screen.getByRole("note");
    expect(notice).toHaveTextContent("Live batch and worker telemetry is unavailable");
    expect(notice.textContent).not.toMatch(/\d/);
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it("sums a finished segment up from what the engine recorded", async () => {
    const { container } = render(<ExecutionRuntimeSummary status="completed" note={{ runtime }} />);
    expect(screen.getByRole("region", { name: "Segment Summary (completed)" })).toBeTruthy();
    expect(fact("Batches executed")).toBe("128");
    expect(fact("Peak batches in flight")).toBe("6");
    expect(fact("Peak batches executing")).toBe("4");
    expect(fact("Distinct workers over time")).toBe("3");
    expect(fact("Prefect task runs")).toBe("127");
    // A measured zero is a value, not a missing one.
    expect(fact("Sessions recreated")).toBe("0");
    expect(fact("Planned calls")).toBe("500 succeeded · 12 failed");
    expect(screen.queryByRole("alert")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("tells calls a filter left out from those skipped after a failure", () => {
    const counts = { succeeded: 90, failed: 1, skipped: 9 };
    const note = { runtime: { ...runtime, status_counts: counts, excluded_ops: 6 } };
    render(<ExecutionRuntimeSummary status="completed" note={note} />);
    expect(fact("Planned calls")).toBe(
      "90 succeeded · 1 failed · 3 skipped · 6 left out by a filter",
    );
  });

  it("warns about quarantined resources", () => {
    const note = { runtime: { ...runtime, quarantined_resources: ["qubit:3", "mux:1"] } };
    render(<ExecutionRuntimeSummary status="failed" note={note} />);
    expect(screen.getByRole("heading")).toHaveTextContent("Segment Summary (failed)");
    expect(screen.getByRole("alert")).toHaveTextContent("2 quarantined resources: qubit:3, mux:1.");
  });

  it("says when no worker was recorded instead of counting none", () => {
    const note = { runtime: { ...runtime, worker_ids: [], worker_pids: [] } };
    render(<ExecutionRuntimeSummary status="completed" note={note} />);
    expect(fact("Distinct workers over time")).toBe("Not recorded");
  });

  it("counts no worker for a segment without a batch", () => {
    const note = {
      runtime: { ...runtime, batches_executed: 0, worker_ids: [], worker_pids: [] },
    };
    render(<ExecutionRuntimeSummary status="completed" note={note} />);
    expect(fact("Distinct workers over time")).toBe("0");
  });

  it("counts worker processes when no Dask worker was named", () => {
    render(
      <ExecutionRuntimeSummary
        status="completed"
        note={{ runtime: { ...runtime, worker_ids: [] } }}
      />,
    );
    expect(fact("Distinct processes over time")).toBe("4");
    expect(screen.queryByText("Distinct workers over time")).toBeNull();
  });

  it("renders nothing for an ended execution that recorded no runtime", () => {
    const { container } = render(<ExecutionRuntimeSummary status="completed" note={{}} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("readExecutionRuntime", () => {
  it.each([
    null,
    undefined,
    "runtime",
    { runtime: 3 },
    { runtime: [] },
    { runtime: { mode: "x" } },
  ])("reads nothing from %j", (note) => {
    expect(readExecutionRuntime(note)).toBeNull();
  });

  it("drops a value of the wrong type and keeps the rest", () => {
    const parsed = readExecutionRuntime({
      runtime: { ...runtime, peak_active: "4", status_counts: { succeeded: -1, failed: 2 } },
    });
    expect(parsed).toMatchObject({
      batchesExecuted: 128,
      peakActive: null,
      statusCounts: [["failed", 2]],
    });
  });
});
