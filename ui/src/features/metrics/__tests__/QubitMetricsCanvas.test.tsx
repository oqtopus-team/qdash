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
import { renderWithRouter } from "@/test/router";

import { QubitMetricsCanvas } from "../QubitMetricsCanvas";
import { fakeTaskResultQuery, loadingTaskResultQuery, taskResultFor } from "./taskResultQuery";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

const taskQuery = vi.hoisted(() => ({ useGetTaskResult: vi.fn() }));

vi.mock("@/client/task/task", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task/task")>()),
  useGetTaskResult: taskQuery.useGetTaskResult,
}));

vi.mock("../QubitMetricHistoryModal", () => ({
  QubitMetricHistoryModal: ({ qid }: { qid: string }) => <p>History of {qid}</p>,
}));

// Q12 and Q13 link to a task result; Q7's task ID is blank, and Q5 has no value.
const TASK_IDS: Record<number, string> = { 12: "task-12", 13: "task-13", 7: "   " };

function metricsFor(count: number) {
  return Object.fromEntries(
    Array.from({ length: count }, (_, qid) => [
      String(qid),
      { value: qid === 5 ? null : 20 + (qid % 50), stddev: 0.5, task_id: TASK_IDS[qid] },
    ]),
  );
}

const taskResults = {
  "task-12": taskResultFor("task-12", "12"),
  "task-13": taskResultFor("task-13", "13"),
};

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
  taskQuery.useGetTaskResult.mockImplementation(fakeTaskResultQuery(taskResults));
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  taskQuery.useGetTaskResult.mockReset();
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

  it("keeps its screen-reader text inside the positioned canvas root", () => {
    renderCanvas(12);
    expectSrOnlyAnchoredToCanvas(screen.getByRole("application", { name: "T1 chip canvas" }));
  });

  it("shows the task result behind the value with a link to it", () => {
    renderCanvas(12);
    jumpTo("Q12");

    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith("task-12", {
      query: { enabled: true },
    });
    const panel = within(inspector()!);
    expect(panel.getByText("CheckT1")).toBeInTheDocument();
    expect(panel.getByTestId("inspector-duration")).toHaveTextContent("1m 05s");
    expect(panel.getByTestId("inspector-message")).toHaveTextContent("Fitted T1 for 12");
    expect(panel.getByRole("img", { name: "Result for QID 12" })).toHaveAttribute(
      "src",
      "/api/executions/figure?path=%2Ffigures%2F12.png",
    );
    expect(panel.getByRole("region", { name: "Quality warnings" })).toHaveTextContent(
      "Sweep window short for 12",
    );
    expect(panel.getByRole("region", { name: "Output parameters" })).toHaveTextContent(
      /t1\s*25\.1.*± 0\.5.*us/,
    );
    for (const section of ["Input parameters", "Run parameters", "Artifacts"]) {
      expect(panel.getByText(section).closest("details")).not.toHaveAttribute("open");
    }
    expect(panel.getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      "/task-results/task-12",
    );
  });

  it("loads the next qubit's result when the arrow keys step the selection", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });
    jumpTo("Q12");

    fireEvent.keyDown(canvas, { key: "ArrowRight" });

    expect(inspector()).toHaveAccessibleName("Qubit 13 inspector");
    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith("task-13", {
      query: { enabled: true },
    });
    const panel = within(inspector()!);
    expect(panel.getByRole("img", { name: "Result for QID 13" })).toHaveAttribute(
      "src",
      "/api/executions/figure?path=%2Ffigures%2F13.png",
    );
    expect(panel.getByTestId("inspector-message")).toHaveTextContent("Fitted T1 for 13");
    expect(panel.getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      "/task-results/task-13",
    );
  });

  it.each([
    ["Q3", "a value without a task ID", "No figure for this result"],
    ["Q5", "no value", "No data for this metric"],
    ["Q7", "a blank task ID", "No figure for this result"],
  ])("fetches nothing for %s, which has %s", (query, _case, emptyText) => {
    renderCanvas(12);
    jumpTo(query);

    const panel = within(inspector()!);
    expect(panel.getByRole("status")).toHaveTextContent(emptyText);
    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith("", { query: { enabled: false } });
    expect(taskQuery.useGetTaskResult).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ query: { enabled: true } }),
    );
    expect(panel.queryByRole("link", { name: "Result" })).toBeNull();
  });

  it("shows a loading indicator, then an error notice, for the task result", () => {
    taskQuery.useGetTaskResult.mockImplementation(loadingTaskResultQuery);
    renderCanvas(12);
    jumpTo("Q12");

    const panel = within(inspector()!);
    expect(panel.getByRole("status")).toHaveTextContent("Loading task result details");
    expect(panel.getByRole("link", { name: "Result" })).toBeInTheDocument();

    taskQuery.useGetTaskResult.mockImplementation(fakeTaskResultQuery({}));
    jumpTo("Q13");

    expect(within(inspector()!).getByRole("alert")).toHaveTextContent(
      "Task result details could not be loaded.",
    );
  });

  it("lays the inspector out as a scrolling block, not a shrinking flex column", () => {
    renderCanvas(12);
    jumpTo("Q12");

    const panel = inspector()!;
    expect(panel).toHaveClass("space-y-4", "lg:max-h-[min(70vh,720px)]", "lg:overflow-y-auto");
    expect(panel).not.toHaveClass("flex");
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderCanvas(12);
    jumpTo("Q12");
    expect(within(inspector()!).getByText("CheckT1")).toBeInTheDocument();

    await expectNoA11yViolations();
  });
});
