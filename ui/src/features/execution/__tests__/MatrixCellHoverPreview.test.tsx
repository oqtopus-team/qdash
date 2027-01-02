import { cleanup, render, screen } from "@testing-library/react";
import { type MockInstance, afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  MatrixCellHoverPreview,
  placeMatrixPreview,
} from "@/features/execution/MatrixCellHoverPreview";
import type { MatrixCellHit } from "@/features/execution/ExecutionMatrixCanvas";
import { type MatrixCell, buildQubitMatrix } from "@/features/execution/executionQubitMatrix";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { FigureRequest, FigureSnapshot } from "@/lib/browse/figureRenditionCache";
import type { ExecutionGraphNode, ExecutionGraphTask } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ accessToken: "session-1" }),
}));
vi.mock("@/lib/auth/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/session")>()),
  getAccessToken: () => "session-1",
  getProjectId: () => "project-a",
}));

const VIEWPORT = { width: 1280, height: 800 };
const SIZE = { width: 320, height: 230 };

/** Two calls, CheckT1 then CheckRamsey, each on Q0 to Q15 in a 4 by 4 grid. */
const NODE_IDS = ["call:CheckT1", "call:CheckRamsey"];
const CALL_NODES = NODE_IDS.map((node_id, index): ExecutionGraphNode => ({
  node_id,
  label: node_id,
  task_name: index === 0 ? "CheckT1" : "CheckRamsey",
  call_id: node_id,
  status: "completed",
  total: 16,
  completed: 16,
  failed: 0,
  running: 0,
  scheduled: 0,
  cancelled: 0,
  warning_count: 0,
  qids: [],
  sample_task_ids: [],
}));

function graphTasks(statusOf: (nodeId: string, qid: number) => string): ExecutionGraphTask[] {
  return NODE_IDS.flatMap((node_id) =>
    Array.from({ length: 16 }, (_, qid) => ({
      task_id: `${node_id}:Q${qid}`,
      node_id,
      name: node_id === NODE_IDS[0] ? "CheckT1" : "CheckRamsey",
      qid: String(qid),
      status: statusOf(node_id, qid),
      upstream_id: null,
      warning_count: qid === 5 ? 2 : 0,
      elapsed_time: "0:00:12",
    })),
  );
}

function matrixOf(statusOf: (nodeId: string, qid: number) => string = () => "completed") {
  const matrix = buildQubitMatrix(graphTasks(statusOf));
  if (!matrix) throw new Error("No targets in the fixtures");
  return matrix;
}

function cellOf(matrix: ReturnType<typeof matrixOf>, nodeId: string, qid: string): MatrixCell {
  const cell = matrix.byNode.get(nodeId)?.[matrix.qids.indexOf(qid)];
  if (!cell) throw new Error(`No cell for Q${qid} on ${nodeId}`);
  return cell;
}

const ANCHOR: MatrixCellHit["anchor"] = { x: 400, top: 300, bottom: 312 };

const snapshots = new Map<string, FigureSnapshot>();
const keyOf = ({ taskId, variant }: FigureRequest) => `${variant}:${taskId}`;
// `useSyncExternalStore` needs the same object back while nothing changed.
const LOADING: FigureSnapshot = { status: "loading" };
let prefetch: MockInstance<typeof figurePreviewCache.prefetch>;
/** The tasks whose figures were prefetched, in the order they were asked for. */
const prefetchedTaskIds = () => prefetch.mock.calls.map(([, request]) => request.taskId);

beforeEach(() => {
  snapshots.clear();
  vi.spyOn(figurePreviewCache, "getSnapshot").mockImplementation(
    (_scope, request) => snapshots.get(keyOf(request)) ?? LOADING,
  );
  vi.spyOn(figurePreviewCache, "subscribe").mockImplementation(() => () => undefined);
  prefetch = vi.spyOn(figurePreviewCache, "prefetch").mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  figurePreviewCache.setScope(null);
});

describe("placeMatrixPreview", () => {
  it("centres the box over the cell and puts it above by default", () => {
    expect(placeMatrixPreview(ANCHOR, SIZE, VIEWPORT)).toEqual({
      left: 400 - 160,
      top: 300 - 8 - 230,
    });
  });

  it("moves below the cell when the top of the window is too close", () => {
    const anchor = { x: 400, top: 40, bottom: 52 };
    expect(placeMatrixPreview(anchor, SIZE, VIEWPORT)).toEqual({ left: 240, top: 60 });
  });

  it("keeps a margin from the left and right edges", () => {
    expect(placeMatrixPreview({ ...ANCHOR, x: 20 }, SIZE, VIEWPORT).left).toBe(8);
    expect(placeMatrixPreview({ ...ANCHOR, x: 1270 }, SIZE, VIEWPORT).left).toBe(1280 - 320 - 8);
  });

  it("never leaves the bottom of the viewport when it has to go below", () => {
    const anchor = { x: 400, top: 40, bottom: 780 };
    expect(placeMatrixPreview(anchor, SIZE, VIEWPORT).top).toBe(800 - 230 - 8);
  });
});

