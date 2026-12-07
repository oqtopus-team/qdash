import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ExecutionRunSummary } from "@/components/features/execution/ExecutionRunSummary";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const tasks = [
  { name: "CheckRabi", qid: "0", status: "completed" },
  { name: "CheckRabi", qid: "1", status: "failed" },
  { name: "CreateHPIPulse", qid: "0", status: "running" },
  { name: "CreateHPIPulse", qid: "1", status: "scheduled" },
];

describe("ExecutionRunSummary", () => {
  it("counts finished tasks and names the one being measured, without a total", () => {
    render(<ExecutionRunSummary status="running" tasks={tasks} />);

    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("Running");
    expect(summary).toHaveTextContent("2 tasks done");
    expect(summary).not.toHaveTextContent("of 4");
    expect(summary).toHaveTextContent("now CreateHPIPulse");
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("announces the updated finished-task count as one phrase", () => {
    const { rerender } = render(<ExecutionRunSummary status="running" tasks={tasks} />);
    expect(screen.getByText("· 2 tasks done", { selector: ".sr-only" })).toBeInTheDocument();

    rerender(
      <ExecutionRunSummary
        status="running"
        tasks={[...tasks.slice(0, 2), { ...tasks[2], status: "completed" }, tasks[3]]}
      />,
    );
    expect(screen.getByText("· 3 tasks done", { selector: ".sr-only" })).toBeInTheDocument();
    expect(screen.queryByText("· 2 tasks done")).toBeNull();
  });

  it("says when the run is waiting or being cancelled", () => {
    render(<ExecutionRunSummary status="scheduled" tasks={tasks.slice(3)} />);
    expect(screen.getByRole("status")).toHaveTextContent("Waiting to start");
    expect(screen.getByRole("status")).not.toHaveTextContent("done");
    cleanup();

    render(<ExecutionRunSummary status="cancelling" tasks={tasks} />);
    const summary = screen.getByRole("status");
    expect(summary).toHaveTextContent("Cancelling");
    expect(summary).toHaveTextContent("2 tasks done");
    expect(summary).not.toHaveTextContent("now");
  });

  it("renders nothing once the execution has finished", () => {
    const { container } = render(<ExecutionRunSummary status="completed" tasks={tasks} />);
    expect(container).toBeEmptyDOMElement();
  });

  it.each(["running", "cancelling"])(
    "counts up the elapsed time while %s, outside the status region",
    async (status) => {
      vi.useFakeTimers();
      vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
      const { container } = render(
        <ExecutionRunSummary status={status} tasks={tasks} startAt="2026-12-06T00:00:00Z" />,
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
    render(<ExecutionRunSummary status={status} tasks={tasks} startAt="2026-12-06T00:00:00Z" />);

    expect(screen.queryByText(/\d:\d{2}:\d{2}/)).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("starts no live timer once the running execution has a recorded duration", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
    render(
      <ExecutionRunSummary
        status="running"
        tasks={tasks}
        startAt="2026-12-06T00:00:00Z"
        elapsedTime="0:01:00"
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("Running");
    expect(screen.queryByText("0:02:15", { exact: false })).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });
});
