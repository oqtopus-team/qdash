import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { executionFigureUrl } from "@/lib/utils/executionFiles";
import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  figureImages,
  installCanvasContextStub,
  installFigureImageStub,
  lastCanvasFrame,
  loadAllFigures,
  squareChipTopology,
} from "@/test/chipCanvas";
import { renderWithRouter } from "@/test/router";

import { CouplingTaskCanvas } from "../CouplingTaskCanvas";

const { taskResults } = vi.hoisted(() => ({
  taskResults: { current: {} as Record<string, unknown> },
}));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => squareChipTopology(12),
}));

vi.mock("@/hooks/useCouplingTaskResults", () => ({
  useCouplingTaskResults: () => ({
    data: { data: { result: taskResults.current } },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("@/client/task-result/task-result", () => ({ downloadFiguresAsZip: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: vi.fn() }) }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path }: { path: string }) => <p data-testid="task-figure">{path}</p>,
}));
vi.mock("@/features/chip/modals/CouplingTaskHistoryModal", () => ({
  CouplingTaskHistoryModal: ({ isOpen, couplingId }: { isOpen: boolean; couplingId: string }) =>
    isOpen ? <p>History of coupling {couplingId}</p> : null,
}));

/** Forward results for every coupling (0-1 failed), plus a reverse result for 1-0 only. */
function results() {
  const entries = squareChipTopology(12).couplings.map(([a, b]) => [
    `${a}-${b}`,
    {
      name: "CheckCR",
      status: a === 0 && b === 1 ? "failed" : "completed",
      figure_path: `/figures/${a}-${b}.png`,
      end_at: "2026-12-01T00:00:00+00:00",
    },
  ]);
  entries.push([
    "1-0",
    {
      name: "CheckCR",
      status: "completed",
      figure_path: "/figures/1-0.png",
      end_at: "2026-12-01T00:00:00+00:00",
    },
  ]);
  return Object.fromEntries(entries);
}

function renderCanvas() {
  return renderWithRouter(
    <CouplingTaskCanvas
      chipId="chip-1"
      topologyId="square"
      selectedTask="CheckCR"
      selectedDate="latest"
      gridSize={12}
    />,
  );
}

const jumpTo = (query: string) => canvasJumpTo("Jump to coupling, qubit, or MUX", query);
const inspector = () => screen.queryByRole("complementary", { name: /inspector/ });
const canvas = () => screen.getByRole("application", { name: "CheckCR coupling canvas" });
// The count renders as several text nodes.
const selectionCount = () =>
  screen.getByText(
    (_, element) => element?.tagName === "SPAN" && /selected$/.test(element.textContent ?? ""),
  ).textContent;

let restoreCanvas: () => void;
let restoreImages: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
  restoreImages = installFigureImageStub();
  taskResults.current = results();
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  restoreImages();
});

describe("CouplingTaskCanvas", () => {
  it("draws qubit cells and a status badge per coupling result", () => {
    renderCanvas();

    const frame = lastCanvasFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(144 + 264);
    expect(frame.texts).toContain("✕");
    expect(frame.texts).toContain("143");
  });

  it("draws every coupling figure of a fitted 144-qubit chip on first load", () => {
    renderCanvas();
    expect(screen.queryByRole("tablist", { name: "Grid display" })).toBeNull();
    // Fitted to 800x560, the cards are about 20px tall, above the 16px figure gate.
    expect(figureImages()).toHaveLength(264);
    expect(lastCanvasFrame().images).toHaveLength(0);

    loadAllFigures();

    const frame = lastCanvasFrame();
    expect(frame.images).toHaveLength(264);
    expect(frame.images).toContain(executionFigureUrl("/figures/0-1.png"));
    // The failed 0-1 keeps its status mark on the figure.
    expect(frame.texts).toContain("✕");
  });

  it("falls back to status badges once zoomed out below 16px cards", () => {
    renderCanvas();
    loadAllFigures();
    const requested = figureImages().length;

    // Two steps of 1.25 take the ~20px cards to ~13px.
    fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
    fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));

    expect(lastCanvasFrame().images).toHaveLength(0);
    expect(figureImages()).toHaveLength(requested);
  });

  it("draws coupling figures with their ID and status once zoomed in", () => {
    renderCanvas();
    jumpTo("0-1");
    expect(figureImages().length).toBeGreaterThan(0);

    loadAllFigures();

    const frame = lastCanvasFrame();
    expect(frame.images).toContain(executionFigureUrl("/figures/0-1.png"));
    expect(frame.images).toContain(executionFigureUrl("/figures/1-2.png"));
    expect(frame.texts).toContain("0→1");
    expect(frame.texts).toContain("✕");
  });

  it("selects a coupling anywhere on its landscape figure card", () => {
    renderCanvas();
    // The jump centers 0-1 in the 800x560 fallback viewport at 96px cells.
    jumpTo("0-1");
    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");

    // 30px right of center: inside the 0.36-cell half width, outside the 0.26 half height.
    const point = { clientX: 430, clientY: 280, pointerId: 1, button: 0 };
    fireEvent.pointerDown(canvas(), point);
    fireEvent.pointerUp(canvas(), point);
    expect(inspector()).toHaveAccessibleName("Coupling 0-1 inspector");
  });

  it("inspects a coupling's live figure and steps between couplings", () => {
    renderCanvas();

    jumpTo("Q1-Q0");
    const panel = inspector()!;
    expect(panel).toHaveAccessibleName("Coupling 0-1 inspector");
    expect(within(panel).getByText("failed")).toBeInTheDocument();
    expect(within(panel).getByTestId("task-figure")).toHaveTextContent("/figures/0-1.png");

    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");
    expect(within(inspector()!).getByTestId("task-figure")).toHaveTextContent("/figures/1-2.png");
    fireEvent.keyDown(canvas(), { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Coupling 13-14 inspector");
  });

  it("shows only the couplings with a result in the reversed direction", () => {
    renderCanvas();
    jumpTo("0-1");

    fireEvent.click(screen.getByRole("button", { name: "Forward" }));

    expect(inspector()).toHaveAccessibleName("Coupling 1-0 inspector");
    expect(within(inspector()!).getByTestId("task-figure")).toHaveTextContent("/figures/1-0.png");
    jumpTo("1-2");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
  });

  it("reports No match for a qubit the topology does not have, without moving the view", () => {
    renderCanvas();
    jumpTo("Q143");
    expect(screen.queryByRole("status")).toBeNull();

    jumpTo("Q999");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
  });

  it("toggles download selection with Enter and cancels it on a direction change", () => {
    renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(selectionCount()).toBe("0 / 264 selected");

    jumpTo("5-6");
    fireEvent.keyDown(canvas(), { key: "Enter" });
    expect(selectionCount()).toBe("1 / 264 selected");

    fireEvent.click(screen.getByRole("button", { name: "Forward" }));
    expect(screen.queryByText(/selected$/)).toBeNull();
    expect(screen.getByRole("button", { name: "Download" })).toBeInTheDocument();
  });

  it("opens the coupling task history from the inspector", () => {
    renderCanvas();
    jumpTo("2-3");

    fireEvent.click(screen.getByRole("button", { name: "History" }));
    expect(screen.getByText("History of coupling 2-3")).toBeInTheDocument();
  });

  it("has no accessibility violations with figures and the inspector open", async () => {
    renderCanvas();
    jumpTo("0-1");
    loadAllFigures();
    expect(inspector()).not.toBeNull();

    await expectNoA11yViolations();
  });
});
