import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { TooltipProvider } from "@/components/ui/Tooltip";
import { ExecutionSidebarTaskList } from "@/features/execution/ExecutionSidebarTaskList";
import { filterTaskResults } from "@/lib/demo/demoTaskResults";
import type { ListTaskResultsParams, TaskResultListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { type TaskFixture, graphNode, graphOf, nodeIdOf } from "./executionGraphFixture";

const mocks = vi.hoisted(() => ({
  tasks: [] as unknown[],
  listRequests: [] as unknown[],
  listOptions: [] as Record<string, unknown>[],
  listError: false,
  refetch: vi.fn(),
  resultRequests: [] as string[],
  result: null as Record<string, unknown> | null,
  resultError: false,
}));

vi.mock("@/hooks/useBrowseQueries", () => ({
  useBrowseTaskResultList: (params: ListTaskResultsParams, options: Record<string, unknown>) => {
    mocks.listRequests.push(params);
    mocks.listOptions.push(options);
    return {
      data: mocks.listError ? undefined : { data: answerList(params) },
      isError: mocks.listError,
      isLoading: false,
      isPlaceholderData: false,
      refetch: mocks.refetch,
    };
  },
  useBrowseTaskResult: (taskId: string) => {
    mocks.resultRequests.push(taskId);
    return {
      data: mocks.result ? { data: { task_id: taskId, ...mocks.result } } : undefined,
      isLoading: !mocks.result && !mocks.resultError,
      isError: mocks.resultError,
    };
  },
}));

vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path, qid }: { path: string; qid: string }) => <div>{`${qid}:${path}`}</div>,
}));

vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ success: vi.fn() }) }));

/** The list API's answer over `mocks.tasks`, filtered, counted and paged as the server does. */
function answerList(params: ListTaskResultsParams) {
  const items = (mocks.tasks as TaskFixture[]).map((task): TaskResultListItem => ({
    qid: "",
    status: "completed",
    chip_id: "1024Q",
    execution_id: "exec-1",
    ...task,
  }));
  const query = new URLSearchParams(
    Object.entries(params).flatMap(([name, value]) =>
      // The fixtures are listed oldest first already.
      value == null || name === "sort_order" ? [] : [[name, String(value)]],
    ),
  );
  return filterTaskResults(
    { items, total: items.length, skip: 0, limit: 0, status_counts: {} },
    query,
  );
}

const rabiCall = { step_id: "step-1", call_id: "CheckRabi" };
const rabiNodeId = nodeIdOf({ task_name: "CheckRabi", invocation: rabiCall });

/** CheckRabi on 120 qubits, the first three failed, then CheckT1 on one. */
const manyTasks: TaskFixture[] = [
  ...Array.from({ length: 120 }, (_, index) => ({
    task_id: `rabi-${index}`,
    task_name: "CheckRabi",
    qid: String(index),
    status: index < 3 ? "failed" : "completed",
    username: "alice",
    invocation: rabiCall,
    warnings: index === 3 ? [{ code: "low_r2", message: "Weak fit" }] : [],
  })),
  { task_id: "t1-0", task_name: "CheckT1", qid: "0", status: "completed" },
];

function renderList(tasks: TaskFixture[] = manyTasks, pollInterval: number | false = false) {
  mocks.tasks = tasks;
  return renderWithRouter(
    <TooltipProvider>
      <ExecutionSidebarTaskList graph={graphOf(tasks)} pollInterval={pollInterval} />
    </TooltipProvider>,
  );
}

const callButton = (name: RegExp) => screen.getByRole("button", { name });
const taskList = () => screen.getByRole("list", { name: "CheckRabi tasks" });
const lastRequest = () => mocks.listRequests[mocks.listRequests.length - 1];

beforeEach(() => {
  mocks.listRequests = [];
  mocks.listOptions = [];
  mocks.listError = false;
  mocks.refetch.mockClear();
  mocks.resultRequests = [];
  mocks.result = null;
  mocks.resultError = false;
});
afterEach(cleanup);

