/**
 * Transport-agnostic readers for failed API requests.
 *
 * The helpers inspect an error structurally instead of calling a client library's type
 * guard, so they read Axios errors (`error.response.status`, `error.response.data`) and
 * fetch-style errors (`error.status` with the parsed body in `error.data`, `error.body`, or
 * `error.error`, or the parsed body thrown on its own) alike.
 */

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object";
}

function isStatus(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 100 && value <= 599;
}

/** HTTP status of a failed request, or undefined when it got no response (network errors). */
export function getApiErrorStatus(error: unknown): number | undefined {
  if (!isRecord(error)) return undefined;
  const response = error.response;
  if (isRecord(response) && isStatus(response.status)) return response.status;
  if (isStatus(error.status)) return error.status;
  return undefined;
}

/** Parsed response body of a failed request, or undefined. */
function getApiErrorBody(error: unknown): unknown {
  if (!isRecord(error)) return undefined;
  const response = error.response;
  if (isRecord(response) && "data" in response) return response.data;
  for (const key of ["data", "body", "error"] as const) {
    if (error[key] !== undefined) return error[key];
  }
  // A fetch client may throw the parsed body itself, such as `{ detail: "..." }`.
  if ("detail" in error) return error;
  return undefined;
}

/** Whether a failed request got an HTTP response from the API. */
export function isApiError(error: unknown): boolean {
  return getApiErrorStatus(error) !== undefined;
}

/** The raw FastAPI `detail` of a failed request, or undefined. */
export function getApiErrorDetail(error: unknown): unknown {
  const body = getApiErrorBody(error);
  return isRecord(body) ? body.detail : undefined;
}

/**
 * Whether a request was cancelled rather than failed: an Axios `CanceledError`, or the
 * `AbortError` a fetch request throws when its signal aborts.
 */
export function isApiCancellation(error: unknown): boolean {
  if (!isRecord(error)) return false;
  return error.__CANCEL__ === true || error.code === "ERR_CANCELED" || error.name === "AbortError";
}

/**
 * Extracts a human-readable message from a failed API request.
 *
 * FastAPI returns `{ detail: "..." }` for an `HTTPException` and
 * `{ detail: [{ msg: "...", ... }] }` for 422 validation errors; some endpoints send
 * `{ detail: { message: "...", ... } }` (metric script runs, for example). These shapes
 * are normalized here; otherwise the error's own message or the fallback is used.
 *
 * An unexpected server failure also carries `error_id`, the ID under which the server
 * logged its cause; it is appended so users can quote it when reporting the problem.
 */
export function getApiErrorMessage(error: unknown, fallback: string): string {
  const body = getApiErrorBody(error);
  const detail = isRecord(body) ? body.detail : undefined;

  if (typeof detail === "string" && detail) {
    const errorId = isRecord(body) ? body.error_id : undefined;
    return typeof errorId === "string" && errorId ? `${detail} (Error ID: ${errorId})` : detail;
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => (item as { msg?: unknown } | null)?.msg)
      .filter((msg): msg is string => typeof msg === "string" && msg !== "");
    if (messages.length > 0) return messages.join("; ");
  }

  const message = (detail as { message?: unknown } | null | undefined)?.message;
  if (typeof message === "string" && message) return message;

  if (error instanceof Error && error.message) return error.message;

  return fallback;
}

/**
 * With `responseType: "blob"`, error bodies also arrive as a Blob, so parse the
 * JSON body back into `response.data` before reading its `detail`.
 */
export async function parseBlobErrorBody(error: unknown): Promise<unknown> {
  const response = (error as { response?: { data?: unknown } } | null)?.response;
  if (response?.data instanceof Blob) {
    try {
      response.data = JSON.parse(await response.data.text());
    } catch {
      // Keep the original error when the body is not JSON.
    }
  }
  return error;
}
