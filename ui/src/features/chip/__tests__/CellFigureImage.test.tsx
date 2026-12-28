import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { deferred } from "@/test/deferred";

import type { CellFigure } from "@/components/canvas/cellFigure";
import { CellFigureImage } from "../CellFigureImage";

const { loadCellThumbnail } = vi.hoisted(() => ({ loadCellThumbnail: vi.fn() }));

vi.mock("@/components/canvas/cellThumbnail", () => ({ loadCellThumbnail }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path }: { path: string }) => <p data-testid="task-figure">{path}</p>,
}));

const thumbnail = (taskId: string, version = "completed"): CellFigure => ({
  kind: "thumbnail",
  key: `${taskId}:${version}`,
  taskId,
});

let answers: { signal: AbortSignal; finish: (blob: Blob) => void; fail: () => void }[] = [];
const revokeObjectURL = vi.fn();

async function finish(index: number) {
  await act(async () => answers[index].finish(new Blob(["webp"])));
}

beforeEach(() => {
  answers = [];
  loadCellThumbnail.mockReset().mockImplementation((_taskId: string, signal: AbortSignal) => {
    const { promise, resolve, reject } = deferred<Blob>();
    answers.push({ signal, finish: resolve, fail: () => reject(new Error("down")) });
    return promise;
  });
  revokeObjectURL.mockReset();
  let created = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:${created++}`);
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(revokeObjectURL);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CellFigureImage", () => {
  it("shows a stored figure without asking for a thumbnail", () => {
    render(<CellFigureImage figure={{ kind: "file", key: "f", path: "/fig/0.png" }} qid="0" />);

    expect(screen.getByTestId("task-figure")).toHaveTextContent("/fig/0.png");
    expect(loadCellThumbnail).not.toHaveBeenCalled();
  });

  it("shows a thumbnail once loaded and revokes its URL on unmount", async () => {
    const { unmount } = render(<CellFigureImage figure={thumbnail("t0")} qid="0" />);
    expect(screen.getByTestId("thumbnail-loading")).toBeInTheDocument();

    await finish(0);
    expect(screen.getByRole("img", { name: "Result for QID 0" })).toHaveAttribute("src", "blob:0");
    expect(revokeObjectURL).not.toHaveBeenCalled();

    unmount();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:0");
  });

  it("aborts the load on unmount and creates no URL for a late answer", async () => {
    const { unmount } = render(<CellFigureImage figure={thumbnail("t0")} qid="0" />);

    unmount();
    await finish(0);

    expect(answers[0].signal.aborted).toBe(true);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("loads again when the result changed, without showing the earlier image", async () => {
    const { rerender } = render(<CellFigureImage figure={thumbnail("t0", "running")} qid="0" />);
    await finish(0);

    // An equal figure of a new render is the same figure.
    rerender(<CellFigureImage figure={thumbnail("t0", "running")} qid="0" />);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(1);

    rerender(<CellFigureImage figure={thumbnail("t0")} qid="0" />);
    expect(loadCellThumbnail).toHaveBeenCalledTimes(2);
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:0");
    expect(screen.queryByRole("img")).toBeNull();

    await finish(1);
    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:1");
  });

  it("never shows a revoked URL when the cell returns to a figure before the next one loaded", async () => {
    const { rerender } = render(<CellFigureImage figure={thumbnail("t0")} qid="0" />);
    await finish(0);

    rerender(<CellFigureImage figure={thumbnail("t1")} qid="0" />);
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:0");
    rerender(<CellFigureImage figure={thumbnail("t0")} qid="0" />);

    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByTestId("thumbnail-loading")).toBeInTheDocument();
    expect(answers[1].signal.aborted).toBe(true);

    await finish(2);
    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:1");
  });

  it("marks a thumbnail that failed to load or to decode", async () => {
    const { rerender } = render(<CellFigureImage figure={thumbnail("t0")} qid="0" />);
    await act(async () => answers[0].fail());
    expect(screen.getByTestId("thumbnail-unavailable")).toBeInTheDocument();

    rerender(<CellFigureImage figure={thumbnail("t1")} qid="1" />);
    await finish(1);
    fireEvent.error(screen.getByRole("img"));
    expect(screen.getByTestId("thumbnail-unavailable")).toBeInTheDocument();
  });
});
