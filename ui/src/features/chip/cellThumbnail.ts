import { getTaskResultFigure } from "@/client/task-result/task-result";
import { createRequestQueue } from "@/features/chip/requestQueue";
import { getApiErrorStatus } from "@/lib/utils/apiError";

/**
 * Below the six connections a browser opens to an HTTP/1.1 host, so a chip full of thumbnails
 * leaves room for the result being inspected.
 */
export const MAX_CONCURRENT_THUMBNAILS = 4;

/** Blob requests have no timeout of their own, and one that hangs would hold its slot. */
const THUMBNAIL_TIMEOUT_MS = 15_000;

/** Delays before each repeated request of a thumbnail that failed, such as during an API restart. */
export const THUMBNAIL_RETRY_DELAYS_MS: readonly number[] = [1000, 3000];

const enqueue = createRequestQueue(MAX_CONCURRENT_THUMBNAILS);

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Load the thumbnail of a task result's first figure, or its larger preview for a cell too big
 * for a thumbnail. All chip cells share one queue. It rejects when `signal` aborts, when the API
 * has no such figure, or once the retries are used up.
 */
export async function loadCellThumbnail(
  taskId: string,
  signal: AbortSignal,
  variant: "thumbnail" | "preview" = "thumbnail",
): Promise<Blob> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      const response = await enqueue(
        (requestSignal) =>
          getTaskResultFigure(
            taskId,
            0,
            { variant },
            { timeout: THUMBNAIL_TIMEOUT_MS },
            requestSignal,
          ),
        signal,
      );
      return response.data;
    } catch (error) {
      const delay = THUMBNAIL_RETRY_DELAYS_MS[attempt];
      if (signal.aborted || delay === undefined || getApiErrorStatus(error) === 404) throw error;
      await wait(delay, signal);
    }
  }
}
