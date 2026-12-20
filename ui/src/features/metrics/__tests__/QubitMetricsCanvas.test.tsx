import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  expectSrOnlyAnchoredToCanvas,
  installCanvasContextStub,
  lastCanvasFrame as lastFrame,
  squareChipTopology as squareTopology,
} from "@/test/chipCanvas";
import { executionFigureUrl } from "@/lib/utils/executionFiles";
import { renderWithRouter } from "@/test/router";

import { QubitMetricsCanvas } from "../QubitMetricsCanvas";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
const useGetTaskResult = vi.hoisted(() => vi.fn());

vi.mock("@/client/task/task", () => ({ useGetTaskResult }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

vi.mock("../QubitMetricHistoryModal", () => ({
  QubitMetricHistoryModal: ({ qid }: { qid: string }) => <p>History of {qid}</p>,
}));

function metricsFor(count: number) {
  return Object.fromEntries(
    Array.from({ length: count }, (_, qid) => [
      String(qid),
      {
        value: qid === 5 ? null : 20 + (qid % 50),
        stddev: 0.5,
        // Every qubit with a value but Q9 and Q10 (a blank ID) links the task result that
        // produced it.
        task_id: qid === 5 || qid === 9 ? null : qid === 10 ? "   " : `task-${qid}`,
      },
    ]),
  );
}

const baseProps = {
  title: "T1",
  metricKey: "t1",
  unit: "us",
  colorScale: { min: 0, max: 0, colors: ["#440154", "#fde724"] },
  chipId: "chip-1",
  topologyId: "square",
  selectedDate: "latest",
};

function renderCanvas(size: number) {
  topology.current = squareTopology(size);
  return renderWithRouter(
    <QubitMetricsCanvas {...baseProps} metricData={metricsFor(size * size)} gridSize={size} />,
  );
}

const jumpTo = (query: string) => canvasJumpTo("Jump to qubit or MUX", query);

const inspector = () => screen.queryByRole("complementary", { name: /inspector/ });

let restoreCanvas: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
  useGetTaskResult.mockImplementation((taskId: string) => ({
    data: { data: { figure_path: [`/figures/${taskId}.png`], json_figure_path: null } },
    isLoading: false,
    error: null,
  }));
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  vi.clearAllMocks();
});

