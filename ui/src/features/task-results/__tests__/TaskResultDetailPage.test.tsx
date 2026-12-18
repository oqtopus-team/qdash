import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { TaskResultResponse } from "@/schemas";

import { renderWithRouter } from "@/test/router";

import { TaskResultDetailPage } from "@/features/task-results/TaskResultDetailPage";

const taskResult = vi.hoisted(() => ({ current: undefined as TaskResultResponse | undefined }));

vi.mock("@/client/task/task", () => ({
  useGetTaskResult: () => ({ data: { data: taskResult.current }, isLoading: false }),
}));
vi.mock("@/hooks/useDefaultBackendTaskInfo", () => ({
  useDefaultBackendTaskInfo: () => ({ taskInfoData: undefined }),
}));
vi.mock("@/features/first-calibration/useRecordJourneyResultView", () => ({
  useRecordJourneyResultView: () => {},
}));
vi.mock("@/features/task-results/TaskResultHistoryNavigation", () => ({
  TaskResultHistoryNavigation: () => null,
}));
vi.mock("@/features/provenance/TaskLineageSection", () => ({ TaskLineageSection: () => null }));
vi.mock("@/components/charts/FigureStrip", () => ({ FigureStrip: () => null }));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/features/execution/ExecutionTaskProgress", () => ({
  ExecutionTaskProgress: () => null,
}));
vi.mock("@/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: () => null,
}));
vi.mock("@/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));
vi.mock("@/features/metrics/TaskResultMemo", () => ({ TaskResultMemo: () => null }));
vi.mock("@/features/metrics/ParametersTable", () => ({ ParametersTable: () => null }));
vi.mock("@/features/chat/InvestigateWithAiButton", () => ({
  InvestigateWithAiButton: () => null,
}));
vi.mock("@/features/task-results/SpectroscopyManualCorrection", () => ({
  SpectroscopyManualCorrection: ({ taskId }: { taskId: string }) => (
    <div data-testid="spectroscopy-correction">{taskId}</div>
  ),
}));

afterEach(() => {
  cleanup();
  taskResult.current = undefined;
});

function spectroscopyResult(reanalyzable: boolean): TaskResultResponse {
  return {
    task_id: "task-1",
    task_name: "CheckQubitSpectroscopy",
    qid: "1",
    chip_id: "64Q",
    status: "completed",
    execution_id: "exec-1",
    figure_path: [],
    json_figure_path: ["/fig.json"],
    raw_data_path: [],
    input_parameters: {},
    output_parameters: {},
    reanalyzable,
  };
}

describe("TaskResultDetailPage reanalysis", () => {
  it("offers the spectroscopy correction when the result's backend can re-analyze it", () => {
    taskResult.current = spectroscopyResult(true);

    renderWithRouter(<TaskResultDetailPage taskId="task-1" />, { url: "/task-results/task-1" });

    expect(screen.getByTestId("spectroscopy-correction").textContent).toBe("task-1");
  });

  it("hides the correction when the result's backend cannot re-analyze it", () => {
    taskResult.current = spectroscopyResult(false);

    renderWithRouter(<TaskResultDetailPage taskId="task-1" />, { url: "/task-results/task-1" });

    expect(screen.getByText("task-1")).not.toBeNull();
    expect(screen.queryByTestId("spectroscopy-correction")).toBeNull();
  });
});