describe("MatrixCellHoverPreview", () => {
  it("shows the cell's first figure once the cache holds it", async () => {
    const matrix = matrixOf();
    const cell = cellOf(matrix, NODE_IDS[0], "5");
    snapshots.set(`preview:${cell.taskId}`, { status: "ready", url: "blob:preview-5" });

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[0]}
        matrix={matrix}
        callNodes={CALL_NODES}
      />,
    );

    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent("Q5");
    expect(tooltip).toHaveTextContent("CheckT1");
    expect(tooltip).toHaveTextContent("completed");
    expect(tooltip).toHaveTextContent("0:00:12");
    expect(tooltip).toHaveTextContent("2");
    expect(screen.getByRole("img", { name: "Figure 1 of CheckT1 on Q5" })).toHaveAttribute(
      "src",
      "blob:preview-5",
    );
    expect(figurePreviewCache.scope).toEqual(expect.objectContaining({ projectId: "project-a" }));
    await expectNoA11yViolations(document.body);
  });

  it("shows the thumbnail until the larger rendition arrives", () => {
    const matrix = matrixOf(() => "failed");
    const cell = cellOf(matrix, NODE_IDS[0], "5");
    snapshots.set(`thumbnail:${cell.taskId}`, { status: "ready", url: "blob:thumb-5" });

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[0]}
        matrix={matrix}
        callNodes={CALL_NODES}
      />,
    );

    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:thumb-5");
    expect(screen.getByText("failed").className).toContain("text-error");
  });

  it("collapses to the description alone when the task has no figure", () => {
    const matrix = matrixOf();
    const cell = cellOf(matrix, NODE_IDS[0], "5");
    snapshots.set(`preview:${cell.taskId}`, { status: "missing" });
    snapshots.set(`thumbnail:${cell.taskId}`, { status: "missing" });

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[0]}
        matrix={matrix}
        callNodes={CALL_NODES}
      />,
    );

    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent("Q5");
    expect(tooltip).toHaveTextContent("CheckT1");
    expect(tooltip.querySelector("[data-figure]")).toBeNull();
    expect(screen.queryByTestId("matrix-cell-figure")).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
    expect(tooltip.className).not.toContain("w-[320px]");
  });

  it("asks for no figure of a task that has not started", () => {
    const matrix = matrixOf((_, qid) => (qid === 5 ? "scheduled" : "completed"));
    const cell = cellOf(matrix, NODE_IDS[0], "5");

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[0]}
        matrix={matrix}
        callNodes={CALL_NODES}
      />,
    );

    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();
    expect(screen.queryByTestId("matrix-cell-figure")).toBeNull();
    expect(screen.getByRole("tooltip")).toHaveTextContent("scheduled");
  });

  it("prefetches the neighbouring cells and the same qubit on the calls around", () => {
    // Q6 has not started, and on the first card there is no call before it.
    const matrix = matrixOf((nodeId, qid) =>
      nodeId === NODE_IDS[0] && qid === 6 ? "pending" : "completed",
    );
    const cell = cellOf(matrix, NODE_IDS[0], "5");

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[0]}
        matrix={matrix}
        callNodes={CALL_NODES}
      />,
    );

    // Q5 sits in the second row and column of the 4 by 4 grid.
    expect(prefetchedTaskIds()).toEqual([
      "call:CheckT1:Q4",
      "call:CheckT1:Q1",
      "call:CheckT1:Q9",
      "call:CheckRamsey:Q5",
    ]);
    expect(prefetch).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({ figureIndex: 0, variant: "preview", version: "completed:0:00:12" }),
    );
  });

  it("follows the grid the filter leaves on the card", () => {
    const matrix = matrixOf();
    const cell = cellOf(matrix, NODE_IDS[1], "0");
    // Q0, Q2, Q8 and Q10 remain: a 2 by 2 grid with Q0 in its top left corner.
    const visibility = matrix.qids.map((qid) => ["0", "2", "8", "10"].includes(qid));

    render(
      <MatrixCellHoverPreview
        hit={{ cell, anchor: ANCHOR }}
        nodeId={NODE_IDS[1]}
        matrix={matrix}
        visibility={visibility}
        callNodes={CALL_NODES}
      />,
    );

    expect(prefetchedTaskIds()).toEqual([
      "call:CheckRamsey:Q2",
      "call:CheckRamsey:Q8",
      "call:CheckT1:Q0",
    ]);
  });
});
