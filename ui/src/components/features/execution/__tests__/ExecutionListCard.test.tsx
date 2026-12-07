import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionResponseSummary } from "@/schemas";

import { ExecutionListCard } from "../ExecutionListCard";

vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}));

const START = "2026-12-06T00:00:00Z";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function buildExecution(overrides: Partial<ExecutionResponseSummary>): ExecutionResponseSummary {
  return {
    name: "Daily run",
    execution_id: "exec-1",
    status: "running",
    start_at: START,
    tags: [],
    note: {},
    ...overrides,
  };
}

function card(execution: ExecutionResponseSummary) {
  return (
    <ExecutionListCard
      execution={execution}
      isSelected={false}
      isPanelOpen={false}
      onOpen={vi.fn()}
      registerCard={vi.fn()}
    />
  );
}

function renderCard(overrides: Partial<ExecutionResponseSummary>) {
  return render(card(buildExecution(overrides)));
}

describe("ExecutionListCard duration", () => {
  it.each(["running", "cancelling"])("counts up every second while %s", (status) => {
    renderCard({ status });
    expect(screen.getByText("Duration: 0:02:15")).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText("Duration: 0:02:16")).toBeInTheDocument();
  });

  it("reads a start time without a zone as UTC", () => {
    renderCard({ start_at: "2026-12-06T00:00:00" });
    expect(screen.getByText("Duration: 0:02:15")).toBeInTheDocument();
  });

  it.each(["scheduled", "pending", "completed", "failed", "cancelled"])(
    "shows no ticking duration while %s",
    (status) => {
      renderCard({ status });
      expect(screen.queryByText(/Duration:/)).toBeNull();
      expect(vi.getTimerCount()).toBe(0);
    },
  );

  it("shows the recorded duration once the run has one", () => {
    renderCard({ status: "completed", elapsed_time: "0:05:00", end_at: "2026-12-06T00:05:00Z" });
    expect(screen.getByText("Duration: 0:05:00")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("Duration: 0:05:00")).toBeInTheDocument();
  });

  it("shows zero when the start is ahead of the browser clock", () => {
    renderCard({ start_at: "2026-12-06T00:02:20Z" });
    expect(screen.getByText("Duration: 0:00:00")).toBeInTheDocument();
  });

  it("counts from the current time as soon as a scheduled run starts", () => {
    const { rerender } = render(card(buildExecution({ status: "scheduled" })));
    expect(vi.getTimerCount()).toBe(0);

    // The card stays mounted while the clock moves on, then the run starts.
    vi.setSystemTime(new Date("2026-12-06T00:05:00Z"));
    rerender(card(buildExecution({ status: "running" })));
    act(() => {
      vi.advanceTimersByTime(0);
    });
    expect(screen.getByText("Duration: 0:05:00")).toBeInTheDocument();
  });

  it("clears its timers when the run finishes", () => {
    const { rerender } = render(card(buildExecution({ status: "running" })));
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    rerender(
      card(
        buildExecution({
          status: "completed",
          elapsed_time: "0:02:20",
          end_at: "2026-12-06T00:02:20Z",
        }),
      ),
    );
    expect(vi.getTimerCount()).toBe(0);
    expect(screen.getByText("Duration: 0:02:20")).toBeInTheDocument();
  });

  it("clears its timers on unmount", () => {
    const { unmount } = renderCard({ status: "running" });
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
