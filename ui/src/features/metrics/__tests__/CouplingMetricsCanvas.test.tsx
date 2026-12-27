import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  installCanvasContextStub,
  lastCanvasFrame,
  squareChipTopology,
} from "@/test/chipCanvas";
import { renderWithRouter } from "@/test/router";

import { CouplingMetricsCanvas } from "../CouplingMetricsCanvas";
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

vi.mock("../CouplingMetricHistoryModal", () => ({
  CouplingMetricHistoryModal: ({ couplingId }: { couplingId: string }) => (
    <p>History of {couplingId}</p>
  ),
}));

// 0-1 and 1-2 link to a task result; 2-3's task ID is blank.
const TASK_IDS: Record<string, string> = { "0-1": "task-0-1", "1-2": "task-1-2", "2-3": "   " };

const taskResults = {
  "task-0-1": taskResultFor("task-0-1", "0-1"),
  "task-1-2": taskResultFor("task-1-2", "1-2"),
};

// Forward-direction values only, with 0-12 missing.
function couplingMetrics(couplings: [number, number][]) {
  return Object.fromEntries(
    couplings
      .filter(([a, b]) => !(a === 0 && b === 12))
      .map(([a, b]) => [
        `${a}-${b}`,
        { value: 90 + ((a + b) % 10), task_id: TASK_IDS[`${a}-${b}`] },
      ]),
  );
}

function renderCanvas(size: number) {
  const chip = squareChipTopology(size);
  topology.current = chip;
  renderWithRouter(
    <CouplingMetricsCanvas
      metricData={couplingMetrics(chip.couplings)}
      title="ZX90"
      metricKey="zx90_gate_fidelity"
      unit="%"
      colorScale={{ min: 0, max: 0, colors: ["#440154", "#fde724"] }}
      gridSize={size}
      chipId="chip-1"
      topologyId="square"
      selectedDate="latest"
    />,
  );
  return chip;
}

const jumpTo = (query: string) => canvasJumpTo("Jump to coupling, qubit, or MUX", query);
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

