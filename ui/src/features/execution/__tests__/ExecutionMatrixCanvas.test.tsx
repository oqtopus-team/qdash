import { act, cleanup, render } from "@testing-library/react";
import { ReactFlowProvider, useStoreApi } from "@xyflow/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  ExecutionMatrixCanvas,
  inViewportSlots,
  resolveSelectedSlot,
} from "@/features/execution/ExecutionMatrixCanvas";
import { buildQubitMatrix } from "@/features/execution/executionQubitMatrix";
import { FlowViewportBridge, VIEWPORT_SETTLE_MS } from "@/features/execution/flowViewport";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import type { FigureSnapshot } from "@/lib/browse/figureRenditionCache";
import type { ExecutionGraphTask } from "@/schemas";
import { figureImages, installFigureImageStub } from "@/test/chipCanvas";

const NODE_ID = "call:CheckT1";
const SCOPE = "project-a:session";
/** happy-dom's window. */
const WINDOW = { width: 1024, height: 768 };
/** A card of 192 CSS pixels drawn unzoomed at the top left of the window. */
const CARD_RECT = { left: 0, top: 0, width: 192, height: 192 };

/** One CheckT1 task per qubit, Q0 upwards; `statusOf` picks each one's status. */
function tasksOf(count: number, statusOf: (qid: number) => string = () => "completed") {
  return Array.from({ length: count }, (_, qid): ExecutionGraphTask => ({
    task_id: `${NODE_ID}:Q${qid}`,
    node_id: NODE_ID,
    name: "CheckT1",
    qid: String(qid),
    status: statusOf(qid),
    upstream_id: null,
    warning_count: 0,
    elapsed_time: "0:00:12",
  }));
}

/** The matrix of `tasks` and the card's cells on the one node. */
function matrixOf(tasks: readonly ExecutionGraphTask[]) {
  const matrix = buildQubitMatrix(tasks);
  const cells = matrix?.byNode.get(NODE_ID);
  if (!matrix || !cells) throw new Error("No targets in the fixtures");
  return { matrix, cells };
}

/** What the card drew since the last `clearRect`: the images and the text. */
const drawn = { images: [] as string[], texts: [] as string[] };

function stubCanvasContext() {
  const context: Record<string | symbol, unknown> = {
    clearRect: () => {
      drawn.images = [];
      drawn.texts = [];
    },
    drawImage: (image: { src: string }) => drawn.images.push(image.src),
    fillText: (text: string) => drawn.texts.push(text),
    measureText: (text: string) => ({ width: text.length * 5 }),
  };
  const proxy = new Proxy(context, {
    get(target, prop) {
      if (!(prop in target)) target[prop] = vi.fn();
      return target[prop];
    },
    set(target, prop, value) {
      target[prop] = value;
      return true;
    },
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => proxy as never);
}

/** Place every canvas at `rect` on screen; happy-dom lays nothing out and reports zero sizes. */
function placeCanvasAt(rect: typeof CARD_RECT) {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
    ...rect,
    right: rect.left + rect.width,
    bottom: rect.top + rect.height,
    x: rect.left,
    y: rect.top,
    toJSON: () => rect,
  });
}

const snapshots = new Map<string, FigureSnapshot>();
// `getSnapshot` must return the same object while nothing changed.
const LOADING: FigureSnapshot = { status: "loading" };
const unsubscribe = vi.fn();
let restoreImages: () => void;

beforeEach(() => {
  snapshots.clear();
  unsubscribe.mockClear();
  restoreImages = installFigureImageStub();
  stubCanvasContext();
  vi.spyOn(figurePreviewCache, "getSnapshot").mockImplementation(
    (_scope, request) => snapshots.get(request.taskId) ?? LOADING,
  );
  vi.spyOn(figurePreviewCache, "subscribe").mockImplementation(() => unsubscribe);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  restoreImages();
});

/** The requests the card subscribed to, by task. */
const subscribedTaskIds = () =>
  vi.mocked(figurePreviewCache.subscribe).mock.calls.map(([, request]) => request.taskId);

type Keep = ((qid: string) => boolean) | null;

/** The card of `tasks`, filtered by `keep`. */
function cardOf(tasks: readonly ExecutionGraphTask[], keep: Keep, figureScopeKey: string | null) {
  const { matrix, cells } = matrixOf(tasks);
  return (
    <ExecutionMatrixCanvas
      qids={matrix.qids}
      cells={cells}
      visibility={keep ? matrix.qids.map(keep) : null}
      hoveredQid={null}
      selectedQid={null}
      selectedTaskId={null}
      figureScopeKey={figureScopeKey}
      label="CheckT1 qubit matrix"
      onHover={vi.fn()}
      onSelect={vi.fn()}
    />
  );
}

