import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { TaskResult } from "@/schemas";

import { renderWithRouter } from "@/test/router";

import { TaskHistoryViewer } from "@/features/qubit/TaskHistoryViewer";

const history = vi.hoisted(() => ({ data: {} as Record<string, TaskResult> }));

vi.mock("@/client/task-result/task-result", () => ({
  useGetQubitTaskHistory: () => ({
    data: { data: { name: "CheckResonatorSpectroscopy", data: history.data } },
    isLoading: false,
    error: null,
  }),
}));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/features/qubit/ReanalysisPanel", () => ({
  ReanalysisPanel: ({ sourceTaskId }: { sourceTaskId?: string }) => (
    <div data-testid="reanalysis-panel">{sourceTaskId}</div>
  ),
}));

afterEach(cleanup);

function result(startAt: string, reanalyzable: boolean): TaskResult {
  return {
    name: "CheckResonatorSpectroscopy",
    status: "completed",
    start_at: startAt,
    end_at: startAt,
    reanalyzable,
  };
}

describe("TaskHistoryViewer reanalysis", () => {
  it("offers reanalysis only for runs whose backend can re-analyze them", () => {
    history.data = {
      "qubex-01": result("2026-05-02T00:00:00Z", true),
      tergite1: result("2026-05-01T00:00:00Z", false),
    };

    renderWithRouter(
      <TaskHistoryViewer
        chipId="64Q"
        qubitId="1"
        taskName="CheckResonatorSpectroscopy"
        startAt="2026-04-30T00:00:00Z"
        endAt="2026-05-03T00:00:00Z"
      />,
      { url: "/qubit" },
    );

    expect(screen.getByTestId("reanalysis-panel").textContent).toBe("qubex-01");

    // Run rows show the last eight characters of the task ID, here the whole ID.
    fireEvent.click(screen.getByText("tergite1").closest("button") as HTMLButtonElement);

    expect(screen.queryByTestId("reanalysis-panel")).toBeNull();
  });
});
