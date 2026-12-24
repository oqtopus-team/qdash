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

import { QubitTaskCanvas } from "../QubitTaskCanvas";

const { taskResults, loading, chipSize } = vi.hoisted(() => ({
  taskResults: { current: {} as Record<string, unknown> },
  loading: { current: false },
  chipSize: { current: 12 },
}));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => squareChipTopology(chipSize.current),
}));

vi.mock("@/hooks/useQubitTaskResults", () => ({
  useQubitTaskResults: () => ({
    data: loading.current ? undefined : { data: { result: taskResults.current } },
    isLoading: loading.current,
    isFetching: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("@/client/task-result/task-result", () => ({ downloadFiguresAsZip: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: vi.fn() }) }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path, jsonFigurePath }: { path: string; jsonFigurePath?: string | null }) => (
    <p data-testid="task-figure" data-json-figure={jsonFigurePath ?? ""}>
      {path}
    </p>
  ),
}));
vi.mock("@/features/chip/modals/TaskHistoryModal", () => ({
  TaskHistoryModal: ({ isOpen, qid }: { isOpen: boolean; qid: string }) =>
    isOpen ? <p>History of qubit {qid}</p> : null,
}));

/** Completed results with figures, except a failed Q5, a running Q7, and Q9 without files. */
function results(count = 144) {
  return Object.fromEntries(
    Array.from({ length: count }, (_, qid) => [
      String(qid),
      {
        name: "CheckRabi",
        status: qid === 5 ? "failed" : qid === 7 ? "running" : "completed",
        figure_path: qid === 9 ? null : `/figures/${qid}.png`,
        json_figure_path: qid === 5 ? [`/figures/${qid}.json`, "/figures/other.json"] : null,
        end_at: "2026-12-01T00:00:00+00:00",
      },
    ]),
  );
}

function renderCanvas() {
  return renderWithRouter(
    <QubitTaskCanvas
      chipId="chip-1"
      topologyId="square"
      selectedTask="CheckRabi"
      selectedDate="latest"
      gridSize={chipSize.current}
    />,
  );
}

const jumpTo = (query: string) => canvasJumpTo("Jump to qubit or MUX", query);
// The count renders as several text nodes.
const selectionCount = () =>
  screen.getByText(
    (_, element) => element?.tagName === "SPAN" && /selected$/.test(element.textContent ?? ""),
  ).textContent;
const inspector = () => screen.queryByRole("complementary", { name: /inspector/ });
const canvas = () => screen.getByRole("application", { name: "CheckRabi qubit canvas" });

/** Click cell (row, col) of the 12x12 chip fitted to the 800x560 fallback viewport. */
function clickCell(row: number, col: number) {
  const scale = (560 - 48) / (12 * 66 - 6);
  const offsetX = 400 - ((12 * 66 - 6) / 2) * scale;
  const point = {
    clientX: offsetX + (col * 66 + 30) * scale,
    clientY: 24 + (row * 66 + 30) * scale,
    pointerId: 1,
    button: 0,
  };
  fireEvent.pointerDown(canvas(), point);
  fireEvent.pointerUp(canvas(), point);
}

let restoreCanvas: () => void;
let restoreImages: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
  restoreImages = installFigureImageStub();
  chipSize.current = 12;
  taskResults.current = results();
  loading.current = false;
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  restoreImages();
});

