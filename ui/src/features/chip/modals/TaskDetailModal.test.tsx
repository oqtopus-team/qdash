import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { Task, TaskResultResponse } from "@/schemas";

import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { TaskDetailModal } from "./TaskDetailModal";

const taskResultQuery = vi.hoisted(() => ({
  current: { data: undefined, isLoading: false, error: null } as {
    data: { data: Partial<TaskResultResponse> } | undefined;
    isLoading: boolean;
    error: Error | null;
  },
}));

vi.mock("@/client/task/task", () => ({
  useGetTaskResult: () => taskResultQuery.current,
}));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/components/charts/InteractiveFigureContent", () => ({
  InteractiveFigureContent: () => null,
}));
vi.mock("@/features/metrics/TaskResultMemo", () => ({ TaskResultMemo: () => null }));
vi.mock("@/features/qubit/ReanalysisPanel", () => ({
  ReanalysisPanel: ({ taskName, sourceTaskId }: { taskName: string; sourceTaskId?: string }) => (
    <div data-testid="reanalysis-panel">{`${taskName}/${sourceTaskId}`}</div>
  ),
}));

afterEach(() => {
  cleanup();
  taskResultQuery.current = { data: undefined, isLoading: false, error: null };
});

const RESONATOR = "CheckResonatorSpectroscopy";

function spectroscopyTask(reanalyzable: boolean): Task {
  return {
    task_id: "task-1",
    name: RESONATOR,
    status: "completed",
    figure_path: ["/fig.png"],
    json_figure_path: ["/fig.json"],
    reanalyzable,
  };
}

function renderModal(props: { task?: Task; taskId?: string }) {
  return renderWithRouter(
    <TaskDetailModal
      isOpen
      qid="1"
      chipId="64Q"
      variant="detailed"
      onClose={() => {}}
      {...props}
    />,
    { url: "/chip" },
  );
}

describe("TaskDetailModal reanalysis", () => {
  it("offers reanalysis when the result's backend can re-analyze it", async () => {
    renderModal({ task: spectroscopyTask(true) });

    expect(screen.getByTestId("reanalysis-panel").textContent).toBe(`${RESONATOR}/task-1`);
    await expectNoA11yViolations(document.body);
  });

  it("hides reanalysis for a spectroscopy result its backend cannot re-analyze", () => {
    renderModal({ task: spectroscopyTask(false) });

    expect(screen.queryByTestId("reanalysis-panel")).toBeNull();
  });

  it("reads reanalyzability from a fetched task result", () => {
    taskResultQuery.current = {
      data: {
        data: {
          task_id: "task-2",
          task_name: RESONATOR,
          qid: "1",
          status: "completed",
          figure_path: ["/fig.png"],
          json_figure_path: ["/fig.json"],
          raw_data_path: [],
          input_parameters: {},
          output_parameters: {},
          reanalyzable: true,
        },
      },
      isLoading: false,
      error: null,
    };

    renderModal({ taskId: "task-2" });

    expect(screen.getByTestId("reanalysis-panel").textContent).toBe(`${RESONATOR}/task-2`);
  });
});
