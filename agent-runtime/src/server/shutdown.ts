/**
 * Graceful shutdown of the runtime's HTTP server on SIGTERM or SIGINT.
 *
 * The server reports itself draining on `/health` and refuses new work with
 * 503, then waits for every store hold to be released and every running
 * `/evaluate`, remote MCP request, and store read (a context read or a handoff,
 * which may wait on the model) to answer. It keeps listening meanwhile:
 * a remote MCP call waiting on its user's approval gets that answer in a POST
 * of its own, possibly on a new connection, which the endpoint still admits
 * while draining. Only once the work is done, or the grace period is over,
 * does it stop listening and end the connections. A chat turn, a fork, a deletion, or a stop
 * releases its hold once it has closed its SQLite store; an evaluation holds no
 * store, so it is counted on its own. Turns are left to finish rather than
 * aborted, so a turn the user is waiting for is not reported as stopped by a
 * restart. When the work does not drain within the grace period the process
 * exits anyway; the durable stores recover an interrupted turn on the next
 * start, as after a crash. A second signal, or a drain that hangs, can never
 * keep the process alive past the force-exit deadline.
 */

export const DEFAULT_SHUTDOWN_GRACE_MS = 10_000;
const POLL_MS = 100;
// Extra time after the grace period before the process is forced down.
const FORCE_EXIT_MARGIN_MS = 2_000;

export interface ShutdownTarget {
  /** Stop accepting new connections; called once the drain is over. */
  close(): void;
  /** End the connections still open, such as idle keep-alives and streams. */
  closeAllConnections(): void;
}

export interface ShutdownOptions {
  server: ShutdownTarget;
  /** The holds of the stores in use; empty once every store is closed. */
  holds: { readonly size: number };
  /**
   * The stores being read without a hold, such as a handoff waiting for its brief; empty once
   * every read has closed its store.
   */
  readers?: { readonly size: number };
  /** The requests running without a store hold; `evaluating` is 0 once they have answered. */
  load?: { readonly evaluating: number };
  /**
   * The remote MCP endpoint; `active` is 0 once its requests have answered. `drain` stops it
   * starting new work while its running calls may still hear from their clients, and `close`
   * ends its sessions before the process exits.
   */
  remote?: { readonly active: number; drain?(): void; close?(): Promise<void> };
  /**
   * Releases process-wide resources once the server has stopped, such as the model
   * runtime, whose `dispose()` waits for credential writes in progress. A failure is
   * logged and does not stop the exit.
   */
  dispose?(): Promise<void>;
  graceMs: number;
  exit(code: number): void;
  log?(message: string): void;
  pollMs?: number;
  /** Arms a timer that runs even if the drain hangs; it must not keep the process alive. */
  setForceTimer?(callback: () => void, ms: number): void;
}

export interface GracefulShutdown {
  /** Whether a shutdown has started, so `/health` can report the server as draining. */
  readonly draining: boolean;
  /** Drain and exit; later calls return the first call's promise. */
  shutdown(signal: string): Promise<void>;
}

function unrefTimer(callback: () => void, ms: number): void {
  setTimeout(callback, ms).unref();
}

/** Build the shutdown of `options.server`; see the module comment. */
export function gracefulShutdown(options: ShutdownOptions): GracefulShutdown {
  const log = options.log ?? ((message: string) => console.log(message));
  const pollMs = options.pollMs ?? POLL_MS;
  const setForceTimer = options.setForceTimer ?? unrefTimer;
  let running: Promise<void> | undefined;
  const evaluating = () => options.load?.evaluating ?? 0;
  const remote = () => options.remote?.active ?? 0;
  const reading = () => options.readers?.size ?? 0;
  const busy = () => options.holds.size > 0 || reading() > 0 || evaluating() > 0 || remote() > 0;

  async function drain(signal: string): Promise<void> {
    log(
      `[agent-runtime] ${signal}: draining ${options.holds.size} open store(s), ` +
        `${reading()} store read(s), and ${evaluating()} evaluation(s)`,
    );
    setForceTimer(() => {
      log("[agent-runtime] shutdown did not finish; forcing exit");
      options.exit(1);
    }, options.graceMs + FORCE_EXIT_MARGIN_MS);
    // Keep listening: requests are refused by the routes while draining, except the answers
    // the remote MCP endpoint's running calls wait for.
    options.remote?.drain?.();
    const deadline = Date.now() + options.graceMs;
    while (busy() && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, pollMs));
    }
    if (busy()) {
      log(
        `[agent-runtime] ${options.holds.size} store(s) still open, ${reading()} store ` +
          `read(s) and ${evaluating()} evaluation(s) still running after ${options.graceMs} ` +
          "ms; exiting, open stores " +
          "recover on the next start",
      );
    }
    options.server.close();
    // Sessions (writes enabled) hold open streams; end them before the connections close.
    await options.remote?.close?.().catch(() => undefined);
    options.server.closeAllConnections();
    try {
      await options.dispose?.();
    } catch (error) {
      log(`[agent-runtime] shutdown cleanup failed: ${String(error)}`);
    }
    options.exit(0);
  }

  return {
    get draining() {
      return running !== undefined;
    },
    shutdown(signal: string): Promise<void> {
      running ??= drain(signal);
      return running;
    },
  };
}

/** The grace period from `AGENT_RUNTIME_SHUTDOWN_GRACE_MS`, or the default when unset or invalid. */
export function shutdownGraceMs(raw: string | undefined): number {
  const value = Number(raw);
  return raw !== undefined && raw.trim() !== "" && Number.isFinite(value) && value >= 0
    ? value
    : DEFAULT_SHUTDOWN_GRACE_MS;
}