/** The card outside any flow; `rerenderWith` rebuilds the matrix as a poll does. */
function renderCard(
  tasks: readonly ExecutionGraphTask[],
  keep: Keep,
  figureScopeKey: string | null = SCOPE,
) {
  const view = render(cardOf(tasks, keep, figureScopeKey));
  return {
    ...view,
    rerenderWith: (nextKeep: Keep, nextTasks = tasks) =>
      view.rerender(cardOf(nextTasks, nextKeep, figureScopeKey)),
  };
}

/** The card inside a React Flow whose zoom `zoomTo` changes, then lets settle. */
function renderCardInFlow(tasks: readonly ExecutionGraphTask[], keep: Keep) {
  vi.useFakeTimers();
  let store: ReturnType<typeof useStoreApi> | null = null;
  const CaptureStore = () => {
    store = useStoreApi();
    return null;
  };
  render(
    <ReactFlowProvider>
      <CaptureStore />
      <FlowViewportBridge>{cardOf(tasks, keep, SCOPE)}</FlowViewportBridge>
    </ReactFlowProvider>,
  );
  return {
    setZoom: (zoom: number) => act(() => store!.setState({ transform: [0, 0, zoom] })),
    settle: () => act(() => vi.advanceTimersByTime(VIEWPORT_SETTLE_MS)),
    zoomTo(zoom: number) {
      this.setZoom(zoom);
      this.settle();
    },
  };
}

describe("ExecutionMatrixCanvas thumbnails", () => {
  it.each([64, 100, 1024])("asks for no figure on an unfiltered %i qubit card", (count) => {
    renderCard(tasksOf(count), null);

    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();
    expect(figurePreviewCache.getSnapshot).not.toHaveBeenCalled();
    expect(drawn.images).toEqual([]);
  });

  it("loads thumbnails for a 6 by 6 grid at 1x zoom", () => {
    renderCard(tasksOf(64), (qid) => Number(qid) < 36);

    expect(subscribedTaskIds()).toHaveLength(36);
  });

  it("loads a thumbnail for every cell of a 5 by 5 grid", () => {
    renderCard(tasksOf(64), (qid) => Number(qid) < 25);

    expect(subscribedTaskIds()).toHaveLength(25);
  });

  it("loads the thumbnail of every started cell in a 4 by 4 grid", () => {
    const tasks = tasksOf(64, (qid) =>
      qid === 3 ? "pending" : qid === 4 ? "scheduled" : "completed",
    );
    renderCard(tasks, (qid) => Number(qid) < 16);

    expect(subscribedTaskIds()).toEqual(
      [0, 1, 2, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15].map((qid) => `${NODE_ID}:Q${qid}`),
    );
    expect(figurePreviewCache.subscribe).toHaveBeenCalledWith(
      SCOPE,
      {
        taskId: `${NODE_ID}:Q0`,
        version: "completed:0:00:12",
        figureIndex: 0,
        variant: "thumbnail",
      },
      expect.any(Function),
    );
  });

  it("draws a decoded thumbnail under the qubit's name, and the plain cell until then", () => {
    const { cells } = matrixOf(tasksOf(64));
    snapshots.set(cells[5]!.taskId, { status: "ready", url: "blob:thumb-5" });
    snapshots.set(cells[6]!.taskId, { status: "missing" });
    renderCard(tasksOf(64), (qid) => Number(qid) < 16);

    // The image decodes first; the cell keeps its plain square meanwhile.
    expect(figureImages().map(({ src }) => src)).toEqual(["blob:thumb-5"]);
    expect(drawn.images).toEqual([]);
    expect(drawn.texts).toContain("Q5");

    act(() => figureImages()[0].load(400, 300));

    expect(drawn.images).toEqual(["blob:thumb-5"]);
    expect(drawn.texts).toContain("Q5");
    expect(drawn.texts).toContain("Q6");
    expect(drawn.texts).toHaveLength(16);
  });

  it("keeps its subscriptions across a poll that rebuilds the same cells", () => {
    const keep: Keep = (qid) => ["0", "1", "8", "9"].includes(qid);
    const { rerenderWith } = renderCard(tasksOf(64), keep);
    expect(subscribedTaskIds()).toHaveLength(4);

    rerenderWith(keep);
    expect(unsubscribe).not.toHaveBeenCalled();
    expect(subscribedTaskIds()).toHaveLength(4);

    // Q9 ends, so its figure may have changed: that one subscription alone is renewed.
    rerenderWith(
      keep,
      tasksOf(64, (qid) => (qid === 9 ? "failed" : "completed")),
    );
    expect(unsubscribe).toHaveBeenCalledTimes(1);
    expect(subscribedTaskIds()).toEqual([
      `${NODE_ID}:Q0`,
      `${NODE_ID}:Q1`,
      `${NODE_ID}:Q8`,
      `${NODE_ID}:Q9`,
      `${NODE_ID}:Q9`,
    ]);
  });

  it("drops its subscriptions when the filter widens past the thumbnail size", () => {
    const { rerenderWith } = renderCard(tasksOf(64), (qid) => ["0", "1", "8", "9"].includes(qid));
    expect(subscribedTaskIds()).toHaveLength(4);

    rerenderWith(null);

    expect(unsubscribe).toHaveBeenCalledTimes(4);
    expect(subscribedTaskIds()).toHaveLength(4);
  });

  it("asks for nothing without a figure scope", () => {
    renderCard(tasksOf(64), (qid) => ["0", "1", "8", "9"].includes(qid), null);

    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();
    expect(figurePreviewCache.getSnapshot).not.toHaveBeenCalled();
  });

  it("asks for nothing while the card is outside the window", () => {
    placeCanvasAt({ ...CARD_RECT, left: 3000 });
    renderCard(tasksOf(64), (qid) => Number(qid) < 16);

    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();
  });

  it("asks only for the columns inside the window", () => {
    // Two 48 pixel columns fit before the window's right edge, plus the margin.
    placeCanvasAt({ ...CARD_RECT, left: WINDOW.width - 60 });
    renderCard(tasksOf(64), (qid) => Number(qid) < 16);

    expect(subscribedTaskIds()).toEqual(
      [0, 1, 4, 5, 8, 9, 12, 13].map((qid) => `${NODE_ID}:Q${qid}`),
    );
  });
});

