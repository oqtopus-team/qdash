import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { fakeTaskResultQuery, taskResultFor } from "@/features/metrics/__tests__/taskResultQuery";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";
import type { Task, TaskResultSummary } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { TaskInspectorPanel } from "../TaskInspectorPanel";

const { loadCellThumbnail, useGetTaskResult } = vi.hoisted(() => ({
  loadCellThumbnail: vi.fn(),
  useGetTaskResult: vi.fn(),
}));

vi.mock("@/client/task/task", () => ({
  getGetTaskResultQueryKey: (taskId: string) => [taskId],
  useGetTaskResult,
}));
vi.mock("@/components/canvas/cellThumbnail", () => ({ loadCellThumbnail }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path, jsonFigurePath }: { path: string; jsonFigurePath?: string | null }) => (
    <p data-testid="task-figure" data-json-figure={jsonFigurePath ?? ""}>
      {path}
    </p>
  ),
}));

const completedTask: Task = {
  task_id: "task-12",
  name: "CheckRabi",
  status: "completed",
  message: "Calibrated with a narrow sweep",
  elapsed_time: "0:01:05",
  end_at: "2026-12-01T00:00:00+00:00",
  figure_path: ["/figures/a.png", "/figures/b.png", "/figures/c.png"],
  json_figure_path: ["/figures/a.json", "/figures/b.json"],
  raw_data_path: ["/raw/12.nc"],
  warnings: [{ code: "low_contrast", message: "Rabi contrast below 0.3" }],
  output_parameters: {
    rabi_frequency: { value: 12.5, error: 0.25, unit: "MHz", database_updated: true },
    rabi_amplitude: { value: 0.0004, unit: "a.u." },
  },
  input_parameters: {
    qubit_frequency: { value: 7.12, unit: "GHz" },
  },
  run_parameters: {
    shots: { value: 1024 },
    time_range: { value: [0, 200, 4], value_type: "np.arange", unit: "ns" },
  },
};

function renderPanel(task: ChipTaskRow | null, figureId = "12") {
  const props = {
    label: `Qubit ${figureId} inspector`,
    badge: `Q${figureId}`,
    figureId,
    taskName: "CheckRabi",
    stepNoun: "qubits",
    onOpenHistory: vi.fn(),
    onClose: vi.fn(),
  };
  const view = renderWithRouter(<TaskInspectorPanel {...props} task={task} />);
  return {
    ...view,
    rerenderWith: (nextTask: ChipTaskRow | null, nextFigureId = figureId) =>
      view.rerender(
        <TaskInspectorPanel
          {...props}
          label={`Qubit ${nextFigureId} inspector`}
          figureId={nextFigureId}
          task={nextTask}
        />,
      ),
  };
}

const panel = () => screen.getByRole("complementary", { name: /inspector/ });
const figure = () => within(panel()).getByTestId("task-figure");

afterEach(cleanup);

