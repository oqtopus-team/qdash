import { describe, expect, it, vi } from "vite-plus/test";

import { deferred } from "@/test/deferred";

import { createRequestQueue } from "../requestQueue";

/** A request that stays open until its `finish` or `fail` is called. */
function openRequest() {
  const { promise, resolve, reject } = deferred<string>();
  return { run: vi.fn(() => promise), finish: resolve, fail: reject };
}

const NEVER = new AbortController().signal;

describe("createRequestQueue", () => {
  it("runs requests in order, never more than the limit at a time", async () => {
    const enqueue = createRequestQueue(2);
    const requests = Array.from({ length: 4 }, openRequest);
    const answers = requests.map((request) => enqueue(request.run, NEVER));
    const started = () => requests.map((request) => request.run.mock.calls.length);
    expect(started()).toEqual([1, 1, 0, 0]);

    requests[1].finish("b");
    await expect(answers[1]).resolves.toBe("b");
    expect(started()).toEqual([1, 1, 1, 0]);

    // A failure frees its slot too.
    requests[0].fail(new Error("down"));
    await expect(answers[0]).rejects.toThrow("down");
    expect(started()).toEqual([1, 1, 1, 1]);
  });

  it("drops an aborted request while it waits", async () => {
    const enqueue = createRequestQueue(1);
    const [first, dropped, last] = Array.from({ length: 3 }, openRequest);
    const controller = new AbortController();
    const firstAnswer = enqueue(first.run, NEVER);
    const droppedAnswer = enqueue(dropped.run, controller.signal);
    void enqueue(last.run, NEVER);

    controller.abort();
    await expect(droppedAnswer).rejects.toThrow();
    first.finish("a");
    await firstAnswer;
    await Promise.resolve();

    expect(dropped.run).not.toHaveBeenCalled();
    expect(last.run).toHaveBeenCalledOnce();
  });

  it("sends none of the waiting requests when all are aborted one by one", async () => {
    const enqueue = createRequestQueue(2);
    const requests = Array.from({ length: 6 }, () => ({
      ...openRequest(),
      controller: new AbortController(),
    }));
    const answers = requests.map(({ run, controller }) => enqueue(run, controller.signal));

    requests.forEach(({ controller }) => controller.abort());
    await Promise.allSettled(answers);

    expect(requests.map(({ run }) => run.mock.calls.length)).toEqual([1, 1, 0, 0, 0, 0]);
  });

  it("frees the slot of an aborted request without its answer, and only once", async () => {
    const enqueue = createRequestQueue(1);
    const [aborted, second, third] = Array.from({ length: 3 }, openRequest);
    const controller = new AbortController();
    const abortedAnswer = enqueue(aborted.run, controller.signal);
    void enqueue(second.run, NEVER);
    void enqueue(third.run, NEVER);

    controller.abort();
    await expect(abortedAnswer).rejects.toThrow();
    expect(second.run).toHaveBeenCalledOnce();

    aborted.finish("late");
    await Promise.resolve();
    expect(third.run).not.toHaveBeenCalled();
  });

  it("rejects a request that is already aborted", async () => {
    const request = openRequest();
    await expect(createRequestQueue(1)(request.run, AbortSignal.abort())).rejects.toThrow();
    expect(request.run).not.toHaveBeenCalled();
  });
});
