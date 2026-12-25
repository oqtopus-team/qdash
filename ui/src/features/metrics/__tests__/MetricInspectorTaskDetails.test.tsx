import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { renderWithRouter } from "@/test/router";

import { CouplingMetricsInspector } from "../CouplingMetricsInspector";
import type { MetricValue } from "../QubitMetricsGrid";
import { QubitMetricsInspector } from "../QubitMetricsInspector";
import { fakeTaskResultQuery, taskResultFor } from "./taskResultQuery";

const taskQuery = vi.hoisted(() => ({ useGetTaskResult: vi.fn() }));

vi.mock("@/client/task/task", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task/task")>()),
  useGetTaskResult: taskQuery.useGetTaskResult,
}));

const RESERVED_TASK_ID = "task/1?a=b";

const inspectors = {
  qubit: (metric: MetricValue | null) =>
    renderWithRouter(
      <QubitMetricsInspector
        chipId="chip-1"
        qid="12"
        title="T1"
        metricKey="t1"
        unit="us"
        metric={metric}
        muxId={3}
        onOpenHistory={vi.fn()}
        onClose={vi.fn()}
      />,
    ),
  coupling: (metric: MetricValue | null) =>
    renderWithRouter(
      <CouplingMetricsInspector
        chipId="chip-1"
        couplingId="0-1"
        title="ZX90"
        metricKey="zx90_gate_fidelity"
        unit="%"
        metric={metric}
        onOpenHistory={vi.fn()}
        onClose={vi.fn()}
      />,
    ),
};

const panel = () => within(screen.getByRole("complementary", { name: /inspector/ }));

beforeEach(() => {
  taskQuery.useGetTaskResult.mockImplementation(
    fakeTaskResultQuery({ [RESERVED_TASK_ID]: taskResultFor(RESERVED_TASK_ID, "12") }),
  );
});

afterEach(() => {
  cleanup();
  taskQuery.useGetTaskResult.mockReset();
});

describe.each(Object.entries(inspectors))("%s metrics inspector", (_kind, renderInspector) => {
  it.each([
    ["undefined", { value: 21 }, "No figure for this result"],
    ["null", { value: 21, task_id: null }, "No figure for this result"],
    ["empty", { value: 21, task_id: "" }, "No figure for this result"],
    ["blank", { value: 21, task_id: "   " }, "No figure for this result"],
    ["undefined with a zero value", { value: 0 }, "No figure for this result"],
    ["null with no value", { value: null, task_id: null }, "No data for this metric"],
  ])("announces an empty state and fetches nothing for a %s task ID", (_case, metric, text) => {
    renderInspector(metric);

    expect(panel().getByRole("status")).toHaveTextContent(text);
    expect(taskQuery.useGetTaskResult).toHaveBeenCalledWith("", { query: { enabled: false } });
    expect(taskQuery.useGetTaskResult).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ query: { enabled: true } }),
    );
    expect(panel().queryByRole("link", { name: "Result" })).toBeNull();
  });

  it("encodes reserved characters of the task ID in the Result link", () => {
    renderInspector({ value: 21, task_id: RESERVED_TASK_ID });

    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith(RESERVED_TASK_ID, {
      query: { enabled: true },
    });
    expect(panel().getByText("CheckT1")).toBeInTheDocument();
    expect(panel().getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      `/task-results/${encodeURIComponent(RESERVED_TASK_ID)}`,
    );
  });

  it("shows the error notice when a successful response carries no result", () => {
    taskQuery.useGetTaskResult.mockReturnValue({
      data: { data: undefined },
      isLoading: false,
      isError: false,
      isSuccess: true,
    });
    renderInspector({ value: 21, task_id: "task-12" });

    expect(panel().getByRole("alert")).toHaveTextContent(
      "Task result details could not be loaded.",
    );
    expect(panel().queryByRole("status")).toBeNull();
  });
});