describe("TaskInspectorPanel", () => {
  it("summarizes the result: duration, message, warnings, and output parameters", () => {
    renderPanel(completedTask);

    expect(screen.getByTestId("inspector-duration")).toHaveTextContent("1m 05s");
    const message = screen.getByTestId("inspector-message");
    expect(message).toHaveTextContent("Calibrated with a narrow sweep");
    expect(message).not.toHaveClass("bg-error/10");
    expect(screen.getByRole("region", { name: "Quality warnings" })).toHaveTextContent(
      "Rabi contrast below 0.3",
    );

    const outputs = screen.getByRole("region", { name: "Output parameters" });
    expect(within(outputs).getByText("rabi_frequency")).toBeInTheDocument();
    expect(within(outputs).getByText("12.5 ± 0.25 MHz")).toBeInTheDocument();
    expect(within(outputs).getByText("4.000e-4 a.u.")).toBeInTheDocument();
    expect(within(outputs).getByText("Calibration DB updated")).toBeInTheDocument();

    expect(screen.getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      "/task-results/task-12",
    );
  });

  it("scrolls in block flow so no overflow-hidden section shrinks when the panel overflows", () => {
    renderPanel(completedTask);

    // A height-capped flex column would shrink the warnings to a sliver in Chromium.
    expect(panel()).toHaveClass("space-y-4", "lg:overflow-y-auto");
    expect(panel()).not.toHaveClass("flex");
    expect(screen.getByRole("region", { name: "Quality warnings" })).toHaveClass("shrink-0");
    expect(figure().parentElement).toHaveClass("h-56", "shrink-0");
  });

  it("tints the message of a failed task as an error", () => {
    renderPanel({ ...completedTask, status: "failed", message: "Fit did not converge" });

    expect(screen.getByTestId("inspector-message")).toHaveClass("border-error/30", "bg-error/10");
  });

  it("keeps input and run parameters and artifacts in collapsed sections", () => {
    renderPanel(completedTask);

    const sections = panel().querySelectorAll("details");
    expect([...sections].map((section) => section.open)).toEqual([false, false, false]);
    const summaries = [...sections].map((section) => section.querySelector("summary")!.textContent);
    expect(summaries).toEqual(["Input parameters1", "Run parameters2", "Artifacts"]);

    expect(within(sections[0]).getByText("7.12 GHz")).toBeInTheDocument();
    expect(within(sections[1]).getByText("1024")).toBeInTheDocument();
    expect(within(sections[1]).getByText("np.arange(0, 200, 4) ns")).toBeInTheDocument();
    expect(within(sections[2]).getByRole("link", { name: "Download 12.nc" })).toBeInTheDocument();
  });

  it("steps through several figures with their matching interactive figures", () => {
    renderPanel(completedTask);

    expect(screen.getByText("Figure 1 / 3")).toBeInTheDocument();
    expect(figure()).toHaveTextContent("/figures/a.png");
    expect(figure()).toHaveAttribute("data-json-figure", "/figures/a.json");
    expect(screen.getByRole("button", { name: "Previous figure" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Next figure" }));
    fireEvent.click(screen.getByRole("button", { name: "Next figure" }));
    expect(screen.getByText("Figure 3 / 3")).toBeInTheDocument();
    expect(figure()).toHaveTextContent("/figures/c.png");
    // The third image has no interactive figure.
    expect(figure()).toHaveAttribute("data-json-figure", "");
    expect(screen.getByRole("button", { name: "Next figure" })).toBeDisabled();
  });

  it("starts again at the first figure when the selection or result changes", () => {
    const { rerenderWith } = renderPanel(completedTask);
    fireEvent.click(screen.getByRole("button", { name: "Next figure" }));
    expect(figure()).toHaveTextContent("/figures/b.png");

    rerenderWith(completedTask, "13");
    expect(screen.getByText("Figure 1 / 3")).toBeInTheDocument();
    expect(figure()).toHaveTextContent("/figures/a.png");

    fireEvent.click(screen.getByRole("button", { name: "Next figure" }));
    rerenderWith({ ...completedTask, task_id: "task-13-rerun" }, "13");
    expect(figure()).toHaveTextContent("/figures/a.png");
  });

  it("shows a single figure without the switcher and omits empty sections", () => {
    renderPanel({
      name: "CheckRabi",
      status: "running",
      figure_path: ["/figures/only.png"],
      warnings: [],
      output_parameters: {},
    });

    expect(figure()).toHaveTextContent("/figures/only.png");
    expect(screen.queryByRole("group", { name: "Figures" })).toBeNull();
    expect(screen.queryByTestId("inspector-duration")).toBeNull();
    expect(screen.queryByTestId("inspector-message")).toBeNull();
    expect(screen.queryByRole("region", { name: "Quality warnings" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Output parameters" })).toBeNull();
    expect(panel().querySelector("details")).toBeNull();
    expect(screen.queryByRole("link", { name: "Result" })).toBeNull();
  });

  it("reports a missing result", () => {
    renderPanel(null);

    expect(screen.getByTestId("inspector-updated")).toHaveTextContent("No result");
    expect(screen.getByText("No result for this task")).toBeInTheDocument();
  });

  it("has no accessibility violations with every section shown and opened", async () => {
    renderPanel({ ...completedTask, status: "failed" });
    panel()
      .querySelectorAll("details")
      .forEach((section) => {
        section.open = true;
      });

    await expectNoA11yViolations();
  });
});

describe("TaskInspectorPanel of a summary", () => {
  const summary: TaskResultSummary = {
    task_id: "task-12",
    name: "CheckT1",
    status: "failed",
    message: "Fit did not converge",
    elapsed_time: "0:01:05",
    end_at: "2026-12-01T00:00:00+00:00",
    figure_count: 1,
    warnings: [],
  };

  beforeEach(() => {
    loadCellThumbnail.mockReset().mockResolvedValue(new Blob(["webp"]));
    useGetTaskResult.mockReset();
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:thumbnail");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  });

  afterEach(() => vi.restoreAllMocks());

  it("shows the summary and its thumbnail while the full result loads", async () => {
    useGetTaskResult.mockReturnValue({ data: undefined, isFetching: true, refetch: vi.fn() });
    renderPanel(summary);

    expect(within(panel()).getByText("failed")).toBeInTheDocument();
    expect(screen.getByTestId("inspector-duration")).toHaveTextContent("1m 05s");
    expect(screen.getByTestId("inspector-message")).toHaveTextContent("Fit did not converge");
    expect(await screen.findByRole("img", { name: "Result for QID 12" })).toHaveAttribute(
      "src",
      "blob:thumbnail",
    );
    expect(screen.getByRole("status")).toHaveTextContent("Loading parameters and artifacts");
    expect(screen.queryByRole("region", { name: "Output parameters" })).toBeNull();
    expect(useGetTaskResult).toHaveBeenCalledWith("task-12", expect.anything());
    await expectNoA11yViolations();
  });

  it("replaces them with the full result", () => {
    useGetTaskResult.mockImplementation(
      fakeTaskResultQuery({ "task-12": taskResultFor("task-12", "12") }),
    );
    renderPanel(summary);

    expect(figure()).toHaveTextContent("/figures/12.png");
    expect(screen.getByRole("region", { name: "Output parameters" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Download 12.nc" })).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
    expect(loadCellThumbnail).not.toHaveBeenCalled();
  });

  it("keeps the summary when the full result fails and offers a retry", async () => {
    const refetch = vi.fn();
    useGetTaskResult.mockReturnValue({ data: undefined, isFetching: false, refetch });
    renderPanel({ ...summary, figure_count: 0 });

    expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
    expect(screen.getByTestId("inspector-message")).toBeInTheDocument();
    expect(screen.getByText("No figure for this result")).toBeInTheDocument();
    await expectNoA11yViolations();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it("asks for nothing when the result is complete or there is none", () => {
    const { rerenderWith } = renderPanel(completedTask);
    rerenderWith({ name: "CheckT1", status: "pending", task_id: null, figure_count: 0 });

    expect(screen.getByText("No figure for this result")).toBeInTheDocument();
    expect(useGetTaskResult).not.toHaveBeenCalled();
  });
});
