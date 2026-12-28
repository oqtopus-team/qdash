import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  loadCellThumbnail,
  MAX_CONCURRENT_THUMBNAILS,
  THUMBNAIL_RETRY_DELAYS_MS,
} from "../cellThumbnail";

const { getTaskResultFigure } = vi.hoisted(() => ({ getTaskResultFigure: vi.fn() }));

vi.mock("@/client/task-result/task-result", () => ({ getTaskResultFigure }));

const blob = new Blob(["webp"]);
const unavailable = { response: { status: 503 } };

beforeEach(() => {
  vi.useFakeTimers();
  getTaskResultFigure.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("loadCellThumbnail", () => {
  it("asks for the thumbnail of the first figure with a timeout", async () => {
    getTaskResultFigure.mockResolvedValue({ data: blob });

    await expect(loadCellThumbnail("t1", new AbortController().signal)).resolves.toBe(blob);

    expect(getTaskResultFigure).toHaveBeenCalledExactlyOnceWith(
      "t1",
      0,
      { variant: "thumbnail" },
      { timeout: expect.any(Number) },
      expect.any(AbortSignal),
    );
  });

  it("asks for the preview through the same queue as the thumbnails", async () => {
    getTaskResultFigure.mockReturnValue(new Promise(() => undefined));
    const controller = new AbortController();
    const loads = [
      loadCellThumbnail("t0", controller.signal, "preview"),
      ...Array.from({ length: MAX_CONCURRENT_THUMBNAILS }, (_, qid) =>
        loadCellThumbnail(`t${qid}`, controller.signal),
      ),
    ];

    expect(getTaskResultFigure).toHaveBeenCalledTimes(MAX_CONCURRENT_THUMBNAILS);
    expect(getTaskResultFigure.mock.calls[0][2]).toEqual({ variant: "preview" });
    controller.abort();
    await Promise.allSettled(loads);
  });

  it("asks for a 144-qubit chip a few thumbnails at a time and stops when aborted", async () => {
    getTaskResultFigure.mockReturnValue(new Promise(() => undefined));
    const controller = new AbortController();
    const loads = Array.from({ length: 144 }, (_, qid) =>
      loadCellThumbnail(`t${qid}`, controller.signal),
    );
    expect(getTaskResultFigure).toHaveBeenCalledTimes(MAX_CONCURRENT_THUMBNAILS);

    controller.abort();
    const outcomes = await Promise.allSettled(loads);

    expect(outcomes.every(({ status }) => status === "rejected")).toBe(true);
    expect(getTaskResultFigure).toHaveBeenCalledTimes(MAX_CONCURRENT_THUMBNAILS);
  });

  it("asks again after a transient failure", async () => {
    getTaskResultFigure.mockRejectedValueOnce(unavailable).mockResolvedValueOnce({ data: blob });
    const load = loadCellThumbnail("t1", new AbortController().signal);

    await vi.advanceTimersByTimeAsync(THUMBNAIL_RETRY_DELAYS_MS[0]);

    await expect(load).resolves.toBe(blob);
    expect(getTaskResultFigure).toHaveBeenCalledTimes(2);
  });

  it("gives up once the retries are used up", async () => {
    getTaskResultFigure.mockRejectedValue(unavailable);
    const outcome = loadCellThumbnail("t1", new AbortController().signal).catch(
      (error: unknown) => error,
    );

    await vi.runAllTimersAsync();

    expect(await outcome).toBe(unavailable);
    expect(getTaskResultFigure).toHaveBeenCalledTimes(THUMBNAIL_RETRY_DELAYS_MS.length + 1);
  });

  it("does not ask again for a missing figure or after an abort", async () => {
    const missing = { response: { status: 404 } };
    getTaskResultFigure.mockRejectedValueOnce(missing);
    await expect(loadCellThumbnail("t1", new AbortController().signal)).rejects.toBe(missing);

    getTaskResultFigure.mockRejectedValueOnce(unavailable);
    const controller = new AbortController();
    const outcome = loadCellThumbnail("t2", controller.signal).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(1);
    controller.abort();

    expect(await outcome).toBe(controller.signal.reason);
    expect(vi.getTimerCount()).toBe(0);
    expect(getTaskResultFigure).toHaveBeenCalledTimes(2);
  });
});
