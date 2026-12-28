import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { getGetTaskResultQueryKey } from "@/client/task/task";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";
import type { TaskResultResponse } from "@/schemas";

import { SummaryInspectorDetails } from "../SummaryInspectorDetails";

const { customInstance } = vi.hoisted(() => ({ customInstance: vi.fn() }));

vi.mock("@/lib/api/custom-instance", () => ({ customInstance }));

const summary = (taskId: string, status: string): ChipTaskRow => ({
  task_id: taskId,
  status,
  figure_count: 0,
  end_at: status === "running" ? null : "2026-12-01T00:00:00Z",
});

function fullResult(taskId: string, status: string, message: string): TaskResultResponse {
  return {
    task_id: taskId,
    task_name: "CheckRabi",
    qid: "0",
    status,
    message,
    execution_id: "e1",
    figure_path: [],
    json_figure_path: [],
    raw_data_path: [],
    input_parameters: {},
    output_parameters: {},
  };
}

/** What the API answers now, by task ID. */
let results: Record<string, TaskResultResponse>;
let queryClient: QueryClient;

function inspector(row: ChipTaskRow) {
  return (
    <QueryClientProvider client={queryClient}>
      <SummaryInspectorDetails
        taskName="CheckRabi"
        summary={row}
        taskId={row.task_id ?? ""}
        figureId="0"
      />
    </QueryClientProvider>
  );
}

const requests = () => customInstance.mock.calls.map(([config]) => config.url);

beforeEach(() => {
  results = {
    a: fullResult("a", "running", "A is running"),
    b: fullResult("b", "completed", "B is done"),
  };
  customInstance.mockReset().mockImplementation(async ({ url }: { url: string }) => ({
    data: results[url.split("/")[2]],
  }));
  // As in the app: an answer is fresh for 15 s, so returning to it makes no request.
  queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000 } } });
});

afterEach(() => {
  cleanup();
  queryClient.clear();
});

describe("SummaryInspectorDetails", () => {
  it("loads a task again once it ended, without showing its running details", async () => {
    const { rerender } = render(inspector(summary("a", "running")));
    await screen.findByText("A is running");
    rerender(inspector(summary("b", "completed")));
    await screen.findByText("B is done");

    results.a = fullResult("a", "completed", "A is done");
    rerender(inspector(summary("a", "completed")));

    expect(screen.queryByText("A is running")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Loading parameters and artifacts");
    expect(await screen.findByText("A is done")).toBeInTheDocument();
    expect(requests()).toEqual(["/tasks/a/result", "/tasks/b/result", "/tasks/a/result"]);
  });

  it("reuses the details of a result that did not change", async () => {
    const { rerender } = render(inspector(summary("b", "completed")));
    await screen.findByText("B is done");
    rerender(inspector(summary("a", "running")));
    await screen.findByText("A is running");

    rerender(inspector(summary("b", "completed")));

    expect(screen.getByText("B is done")).toBeInTheDocument();
    expect(requests()).toEqual(["/tasks/b/result", "/tasks/a/result"]);
  });

  it("follows an invalidation of the task result", async () => {
    render(inspector(summary("b", "completed")));
    await screen.findByText("B is done");

    results.b = fullResult("b", "completed", "B was corrected");
    await queryClient.invalidateQueries({ queryKey: getGetTaskResultQueryKey("b") });

    expect(await screen.findByText("B was corrected")).toBeInTheDocument();
  });
});