describe("ExecutionSidebarTaskList", () => {
  it("shows one row per call with its counts and asks for no task until one is opened", async () => {
    const { container } = renderList();

    const calls = within(screen.getByRole("list", { name: "Task calls" })).getAllByRole("listitem");
    expect(calls).toHaveLength(2);
    expect(calls[0]).toHaveTextContent("Step step-1");
    expect(calls[0]).toHaveTextContent("117/120 completed");
    expect(calls[0]).toHaveTextContent("3 failed");
    expect(calls[0]).toHaveTextContent("1 quality warning");
    expect(calls[1]).toHaveTextContent("1/1 completed");
    expect(calls[1]).not.toHaveTextContent("warning");
    expect(mocks.listRequests).toEqual([]);
    expect(mocks.resultRequests).toEqual([]);
    await expectNoA11yViolations(container);
  });

  it("opens one page of a call's tasks and steps through the pages", async () => {
    const { container } = renderList(manyTasks, 5000);
    fireEvent.click(callButton(/CheckRabi/));

    expect(callButton(/Step step-1/)).toHaveAttribute("aria-expanded", "true");
    expect(lastRequest()).toEqual({
      execution_id: "exec-1",
      graph_node_id: rabiNodeId,
      sort_order: "asc",
      status: undefined,
      skip: 0,
      limit: 50,
    });
    expect(mocks.listOptions[0].refetchInterval).toBe(5000);
    expect(within(taskList()).getAllByRole("listitem")).toHaveLength(50);
    expect(screen.getByText("1–50 of 120")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "0-CheckRabi" })).toHaveAttribute(
      "href",
      "/task-results/rabi-0",
    );
    expect(within(taskList()).getAllByText("@alice")).toHaveLength(50);
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(mocks.resultRequests).toEqual([]);
    await expectNoA11yViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(lastRequest()).toMatchObject({ skip: 100, limit: 50 });
    expect(within(taskList()).getAllByRole("listitem")).toHaveLength(20);
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  });

  it("filters by status from the first page and clears the filter", () => {
    renderList();
    fireEvent.click(callButton(/CheckRabi/));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));

    fireEvent.click(screen.getByRole("radio", { name: "failed (3)" }));
    expect(lastRequest()).toMatchObject({ status: "failed", skip: 0 });
    expect(within(taskList()).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "All statuses" }));
    expect(lastRequest()).toMatchObject({ status: undefined, skip: 0 });
  });

  it("offers no filter or pages for a call of one task", () => {
    renderList();
    fireEvent.click(callButton(/CheckT1/));
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
  });

  it("starts a call over when another one was open in between", () => {
    renderList();
    fireEvent.click(callButton(/CheckRabi/));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    fireEvent.click(callButton(/CheckT1 Completed/));
    expect(screen.queryByRole("list", { name: "CheckRabi tasks" })).toBeNull();

    fireEvent.click(callButton(/CheckRabi/));
    expect(screen.getByText("1–50 of 120")).toBeInTheDocument();
  });

  it("reads a task's full result once it is opened and shows its message and figures", async () => {
    const { container } = renderList();
    fireEvent.click(callButton(/CheckRabi/));
    const toggle = screen.getByRole("button", { name: "Details of 1-CheckRabi" });
    fireEvent.click(toggle);

    expect(new Set(mocks.resultRequests)).toEqual(new Set(["rabi-1"]));
    expect(screen.getByRole("status")).toHaveTextContent("Loading task result");

    mocks.result = {
      status: "failed",
      qid: "1",
      message: "Fit diverged",
      figure_path: ["a.png", "b.png"],
    };
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(screen.getByText("Fit diverged")).toBeInTheDocument();
    expect(screen.getByText("1:a.png")).toBeInTheDocument();
    expect(screen.getByText("Figure 2")).toBeInTheDocument();
    await expectNoA11yViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.queryByText("Fit diverged")).toBeNull();
  });

  it("shows the progress of an opened running task", () => {
    mocks.result = { status: "running", qid: "0", figure_path: [], note: {} };
    renderList([{ task_id: "t", task_name: "CheckT1", qid: "0", status: "running" }]);
    fireEvent.click(callButton(/CheckT1/));
    expect(screen.queryByLabelText("Task progress")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Details of 0-CheckT1" }));
    expect(screen.getByLabelText("Task progress")).toHaveTextContent("Preparing measurement");
    expect(screen.getByText("No figure available")).toBeInTheDocument();
  });

  it("names a skipped task skipped rather than failed", () => {
    renderList([{ task_id: "t", task_name: "CheckT1", qid: "0", status: "skipped" }]);
    fireEvent.click(callButton(/CheckT1/));
    expect(
      within(screen.getByRole("list", { name: "CheckT1 tasks" })).getByText("Skipped"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Failed")).toBeNull();
  });

  it("says when the tasks or a result cannot be read", () => {
    mocks.listError = true;
    const { unmount } = renderList();
    fireEvent.click(callButton(/CheckRabi/));
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the tasks.");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(mocks.refetch).toHaveBeenCalledTimes(1);
    unmount();

    mocks.listError = false;
    mocks.resultError = true;
    renderList();
    fireEvent.click(callButton(/CheckT1/));
    fireEvent.click(screen.getByRole("button", { name: "Details of 0-CheckT1" }));
    expect(screen.getByRole("alert")).toHaveTextContent("The task result could not be loaded");
  });

  it("explains an execution without tasks and shows a call's elapsed time", () => {
    const { unmount } = renderList([], 5000);
    expect(screen.getByText("Waiting for the first task")).toBeInTheDocument();
    unmount();
    const ended = renderList([]);
    expect(screen.getByText("No tasks were recorded")).toBeInTheDocument();
    ended.unmount();

    const node = graphNode({
      task_name: "CheckT1",
      total: 1,
      completed: 1,
      elapsed_time: "0:01:02",
    });
    renderWithRouter(
      <ExecutionSidebarTaskList graph={{ ...graphOf([]), nodes: [node] }} pollInterval={false} />,
    );
    expect(callButton(/CheckT1/)).toHaveTextContent("0:01:02");
  });
});
