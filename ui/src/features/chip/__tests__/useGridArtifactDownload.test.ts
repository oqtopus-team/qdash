// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { ChipTaskRows } from "@/lib/utils/chipTaskRow";
import type { Task, TaskResultSummary } from "@/schemas";

import { hasDownloadableArtifacts, useGridArtifactDownload } from "../useGridArtifactDownload";

const { downloadFiguresAsZip, getTaskResult, saveBlob } = vi.hoisted(() => ({
  getTaskResult: vi.fn(),
  downloadFiguresAsZip: vi.fn(),
  saveBlob: vi.fn(),
}));

vi.mock("@/client/task-result/task-result", () => ({ downloadFiguresAsZip }));
vi.mock("@/client/task/task", () => ({ getTaskResult }));
vi.mock("@/lib/utils/download", () => ({ saveBlob }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: vi.fn() }) }));

const tasksById: Record<string, Task> = {
  "0": {
    name: "CheckRabi",
    figure_path: ["/fig/a.png"],
    json_figure_path: [],
    raw_data_path: ["/raw/CheckRabi_0_raw_0.nc", "/raw/CheckRabi_0_raw_1.h5"],
  },
  "1": {
    name: "CheckRabi",
    figure_path: [],
    json_figure_path: [],
    raw_data_path: ["/raw/CheckRabi_1_raw_0.json", "/raw/CheckRabi_1_raw_1.NPZ"],
  },
};

afterEach(() => {
  cleanup();
  downloadFiguresAsZip.mockReset();
  getTaskResult.mockReset();
  saveBlob.mockReset();
});

describe("useGridArtifactDownload", () => {
  it("counts and downloads raw data in every format, not only NetCDF", async () => {
    downloadFiguresAsZip.mockResolvedValueOnce({ data: new Blob(["zip"]) });
    const { result } = renderHook(() =>
      useGridArtifactDownload({
        tasksById,
        downloadableIds: ["0", "1"],
        zipFilename: "rabi.zip",
      }),
    );

    act(() => result.current.start());
    expect(result.current.counts).toEqual({ figureImages: 1, jsonFigures: 0, rawData: 4 });

    await act(() => result.current.download());

    expect(downloadFiguresAsZip).toHaveBeenCalledWith(
      {
        paths: [
          "/raw/CheckRabi_0_raw_0.nc",
          "/raw/CheckRabi_0_raw_1.h5",
          "/raw/CheckRabi_1_raw_0.json",
          "/raw/CheckRabi_1_raw_1.NPZ",
        ],
        filename: "rabi.zip",
      },
      { responseType: "blob" },
    );
    expect(saveBlob).toHaveBeenCalledWith(expect.any(Blob), "rabi.zip");
  });
});

/** Summaries of `count` qubits, whose results are named t0, t1, and so on. */
function summaries(count: number): Record<string, TaskResultSummary> {
  return Object.fromEntries(
    Array.from({ length: count }, (_, qid) => [
      String(qid),
      { task_id: `t${qid}`, name: "CheckRabi", status: "completed", figure_count: 1 },
    ]),
  );
}

const fullResult = (taskId: string) => ({
  data: {
    task_id: taskId,
    status: "completed",
    figure_path: [`/fig/${taskId}.png`],
    json_figure_path: [],
    raw_data_path: [`/raw/${taskId}.nc`],
  },
});

function renderDownload(rows: ChipTaskRows) {
  const ids = Object.keys(rows);
  return renderHook(
    ({ tasksById }) =>
      useGridArtifactDownload({ tasksById, downloadableIds: ids, zipFilename: "rabi.zip" }),
    { initialProps: { tasksById: rows } },
  );
}

