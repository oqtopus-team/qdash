/**
 * A per-call QDash connection for hosts that serve many users in one process, such as a remote
 * MCP server. Inside `runInQDashConnectionScope`, every pi-qdash tool connects through the
 * scope's `connect` and reads and writes the scope's own QDash context: the `profile`,
 * `configPath`, and `useEnv` of a call, the `QDASH_*` environment (`QDASH_WEB_URL` included),
 * the config files, and the process-wide context of the pi CLI are never consulted. Outside a
 * scope nothing changes.
 *
 * The scope follows the call through `AsyncLocalStorage`, so concurrent calls of different
 * users never see each other's connection or context.
 */
import { AsyncLocalStorage } from "node:async_hooks";

import type { QDashContextState } from "../context/qdash-context.js";
import type { QDashConnection } from "./qdash-connection.js";

export interface QDashConnectionScope {
  /** A connection as the scope's caller; called for each connection a tool opens. */
  connect(): Promise<QDashConnection>;
  /** The scope's own QDash context (chip, target, ...); starts empty when not given. */
  context: QDashContextState;
  /** The QDash web UI address for links; without it, links derive from the API base URL. */
  readonly webUrl?: string;
}

const storage = new AsyncLocalStorage<QDashConnectionScope>();

/** Run `fn` with `scope` as the connection and context of every pi-qdash tool it calls. */
export function runInQDashConnectionScope<T>(
  scope: { connect(): Promise<QDashConnection>; context?: QDashContextState; webUrl?: string },
  fn: () => T,
): T {
  return storage.run(
    {
      connect: scope.connect,
      context: { ...scope.context },
      ...(scope.webUrl !== undefined ? { webUrl: scope.webUrl } : {}),
    },
    fn,
  );
}

/** The scope of the current call, if a host opened one. */
export function activeQDashConnectionScope(): QDashConnectionScope | undefined {
  return storage.getStore();
}

const abortStorage = new AsyncLocalStorage<AbortSignal>();

/**
 * Run `fn` with `signal` as the cancellation of every QDash request it sends: `QDashConnection`
 * passes it to each read, write, and fetch, so cancelling the call aborts the request in
 * flight and any retry. It follows the call through `AsyncLocalStorage` like the connection
 * scope, inside one or not, and a nested call combines its signal with the outer one. Without
 * a signal `fn` runs unchanged.
 */
export function runWithQDashAbortSignal<T>(signal: AbortSignal | undefined, fn: () => T): T {
  if (!signal) return fn();
  const outer = abortStorage.getStore();
  return abortStorage.run(outer && outer !== signal ? AbortSignal.any([outer, signal]) : signal, fn);
}

/** The cancellation of the current call's QDash requests, if its host gave one. */
export function activeQDashAbortSignal(): AbortSignal | undefined {
  return abortStorage.getStore();
}

/** `signal` combined with the current call's cancellation; undefined when neither exists. */
export function qdashRequestSignal(signal?: AbortSignal): AbortSignal | undefined {
  const active = activeQDashAbortSignal();
  if (!active) return signal;
  if (!signal || signal === active) return active;
  return AbortSignal.any([active, signal]);
}
