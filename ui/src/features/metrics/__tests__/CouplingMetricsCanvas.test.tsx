import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  installCanvasContextStub,
  lastCanvasFrame,
  squareChipTopology,
} from "@/test/chipCanvas";
import { executionFigureUrl } from "@/lib/utils/executionFiles";
import { renderWithRouter } from "@/test/router";

import { CouplingMetricsCanvas } from "../CouplingMetricsCanvas";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
const useGetTaskResult = vi.hoisted(() => vi.fn());

vi.mock("@/client/task/task", () => ({ useGetTaskResult }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

vi.mock("../CouplingMetricHistoryModal", () => ({
  CouplingMetricHistoryModal: ({ couplingId }: { couplingId: string }) => (
    <p>History of {couplingId}</p>
  ),
}));

// Forward-direction values only, with 0-12 missing and 2-3 not linked to a task result.
function couplingMetrics(couplings: [number, number][]) {
  return Object.fromEntries(
    couplings
      .filter(([a, b]) => !(a === 0 && b === 12))
      .map(([a, b]) => [
        `${a}-${b}`,
        { value: 90 + ((a + b) % 10), task_id: a === 2 && b === 3 ? null : `task-${a}-${b}` },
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

  it("shows the figure of the task result behind the inspected value", async () => {
    renderCanvas(12);
    jumpTo("0-1");

    expect(useGetTaskResult).toHaveBeenLastCalledWith("task-0-1");
    expect(within(inspector()!).getByRole("img", { name: "Result for QID 0-1" })).toHaveAttribute(
      "src",
      executionFigureUrl("/figures/task-0-1.png"),
    );
    expect(within(inspector()!).getByRole("button", { name: "Expand figure" })).toBeInTheDocument();

    fireEvent.keyDown(screen.getByRole("application", { name: "ZX90 coupling canvas" }), {
      key: "ArrowRight",
    });
    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");
    expect(useGetTaskResult).toHaveBeenLastCalledWith("task-1-2");
    expect(within(inspector()!).getByRole("img", { name: "Result for QID 1-2" })).toHaveAttribute(
      "src",
      executionFigureUrl("/figures/task-1-2.png"),
    );
    await expectNoA11yViolations();
  });

  it("explains a missing figure without fetching a task result", async () => {
    renderCanvas(12);

    jumpTo("2-3");
    expect(within(inspector()!).getByText("No figure for this result")).toBeInTheDocument();
    jumpTo("0-12");
    expect(within(inspector()!).getByText("No data for this metric")).toBeInTheDocument();
    expect(within(inspector()!).queryByRole("img")).toBeNull();
    expect(useGetTaskResult).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderCanvas(12);
    jumpTo("0-1");
    expect(inspector()).not.toBeNull();

    await expectNoA11yViolations();
  });
});