describe("ExecutionMatrixCanvas zoom", () => {
  it("shows the thumbnails of a 64 qubit card from 1.1x, once the zoom settles", () => {
    const flow = renderCardInFlow(tasksOf(64), null);
    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();

    flow.zoomTo(1.05);
    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();

    flow.setZoom(1.1);
    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();
    flow.settle();
    expect(subscribedTaskIds()).toHaveLength(64);

    flow.zoomTo(1);
    expect(unsubscribe).toHaveBeenCalledTimes(64);
  });

  it("shows the thumbnails of a 100 qubit card from 1.4x", () => {
    const flow = renderCardInFlow(tasksOf(100), null);

    flow.zoomTo(1.3);
    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();

    flow.zoomTo(1.4);
    expect(subscribedTaskIds()).toHaveLength(100);
  });

  it("shows capped on-screen thumbnails on an unfiltered 1024 qubit card at deep zoom", () => {
    const flow = renderCardInFlow(tasksOf(1024), null);

    flow.zoomTo(4);
    expect(figurePreviewCache.subscribe).not.toHaveBeenCalled();

    flow.zoomTo(5);
    expect(subscribedTaskIds()).toHaveLength(120);
  });
});

describe("inViewportSlots", () => {
  it("counts every slot of a card inside the window", () => {
    expect(inViewportSlots(CARD_RECT, 4, 16, WINDOW)).toEqual([...Array(16).keys()]);
  });

  it("stops at the last filled slot", () => {
    expect(inViewportSlots(CARD_RECT, 4, 14, WINDOW)).toEqual([...Array(14).keys()]);
  });

  it("keeps the columns and rows that reach into the window or its margin", () => {
    // Columns 0 and 1 start before the right edge plus the 16 pixel margin; 2 and 3 do not.
    expect(inViewportSlots({ ...CARD_RECT, left: WINDOW.width - 60 }, 4, 16, WINDOW)).toEqual([
      0, 1, 4, 5, 8, 9, 12, 13,
    ]);
    // Rows 2 and 3 end past the top edge minus the margin; rows 0 and 1 have scrolled off.
    expect(inViewportSlots({ ...CARD_RECT, top: -150 }, 4, 16, WINDOW)).toEqual([
      8, 9, 10, 11, 12, 13, 14, 15,
    ]);
  });

  it("has no slot for a card outside the window", () => {
    expect(inViewportSlots({ ...CARD_RECT, left: 3000 }, 4, 16, WINDOW)).toEqual([]);
    expect(inViewportSlots({ ...CARD_RECT, top: -300 }, 4, 16, WINDOW)).toEqual([]);
  });

  it("counts up to 120 slots of a card that has no layout", () => {
    expect(inViewportSlots({ left: 0, top: 0, width: 0, height: 0 }, 4, 16, WINDOW)).toHaveLength(
      16,
    );
    expect(
      inViewportSlots({ left: 0, top: 0, width: 0, height: 0 }, 32, 1024, WINDOW),
    ).toHaveLength(120);
  });
});

describe("resolveSelectedSlot", () => {
  it("prefers an exact match when both coupling directions exist, and falls back otherwise", () => {
    const both = ["0-1", "1-0", "1-2"];
    expect(resolveSelectedSlot([0, 1, 2], both, "0-1")).toBe(0);
    expect(resolveSelectedSlot([0, 1, 2], both, "1-0")).toBe(1);

    const reversedOnly = ["1-0", "1-2"];
    expect(resolveSelectedSlot([0, 1], reversedOnly, "0-1")).toBe(0);
    expect(resolveSelectedSlot([0, 1], reversedOnly, "2-3")).toBe(-1);
  });
});