describe("QubitTaskCanvas", () => {
  it("draws status tiles with QIDs and status marks until figures load", () => {
    renderCanvas();

    const frame = lastCanvasFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(144);
    expect(frame.images).toHaveLength(0);
    expect(frame.texts).toContain("143");
    expect(frame.texts).toContain("✕");
    expect(frame.texts).toContain("↻");
  });

  it("draws every qubit's figure without a display toggle once loaded", () => {
    renderCanvas();
    expect(screen.queryByRole("tablist", { name: "Grid display" })).toBeNull();
    // Q9 has no figure, so it is never requested.
    expect(figureImages()).toHaveLength(143);

    loadAllFigures();

    const frame = lastCanvasFrame();
    expect(frame.images).toHaveLength(143);
    expect(frame.images).toContain(executionFigureUrl("/figures/0.png"));
    expect(frame.images).not.toContain(executionFigureUrl("/figures/9.png"));
    // Overlays keep the QID and status readable on the figures.
    expect(frame.texts).toContain("143");
    expect(frame.texts).toContain("✕");
    expect(frame.texts).toContain("↻");
  });

  it("keeps the status tile of a qubit whose figure failed to load", () => {
    renderCanvas();
    const broken = figureImages().find((image) => image.src.includes("%2F3.png"))!;

    broken.fail();
    loadAllFigures();

    const frame = lastCanvasFrame();
    expect(frame.images).toHaveLength(142);
    expect(frame.images).not.toContain(executionFigureUrl("/figures/3.png"));
  });

  it("fetches no figures for cells under 16px, as on a fitted 1024-qubit chip", () => {
    chipSize.current = 32;
    taskResults.current = results(1024);
    renderCanvas();
    loadAllFigures();

    // Fitted to 800x560, a 32x32 chip's cells are about 14.6px.
    expect(figureImages()).toHaveLength(0);
    expect(lastCanvasFrame().images).toHaveLength(0);
    expect(lastCanvasFrame().fills).toBeGreaterThanOrEqual(1024);
  });

  it("shows the selected qubit's live figure and steps it with the arrow keys", () => {
    renderCanvas();

    clickCell(0, 5);
    const panel = inspector()!;
    expect(panel).toHaveAccessibleName("Qubit 5 inspector");
    expect(within(panel).getByText("failed")).toBeInTheDocument();
    expect(within(panel).getByTestId("task-figure")).toHaveTextContent("/figures/5.png");
    expect(within(panel).getByTestId("task-figure")).toHaveAttribute(
      "data-json-figure",
      "/figures/5.json",
    );
    expect(within(panel).getByRole("link", { name: "Details" })).toHaveAttribute(
      "href",
      "/chip/chip-1/qubit/5",
    );

    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 6 inspector");
    expect(within(inspector()!).getByTestId("task-figure")).toHaveTextContent("/figures/6.png");

    fireEvent.keyDown(canvas(), { key: "ArrowDown" });
    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 20 inspector");

    jumpTo("Q9");
    expect(within(inspector()!).getByText("No figure for this result")).toBeInTheDocument();
  });

  it("toggles download selection by click and Enter in download mode", () => {
    renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    // Starting selects every qubit with files.
    expect(selectionCount()).toBe("143 / 143 selected");
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(selectionCount()).toBe("0 / 143 selected");

    clickCell(0, 3);
    expect(selectionCount()).toBe("1 / 143 selected");
    expect(inspector()).toBeNull();
    // Q9 has nothing to download.
    clickCell(0, 9);
    expect(selectionCount()).toBe("1 / 143 selected");

    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");
    fireEvent.keyDown(canvas(), { key: "Enter" });
    expect(selectionCount()).toBe("2 / 143 selected");
    fireEvent.keyDown(canvas(), { key: " " });
    expect(selectionCount()).toBe("1 / 143 selected");
  });

  it("opens the task history from the inspector", () => {
    renderCanvas();
    jumpTo("Q12");

    fireEvent.click(screen.getByRole("button", { name: "History" }));
    expect(screen.getByText("History of qubit 12")).toBeInTheDocument();
  });

  it("shows the loading panel on first load", () => {
    loading.current = true;
    renderCanvas();
    expect(screen.queryByTestId("chip-canvas")).toBeNull();
    expect(document.querySelector(".loading-spinner")).not.toBeNull();
  });

  it("has no accessibility violations with figures and the inspector open", async () => {
    renderCanvas();
    loadAllFigures();
    jumpTo("Q3");
    expect(inspector()).not.toBeNull();

    await expectNoA11yViolations();
  });
});