describe("QubitMetricsCanvas", () => {
  it("draws a 144-qubit chip at the compact level with QIDs and values", () => {
    renderCanvas(12);

    const frame = lastFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(144);
    expect(frame.texts).toContain("143");
    expect(frame.texts).toContain("N/A");
    expect(frame.texts).not.toContain("(us)");
    expect(inspector()).toBeNull();
  });

  it("draws a 1024-qubit chip as an overview without text", () => {
    renderCanvas(32);

    const frame = lastFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(1024);
    expect(frame.texts).toEqual([]);
    expect(screen.getByTestId("chip-canvas-minimap")).toBeInTheDocument();
  });

  it("jumps to a searched qubit, zooms in to detail, and inspects it", () => {
    renderCanvas(32);

    jumpTo("Q143");

    const panel = inspector();
    expect(panel).toHaveAccessibleName("Qubit 143 inspector");
    expect(within(panel!).getByText("Q143")).toBeInTheDocument();
    expect(within(panel!).getByText("MUX 39")).toBeInTheDocument();
    expect(within(panel!).getByTestId("inspector-value")).toHaveTextContent("63.0000 ± 0.5000 us");
    expect(within(panel!).getByRole("link", { name: "Details" })).toHaveAttribute(
      "href",
      "/chip/chip-1/qubit/143",
    );
    // Zoomed far enough for the detail level: units and stddev are drawn.
    expect(lastFrame().texts).toContain("(us)");
    expect(lastFrame().texts).toContain("± 0.50");
  });

  it("accepts a bare number, reports no match, and frames a MUX without selecting", () => {
    renderCanvas(12);

    jumpTo("999");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
    expect(inspector()).toBeNull();

    jumpTo("MUX 3");
    expect(screen.queryByText("No match")).toBeNull();
    expect(inspector()).toBeNull();

    jumpTo("5");
    expect(inspector()).toHaveAccessibleName("Qubit 5 inspector");
    expect(within(inspector()!).getByTestId("inspector-value")).toHaveTextContent("No data");
  });

  it("steps the inspected qubit with the arrow keys and clears it with Escape", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });

    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");

    jumpTo("Q12");
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 13 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Qubit 25 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowUp" });
    fireEvent.keyDown(canvas, { key: "ArrowLeft" });
    expect(inspector()).toHaveAccessibleName("Qubit 12 inspector");

    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(inspector()).toBeNull();
  });

  it("zooms with the toolbar and keys, and fits again with 0", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });
    const zoomReadout = () => screen.getByRole("group", { name: "Zoom" }).textContent;
    const fitted = zoomReadout();

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    fireEvent.keyDown(canvas, { key: "+" });
    expect(zoomReadout()).not.toBe(fitted);

    fireEvent.keyDown(canvas, { key: "0" });
    expect(zoomReadout()).toBe(fitted);
  });

  it("drops the hover tooltip when the keyboard moves the camera under a resting pointer", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });
    const hoverTooltip = () => canvas.querySelector("div.pointer-events-none");
    // Q0's center in the fitted view: scale 512/786, offset (144, 24).
    const scale = 512 / 786;
    fireEvent.pointerMove(canvas, { clientX: 144 + 30 * scale, clientY: 24 + 30 * scale });
    expect(hoverTooltip()).not.toBeNull();

    fireEvent.keyDown(canvas, { key: "+" });
    expect(hoverTooltip()).toBeNull();
  });

  it("opens the qubit history from the inspector", async () => {
    renderCanvas(12);
    jumpTo("Q7");

    fireEvent.click(screen.getByRole("button", { name: "History" }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("7 - T1");
    expect(within(dialog).getByText("History of 7")).toBeInTheDocument();
    await expectNoA11yViolations(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Close history" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toHaveAccessibleName("Qubit 7 inspector");
  });

  it("shows the figure of the task result behind the inspected value", async () => {
    renderCanvas(12);
    jumpTo("Q12");

    const panel = inspector()!;
    expect(useGetTaskResult).toHaveBeenLastCalledWith("task-12");
    expect(within(panel).getByRole("img", { name: "Result for QID 12" })).toHaveAttribute(
      "src",
      executionFigureUrl("/figures/task-12.png"),
    );
    expect(within(panel).getByRole("button", { name: "Expand figure" })).toBeInTheDocument();

    fireEvent.keyDown(screen.getByRole("application", { name: "T1 chip canvas" }), {
      key: "ArrowRight",
    });
    expect(useGetTaskResult).toHaveBeenLastCalledWith("task-13");
    expect(within(inspector()!).getByRole("img", { name: "Result for QID 13" })).toHaveAttribute(
      "src",
      executionFigureUrl("/figures/task-13.png"),
    );
    await expectNoA11yViolations();
  });

  it("explains a missing figure without fetching a task result", async () => {
    renderCanvas(12);

    jumpTo("Q9");
    expect(within(inspector()!).getByText("No figure for this result")).toBeInTheDocument();
    jumpTo("Q5");
    expect(within(inspector()!).getByText("No data for this metric")).toBeInTheDocument();
    expect(within(inspector()!).queryByRole("img")).toBeNull();
    expect(useGetTaskResult).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("treats a blank task ID as no figure without fetching a task result", () => {
    renderCanvas(12);

    jumpTo("Q10");
    expect(within(inspector()!).getByText("No figure for this result")).toBeInTheDocument();
    expect(within(inspector()!).queryByRole("img")).toBeNull();
    expect(useGetTaskResult).not.toHaveBeenCalled();
  });

  it("keeps its screen-reader text inside the positioned canvas root", () => {
    renderCanvas(12);
    expectSrOnlyAnchoredToCanvas(screen.getByRole("application", { name: "T1 chip canvas" }));
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderCanvas(12);
    jumpTo("Q3");
    expect(inspector()).not.toBeNull();

    await expectNoA11yViolations();
  });
});
