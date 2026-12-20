/**
 * Stop waiting when the host cancels the call.
 *
 * The connection's polling helpers (`waitForExecution` and friends) run until
 * the execution finishes or their own timeout passes. A tool that awaits one
 * directly would keep a cancelled turn alive until then: the host cannot end
 * the turn, and the chat refuses the next message because the conversation is
 * still busy. This races the wait against the signal, so the call returns as
 * cancelled at once with this error; the tools also pass the signal to the
 * helper, which stops polling and aborts its read in flight.
 */
export class WaitCancelled extends Error {
  override readonly name = "AbortError";
  constructor(what: string) {
    super(`${what} was cancelled before it finished; the execution itself keeps running in QDash.`);
  }
}

export function withAbort<T>(promise: Promise<T>, signal: AbortSignal | undefined, what: string): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(new WaitCancelled(what));
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new WaitCancelled(what));
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", onAbort));
  });
}

/**
 * A reviewed write whose call was cancelled after approval and before its
 * request went out. Approval and the preflight reads that follow it await the
 * network, so the host may cancel the call in between; the write must then not
 * be sent at all.
 */
export class WriteCancelled extends Error {
  override readonly name = "AbortError";
  constructor(what: string) {
    super(`${what} was cancelled before it was sent; nothing was written to QDash.`);
  }
}

/** Refuse to send a write once the call is cancelled; call it right before the write. */
export function throwIfWriteCancelled(signal: AbortSignal | undefined, what: string): void {
  if (signal?.aborted) throw new WriteCancelled(what);
}
