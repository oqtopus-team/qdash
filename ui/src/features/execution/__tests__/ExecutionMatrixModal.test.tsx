import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionMatrixModal } from "@/features/execution/ExecutionMatrixModal";
import {
  buildQubitMatrix,
  matrixVisibility,
  type QubitMatrix,
} from "@/features/execution/executionQubitMatrix";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { ExecutionGraphNode, ExecutionGraphTask } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { installCanvasContextStub } from "@/test/chipCanvas";

import { graphNode } from "./executionGraphFixture";

vi.mock("@/components/canvas/cellThumbnail", () => ({
  loadCellThumbnail: vi.fn(() => new Promise(() => undefined)),
}));

const CALL_IDS = ["call:CheckT1", "call:CheckRamsey"];
const TASK_NAMES = ["CheckT1", "CheckRamsey"];

/** Two calls on Q0 upwards; Q1 fails in the first. */
function tasksOf(qubits: number): ExecutionGraphTask[] {
  return CALL_IDS.flatMap((node_id, call) =>
    Array.from({ length: qubits }, (_, qid) => ({
      task_id: `${node_id}:Q${qid}`,
      node_id,
      name: TASK_NAMES[call],
      qid: String(qid),
      status: call === 0 && qid === 1 ? "failed" : "completed",
      upstream_id: null,
      warning_count: 0,
      elapsed_time: "0:00:12",
    })),
  );
}

function callsOf(qubits: number): ExecutionGraphNode[] {
  return CALL_IDS.map((node_id, call) =>
    graphNode({
      node_id,
      task_name: TASK_NAMES[call],
      label: TASK_NAMES[call],
      total: qubits,
      completed: call === 0 ? qubits - 1 : qubits,
      failed: call === 0 ? 1 : 0,
      elapsed_time: call === 0 ? "0:05:00" : undefined,
    }),
  );
}

function matrixOf(qubits: number): QubitMatrix {
  const matrix = buildQubitMatrix(tasksOf(qubits));
  if (!matrix) throw new Error("No targets in the fixtures");
  return matrix;
}

interface RenderOptions {
  qubits?: number;
  calls?: readonly ExecutionGraphNode[];
  query?: string;
  failedOnly?: boolean;
  selectedQid?: string | null;
  figureScopeKey?: string | null;
}

function renderModal({
  qubits = 16,
  calls = callsOf(qubits),
  query = "",
  failedOnly = false,
  selectedQid = null,
  figureScopeKey = null,
}: RenderOptions = {}) {
  const matrix = matrixOf(qubits);
  const handlers = {
    onSelectNode: vi.fn(),
    onClose: vi.fn(),
    onQueryChange: vi.fn(),
    onFailedOnlyChange: vi.fn(),
    onSelectCell: vi.fn(),
    onFocusQid: vi.fn(),
  };
  const view = render(
    <ExecutionMatrixModal
      node={calls[0]}
      calls={calls}
      matrix={matrix}
      visibility={matrixVisibility(matrix, query, failedOnly)}
      query={query}
      failedOnly={failedOnly}
      selectedQid={selectedQid}
      figureScopeKey={figureScopeKey}
      {...handlers}
    />,
  );
  return { ...view, ...handlers, matrix };
}

const dialog = () => screen.getByRole("dialog");
const canvasViewport = () =>
  within(dialog()).getByRole("application", {
    name: "CheckT1 qubit matrix, 15 of 16 completed, 1 failed, expanded",
  });

let restoreCanvas: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
  vi.spyOn(figurePreviewCache, "subscribe").mockImplementation(() => () => undefined);
  vi.spyOn(figurePreviewCache, "getSnapshot").mockReturnValue({ status: "loading" });
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  vi.restoreAllMocks();
});