describe("useGridArtifactDownload with summaries", () => {
  it("loads the paths of the selected results only, once the dialog opens", async () => {
    getTaskResult.mockImplementation(async (taskId: string) => fullResult(taskId));
    downloadFiguresAsZip.mockResolvedValueOnce({ data: new Blob(["zip"]) });
    const { result } = renderDownload(summaries(3));

    act(() => result.current.start());
    act(() => result.current.toggle("1"));
    expect(getTaskResult).not.toHaveBeenCalled();

    act(() => result.current.openConfirm());
    expect(result.current.pendingCount).toBe(2);
    await waitFor(() => expect(result.current.pendingCount).toBe(0));
    expect(getTaskResult.mock.calls.map(([taskId]) => taskId)).toEqual(["t0", "t2"]);
    expect(result.current.counts).toEqual({ figureImages: 2, jsonFigures: 0, rawData: 2 });

    await act(() => result.current.download());

    expect(downloadFiguresAsZip).toHaveBeenCalledExactlyOnceWith(
      { paths: ["/raw/t0.nc", "/raw/t2.nc"], filename: "rabi.zip" },
      { responseType: "blob" },
    );
    expect(result.current.isConfirmOpen).toBe(false);
  });

  it("looks up a large selection a few results at a time and stops when the dialog closes", () => {
    getTaskResult.mockReturnValue(new Promise(() => undefined));
    const { result } = renderDownload(summaries(144));
    act(() => result.current.start());
    act(() => result.current.openConfirm());

    expect(getTaskResult).toHaveBeenCalledTimes(4);
    const signals = getTaskResult.mock.calls.map(([, , signal]) => signal as AbortSignal);
    act(() => result.current.closeConfirm());

    expect(signals.every((signal) => signal.aborted)).toBe(true);
    expect(getTaskResult).toHaveBeenCalledTimes(4);
  });

  it("does not download while files are still being looked up", async () => {
    getTaskResult.mockReturnValue(new Promise(() => undefined));
    const { result } = renderDownload({ ...tasksById, ...summaries(1) });
    act(() => result.current.start());
    act(() => result.current.openConfirm());

    await act(() => result.current.download());

    expect(downloadFiguresAsZip).not.toHaveBeenCalled();
  });

  it("reports results that failed to load and asks only for them again", async () => {
    getTaskResult.mockImplementation(async (taskId: string) => {
      if (taskId === "t1") throw new Error("down");
      return fullResult(taskId);
    });
    const { result } = renderDownload(summaries(2));
    act(() => result.current.start());
    act(() => result.current.openConfirm());
    await waitFor(() => expect(result.current.failedCount).toBe(1));
    expect(result.current.pendingCount).toBe(0);
    expect(result.current.counts.rawData).toBe(1);

    getTaskResult.mockReset().mockImplementation(async (taskId: string) => fullResult(taskId));
    act(() => result.current.refreshFiles());
    await waitFor(() => expect(result.current.counts.rawData).toBe(2));

    expect(result.current.failedCount).toBe(0);
    expect(getTaskResult.mock.calls.map(([taskId]) => taskId)).toEqual(["t1"]);
  });

  it("looks up a running task again when the dialog reopens, and an ended one only once", async () => {
    const running = {
      task_id: "t1",
      status: "running",
      figure_path: [],
      json_figure_path: [],
      raw_data_path: [] as string[],
    };
    getTaskResult.mockImplementation(async (taskId: string) =>
      taskId === "t1" ? { data: running } : fullResult(taskId),
    );
    const rows = summaries(2);
    // Raw data is written before the summary of the running task changes.
    const { result } = renderDownload({
      ...rows,
      "1": { ...rows["1"], status: "running", figure_count: 0 },
    });
    act(() => result.current.start());
    act(() => result.current.openConfirm());
    await waitFor(() => expect(result.current.pendingCount).toBe(0));
    expect(result.current.counts.rawData).toBe(1);
    act(() => result.current.closeConfirm());

    running.raw_data_path = ["/raw/t1.nc"];
    act(() => result.current.openConfirm());
    // The earlier answer is not offered for download meanwhile.
    expect(result.current.pendingCount).toBe(1);
    await waitFor(() => expect(result.current.pendingCount).toBe(0));

    expect(result.current.failedCount).toBe(0);
    expect(getTaskResult.mock.calls.map(([taskId]) => taskId)).toEqual(["t0", "t1", "t1"]);
    downloadFiguresAsZip.mockResolvedValueOnce({ data: new Blob(["zip"]) });
    await act(() => result.current.download());
    expect(downloadFiguresAsZip).toHaveBeenCalledExactlyOnceWith(
      { paths: ["/raw/t0.nc", "/raw/t1.nc"], filename: "rabi.zip" },
      { responseType: "blob" },
    );
  });

  it("looks up the files again when a refresh replaced the result", async () => {
    getTaskResult.mockImplementation(async (taskId: string) => fullResult(taskId));
    const { result, rerender } = renderDownload(summaries(1));
    act(() => result.current.start());
    act(() => result.current.openConfirm());
    await waitFor(() => expect(result.current.pendingCount).toBe(0));

    rerender({ tasksById: { "0": { ...summaries(1)["0"], task_id: "t0-rerun" } } });
    expect(result.current.pendingCount).toBe(1);
    await waitFor(() => expect(result.current.pendingCount).toBe(0));

    expect(getTaskResult).toHaveBeenLastCalledWith("t0-rerun", undefined, expect.any(AbortSignal));
  });
});

describe("hasDownloadableArtifacts", () => {
  it.each([
    ["no result", null, false],
    ["a summary with a figure", { task_id: "t", figure_count: 1 }, true],
    // Its raw data is not part of the summary.
    ["a summary without a figure", { task_id: "t", figure_count: 0 }, true],
    ["the summary of a target without a result", { task_id: null, figure_count: 0 }, false],
    ["a full task with raw data only", { task_id: "t", raw_data_path: ["/raw/a.nc"] }, true],
    ["a full task without files", { task_id: "t", figure_path: [], raw_data_path: null }, false],
  ])("answers for %s", (_label, row, expected) => {
    expect(hasDownloadableArtifacts(row)).toBe(expected);
  });
});
