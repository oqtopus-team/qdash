/**
 * A failed API request carrying an HTTP response, shaped like the error the HTTP client
 * rejects with. Tests throw it from a fake adapter or a mocked query so the shared readers in
 * `@/lib/utils/apiError` see a status and a body, without tying the test to a client library.
 */
export function createApiError(
  status: number,
  data: unknown = {},
  message = `Request failed with status code ${status}`,
): Error & { response: { status: number; data: unknown; headers: Record<string, string> } } {
  return Object.assign(new Error(message), { response: { status, data, headers: {} } });
}
