/** Runs a request once a slot is free; it rejects as soon as `signal` aborts. */
export type RequestQueue = <T>(
  request: (signal: AbortSignal) => Promise<T>,
  signal: AbortSignal,
) => Promise<T>;

/**
 * A first-in, first-out queue that runs at most `maxConcurrent` requests at a time. Aborting a
 * waiting request drops it, and aborting a running one frees its slot
 * without waiting for its answer.
 */
export function createRequestQueue(maxConcurrent: number): RequestQueue {
  let running = 0;
  // Insertion order is the queue order.
  const waiting = new Set<() => void>();

  const startNext = () => {
    for (const start of waiting) {
      if (running >= maxConcurrent) return;
      waiting.delete(start);
      start();
    }
  };

  return (request, signal) =>
    new Promise((resolve, reject) => {
      if (signal.aborted) {
        reject(signal.reason);
        return;
      }
      let started = false;
      const settle = (finish: () => void) => {
        signal.removeEventListener("abort", onAbort);
        if (started) running -= 1;
        else waiting.delete(start);
        finish();
        // Later, so when many requests are aborted together, freeing the slot of one does not
        // send the next, which is about to be aborted as well.
        queueMicrotask(startNext);
      };
      const onAbort = () => settle(() => reject(signal.reason));
      const start = () => {
        started = true;
        running += 1;
        request(signal).then(
          (value) => {
            if (!signal.aborted) settle(() => resolve(value));
          },
          (error: unknown) => {
            if (!signal.aborted) settle(() => reject(error));
          },
        );
      };
      signal.addEventListener("abort", onAbort, { once: true });
      waiting.add(start);
      startNext();
    });
}