describe("ExecutionMatrixModal", () => {
  it("renders an interactive chip canvas with zoom, search, filter, and no a11y issues", async () => {
    renderModal();

    expect(dialog()).toHaveAccessibleName("CheckT1");
    expect(dialog()).toHaveTextContent("15/16");
    expect(within(dialog()).getByText("1 failed", { selector: ".badge" })).toBeTruthy();
    expect(dialog()).toHaveTextContent("Elapsed 0:05:00");
    expect(canvasViewport()).toBeTruthy();
    expect(within(dialog()).getByRole("button", { name: "Zoom in" })).toBeTruthy();
    expect(within(dialog()).getByRole("button", { name: "Zoom out" })).toBeTruthy();
    expect(within(dialog()).getByRole("button", { name: "Fit to screen" })).toBeTruthy();
    expect(within(dialog()).getByRole("searchbox", { name: "Jump to target" })).toBeTruthy();
    expect(within(dialog()).getByRole("combobox", { name: "Filter qubits" })).toBeTruthy();
    expect(within(dialog()).queryByRole("button", { name: "Fullscreen" })).toBeNull();

    // The dialog is portalled, so the whole document is checked.
    await expectNoA11yViolations();
  });

  it("stays closed without a call", () => {
    const matrix = matrixOf(4);
    render(
      <ExecutionMatrixModal
        node={null}
        calls={callsOf(4)}
        matrix={matrix}
        visibility={null}
        query=""
        failedOnly={false}
        selectedQid={null}
        figureScopeKey={null}
        onSelectNode={vi.fn()}
        onClose={vi.fn()}
        onQueryChange={vi.fn()}
        onFailedOnlyChange={vi.fn()}
        onSelectCell={vi.fn()}
      />,
    );

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("steps to the next and previous call, wrapping around", () => {
    const { onSelectNode } = renderModal();

    fireEvent.click(within(dialog()).getByRole("button", { name: "Next call" }));
    expect(onSelectNode).toHaveBeenLastCalledWith("call:CheckRamsey");

    fireEvent.click(within(dialog()).getByRole("button", { name: "Previous call" }));
    expect(onSelectNode).toHaveBeenLastCalledWith("call:CheckRamsey");
    expect(onSelectNode).toHaveBeenCalledTimes(2);
  });

  it("offers no call buttons for a graph of one call", () => {
    renderModal({ calls: callsOf(16).slice(0, 1) });

    expect(within(dialog()).queryByRole("button", { name: "Next call" })).toBeNull();
    expect(within(dialog()).queryByRole("button", { name: "Previous call" })).toBeNull();
  });

  it("jumps to a searched target, shows its preview aside, and opens its details", async () => {
    const { onSelectCell, onClose } = renderModal({ figureScopeKey: "project-a:session" });

    const search = within(dialog()).getByRole("searchbox", { name: "Jump to target" });
    fireEvent.change(search, { target: { value: "Q1" } });
    fireEvent.submit(search.closest("form")!);

    const aside = within(dialog()).getByRole("complementary", { name: "Q1 preview" });
    expect(aside).toHaveTextContent("Q1");
    expect(aside).toHaveTextContent("failed");
    await expectNoA11yViolations();

    fireEvent.click(within(aside).getByRole("button", { name: "Open details" }));
    expect(onSelectCell).toHaveBeenCalledExactlyOnceWith(
      "call:CheckT1",
      expect.objectContaining({ taskId: "call:CheckT1:Q1", status: "failed" }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("focuses the selected qubit's flow from the preview aside", () => {
    const { onFocusQid, onClose } = renderModal({ selectedQid: "1" });

    const aside = within(dialog()).getByRole("complementary", { name: "Q1 preview" });
    fireEvent.click(within(aside).getByRole("button", { name: "View Q1 flow" }));
    expect(onFocusQid).toHaveBeenCalledExactlyOnceWith("1");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("opens the selected target on Enter from the canvas", () => {
    const { onSelectCell, onClose } = renderModal({ selectedQid: "1" });

    fireEvent.keyDown(canvasViewport(), { key: "Enter" });
    expect(onSelectCell).toHaveBeenCalledExactlyOnceWith(
      "call:CheckT1",
      expect.objectContaining({ taskId: "call:CheckT1:Q1", status: "failed" }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shares the page's filter and shows an empty state when nothing matches", () => {
    const { onQueryChange, onFailedOnlyChange } = renderModal({ query: "Q999" });

    expect(within(dialog()).getByText("No targets match the current filter")).toBeTruthy();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Clear qubit filter" }));
    expect(onQueryChange).toHaveBeenLastCalledWith("");

    fireEvent.click(within(dialog()).getByRole("button", { name: /failed/i }));
    expect(onFailedOnlyChange).toHaveBeenLastCalledWith(true);
  });

  it("closes on the close button", () => {
    const { onClose } = renderModal();

    fireEvent.click(within(dialog()).getByRole("button", { name: "Close expanded matrix" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
