/**
 * The cancellation of a call's QDash requests. It is a leaf module so `QDashConnection` can read
 * the active signal without importing the connection scope, which types its connection with
 * `QDashConnection`.
 */
import { AsyncLocalStorage } from "node:async_hooks";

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
