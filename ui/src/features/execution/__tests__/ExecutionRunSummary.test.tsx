import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionRunSummary } from "@/features/execution/ExecutionRunSummary";
import { graphRunActivity } from "@/features/execution/executionRunActivity";
import { expectNoA11yViolations } from "@/test/a11y";

import { graphNode } from "./executionGraphFixture";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

/** The activity of a run whose every task is a call of its own. */
const activityOf = (tasks: readonly { name: string; qid: string; status: string }[]) =>
  graphRunActivity(
    tasks.map(({ name, qid, status }) =>
      graphNode({ task_name: name, status, total: 1, [status]: 1, sample_qids: [qid] }),
    ),
  );

const tasks = [
  { name: "CheckRabi", qid: "0", status: "completed" },
  { name: "CheckRabi", qid: "1", status: "failed" },
  { name: "CreateHPIPulse", qid: "0", status: "running" },
  { name: "CreateHPIPulse", qid: "1", status: "scheduled" },
];

describe("ExecutionRunSummary", () => {
  it("counts finished tasks and names the one being measured, without a total", () => {
    render(<ExecutionRunSummary status="running" activity={activityOf(tasks)} />);

    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("Running");
    expect(summary).toHaveTextContent("2 tasks done");
    expect(summary).not.toHaveTextContent("of 4");
    expect(summary).toHaveTextContent("now CreateHPIPulse");
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("says nothing of parallel work while one task runs", () => {
    render(<ExecutionRunSummary status="running" activity={activityOf(tasks)} />);

    expect(screen.getByRole("status")).not.toHaveTextContent("active");
    expect(screen.getByText("0", { selector: "span.font-mono" })).toBeInTheDocument();
  });

  it("counts the tasks running in parallel and names the first one with its targets", async () => {
    const parallel = [
      { name: "CheckRabi", qid: "4", status: "completed" },
      ...["0", "4", "8", "12", "16"].map((qid) => ({ name: "CheckT1", qid, status: "running" })),
      { name: "CheckRamsey", qid: "1", status: "running" },
      { name: "CheckRamsey", qid: "5", status: "running" },
      { name: "CheckEcho", qid: "2", status: "running" },
    ];
    const { container } = render(
      <ExecutionRunSummary status="running" activity={activityOf(parallel)} />,
    );

    const summary = screen.getByRole("status");
    expect(screen.getByText("· 8 active tasks", { selector: ".sr-only" })).toBeInTheDocument();
    expect(summary).toHaveTextContent("1 task done");
    expect(summary).toHaveTextContent("now CheckT1");
    expect(summary).toHaveTextContent("+2");
    expect(summary).toHaveTextContent("and 2 other tasks");
    const tiles = [...summary.querySelectorAll("span.font-mono")].map((tile) => tile.textContent);
    expect(tiles).toEqual(["0", "4", "8"]);
    await expectNoA11yViolations(container);
  });

  it("drops the parallel count once the run is being cancelled", () => {
    const parallel = ["0", "1"].map((qid) => ({ name: "CheckT1", qid, status: "running" }));
    render(<ExecutionRunSummary status="cancelling" activity={activityOf(parallel)} />);

    expect(screen.getByRole("status")).not.toHaveTextContent("active");
  });

  it("announces the updated finished-task count as one phrase", () => {
    const { rerender } = render(
      <ExecutionRunSummary status="running" activity={activityOf(tasks)} />,
    );
    expect(screen.getByText("· 2 tasks done", { selector: ".sr-only" })).toBeInTheDocument();

    rerender(
      <ExecutionRunSummary
        status="running"
        activity={activityOf([
          ...tasks.slice(0, 2),
          { ...tasks[2], status: "completed" },
          tasks[3],
        ])}
      />,
    );
    expect(screen.getByText("· 3 tasks done", { selector: ".sr-only" })).toBeInTheDocument();
    expect(screen.queryByText("· 2 tasks done")).toBeNull();
  });

  it("says when the run is waiting or being cancelled", () => {
    render(<ExecutionRunSummary status="scheduled" activity={activityOf(tasks.slice(3))} />);
    expect(screen.getByRole("status")).toHaveTextContent("Waiting to start");
    expect(screen.getByRole("status")).not.toHaveTextContent("done");
    cleanup();

    render(<ExecutionRunSummary status="cancelling" activity={activityOf(tasks)} />);
    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("Cancelling");
    expect(summary).toHaveTextContent("2 tasks done");
    expect(summary).not.toHaveTextContent("now");
  });

  it("renders nothing once the execution has finished", () => {
    const { container } = render(
      <ExecutionRunSummary status="completed" activity={activityOf(tasks)} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it.each(["running", "cancelling"])(
    "counts up the elapsed time while %s, outside the status region",
    async (status) => {
      vi.useFakeTimers();
      vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
      const { container } = render(
        <ExecutionRunSummary
          status={status}
          activity={activityOf(tasks)}
          startAt="2026-12-06T00:00:00Z"
        />,
      );

      const elapsed = screen.getByText("0:02:15", { exact: false });
      expect(screen.getByRole("status")).not.toContainElement(elapsed);
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(screen.getByText("0:02:16", { exact: false })).toBeInTheDocument();

      vi.useRealTimers();
      await expectNoA11yViolations(container);
    },
  );

  it.each(["scheduled", "pending"])("shows no elapsed time while %s", (status) => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
    render(
      <ExecutionRunSummary
        status={status}
        activity={activityOf(tasks)}
        startAt="2026-12-06T00:00:00Z"
      />,
    );

    expect(screen.queryByText(/\d:\d{2}:\d{2}/)).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("starts no live timer once the running execution has a recorded duration", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
    render(
      <ExecutionRunSummary
        status="running"
        activity={activityOf(tasks)}
        startAt="2026-12-06T00:00:00Z"
        elapsedTime="0:01:00"
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("Running");
    expect(screen.queryByText("0:02:15", { exact: false })).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("ExecutionRunSummary outcome counts", () => {
  it("breaks the tasks done down once some did not complete, and counts skipped ones apart", () => {
    const nodes = [
      graphNode({ task_name: "CheckRabi", total: 9, completed: 5, failed: 2, cancelled: 1 }),
      graphNode({ task_name: "CheckT1", total: 20, running: 16, skipped: 4 }),
    ];
    render(<ExecutionRunSummary status="running" activity={graphRunActivity(nodes)} />);

    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("8 tasks done");
    expect(summary).toHaveTextContent("(5 completed, 2 failed, 1 cancelled)");
    expect(summary).toHaveTextContent("· 4 skipped");
    expect(summary).toHaveTextContent("16 active tasks");
    expect(summary).not.toHaveTextContent(/worker|batch|%/);
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("gives the total alone while every task done completed", () => {
    const nodes = [graphNode({ task_name: "CheckRabi", total: 3, completed: 2, running: 1 })];
    render(<ExecutionRunSummary status="running" activity={graphRunActivity(nodes)} />);
    expect(screen.getByRole("status")).not.toHaveTextContent("completed");
  });
});

describe("ExecutionRunSummary from the execution graph", () => {
  const rabi = graphNode({
    task_name: "CheckRabi",
    total: 4,
    completed: 2,
    failed: 1,
    cancelled: 1,
  });

  it("counts finished tasks and names a task whose targets all run now", () => {
    const nodes = [
      rabi,
      graphNode({
        task_name: "CheckT1",
        total: 1024,
        running: 1024,
        qid_count: 1024,
        sample_qids: ["0", "1", "10", "100"],
      }),
      graphNode({ task_name: "CheckRamsey", total: 2, running: 1, scheduled: 1 }),
    ];
    render(<ExecutionRunSummary status="running" activity={graphRunActivity(nodes)} />);

    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("4 tasks done");
    expect(screen.getByText("· 1025 active tasks", { selector: ".sr-only" })).toBeInTheDocument();
    expect(summary).toHaveTextContent("now CheckT1");
    const tiles = [...summary.querySelectorAll("span.font-mono")].map((tile) => tile.textContent);
    expect(tiles).toEqual(["0", "1", "10"]);
    expect(summary).toHaveTextContent("+1021");
    expect(summary).toHaveTextContent("and 1 other task");
  });

  it("names no targets when only some of a node's tasks run", () => {
    const partial = graphNode({
      task_name: "CheckT1",
      total: 3,
      completed: 1,
      running: 2,
      sample_qids: ["0", "1", "2"],
    });
    render(<ExecutionRunSummary status="running" activity={graphRunActivity([partial])} />);

    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("now CheckT1");
    expect(summary.querySelector("span.font-mono")).toBeNull();
    expect(summary).not.toHaveTextContent("+");
  });

  it("shows only the headline before the graph has loaded", () => {
    render(<ExecutionRunSummary status="running" activity={graphRunActivity([])} />);

    expect(screen.getByRole("status").textContent).toBe("Running");
  });
});