describe("CouplingMetricsCanvas", () => {
  it("draws qubit cells and every coupling badge with compact values", () => {
    const chip = renderCanvas(12);
    expect(chip.couplings).toHaveLength(264);

    const frame = lastCanvasFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(144 + 264);
    expect(frame.texts).toContain("143");
    expect(frame.texts).toContain("91.00");
    expect(frame.texts).toContain("—");
    expect(frame.texts.some((text) => text.includes("→"))).toBe(false);
    expect(inspector()).toBeNull();
  });

  it("jumps to a coupling in either direction and shows its detail", () => {
    renderCanvas(12);

    for (const query of ["0-1", "1-0", "Q0-Q1"]) {
      jumpTo(query);
      expect(inspector()).toHaveAccessibleName("Coupling 0-1 inspector");
    }
    expect(within(inspector()!).getByTestId("inspector-value")).toHaveTextContent("91.0000 %");
    // Zoomed in to the detail level: coupling IDs are drawn.
    expect(lastCanvasFrame().texts).toContain("0→1");

    jumpTo("0-12");
    expect(within(inspector()!).getByTestId("inspector-value")).toHaveTextContent("No data");
  });

  it("frames a qubit or MUX without selecting and reports a miss", () => {
    renderCanvas(12);

    jumpTo("Q12");
    expect(screen.queryByText("No match")).toBeNull();
    expect(inspector()).toBeNull();
    jumpTo("MUX 3");
    expect(inspector()).toBeNull();
    jumpTo("0-5");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
  });

  it("keeps the selected pair when the direction flips", () => {
    renderCanvas(12);
    jumpTo("0-1");

    fireEvent.click(screen.getByRole("button", { name: "Forward" }));

    expect(screen.getByRole("button", { name: "Reverse" })).toHaveAttribute("aria-pressed", "true");
    expect(inspector()).toHaveAccessibleName("Coupling 1-0 inspector");
    expect(within(inspector()!).getByTestId("inspector-value")).toHaveTextContent("No data");
  });

  it("steps between couplings with the arrow keys", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "ZX90 coupling canvas" });

    jumpTo("0-1");
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Coupling 13-14 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowLeft" });
    expect(inspector()).toHaveAccessibleName("Coupling 12-13 inspector");
    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(inspector()).toBeNull();
  });

  it("opens the coupling history from the inspector", async () => {
    renderCanvas(12);
    jumpTo("2-3");

    fireEvent.click(screen.getByRole("button", { name: "History" }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("2-3 - ZX90");
    expect(within(dialog).getByText("History of 2-3")).toBeInTheDocument();
    await expectNoA11yViolations(dialog);
  });

  it("shows the task result behind the value with a link to it", () => {
    renderCanvas(12);
    jumpTo("0-1");

    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith("task-0-1", {
      query: { enabled: true },
    });
    const panel = within(inspector()!);
    expect(panel.getByText("CheckT1")).toBeInTheDocument();
    expect(panel.getByTestId("inspector-duration")).toHaveTextContent("1m 05s");
    expect(panel.getByTestId("inspector-message")).toHaveTextContent("Fitted T1 for 0-1");
    expect(panel.getByRole("img", { name: "Result for QID 0-1" })).toHaveAttribute(
      "src",
      "/api/executions/figure?path=%2Ffigures%2F0-1.png",
    );
    expect(panel.getByRole("region", { name: "Quality warnings" })).toHaveTextContent(
      "Sweep window short for 0-1",
    );
    expect(panel.getByRole("region", { name: "Output parameters" })).toHaveTextContent(
      /t1\s*25\.1.*± 0\.5.*us/,
    );
    for (const section of ["Input parameters", "Run parameters", "Artifacts"]) {
      expect(panel.getByText(section).closest("details")).not.toHaveAttribute("open");
    }
    expect(panel.getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      "/task-results/task-0-1",
    );
  });

  it("loads the next coupling's result when the arrow keys step the selection", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "ZX90 coupling canvas" });
    jumpTo("0-1");

    fireEvent.keyDown(canvas, { key: "ArrowRight" });

    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");
    expect(taskQuery.useGetTaskResult).toHaveBeenLastCalledWith("task-1-2", {
      query: { enabled: true },
    });
    const panel = within(inspector()!);
    expect(panel.getByRole("img", { name: "Result for QID 1-2" })).toHaveAttribute(
      "src",
      "/api/executions/figure?path=%2Ffigures%2F1-2.png",
    );
    expect(panel.getByTestId("inspector-message")).toHaveTextContent("Fitted T1 for 1-2");
    expect(panel.getByRole("link", { name: "Result" })).toHaveAttribute(
      "href",
      "/task-results/task-1-2",
    );
  });

  it.each([
    ["13-14", "a value without a task ID", "No figure for this result"],
    ["0-12", "no value", "No data for this metric"],
    ["2-3", "a blank task ID", "No figure for this result"],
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
    jumpTo("0-1");

    const panel = within(inspector()!);
    expect(panel.getByRole("status")).toHaveTextContent("Loading task result details");
    expect(panel.getByRole("link", { name: "Result" })).toBeInTheDocument();

    taskQuery.useGetTaskResult.mockImplementation(fakeTaskResultQuery({}));
    jumpTo("1-2");

    expect(within(inspector()!).getByRole("alert")).toHaveTextContent(
      "Task result details could not be loaded.",
    );
  });

  it("lays the inspector out as a scrolling block, not a shrinking flex column", () => {
    renderCanvas(12);
    jumpTo("0-1");

    const panel = inspector()!;
    expect(panel).toHaveClass("space-y-4", "lg:max-h-[min(70vh,720px)]", "lg:overflow-y-auto");
    expect(panel).not.toHaveClass("flex");
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderCanvas(12);
    jumpTo("0-1");
    expect(within(inspector()!).getByText("CheckT1")).toBeInTheDocument();

    await expectNoA11yViolations();
  });
});
