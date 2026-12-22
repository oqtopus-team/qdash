import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { AxiosAdapter, GenericAbortSignal, InternalAxiosRequestConfig } from "axios";

import {
  AXIOS_INSTANCE,
  customInstance,
  DEFAULT_REQUEST_TIMEOUT_MS,
} from "@/lib/api/custom-instance";
import { isApiCancellation } from "@/lib/utils/apiError";

const originalAdapter = AXIOS_INSTANCE.defaults.adapter;
let seenSignals: (GenericAbortSignal | undefined)[] = [];
let seenTimeouts: Record<string, number | undefined> = {};
let markStarted: () => void = () => {};
let started: Promise<void> = Promise.resolve();

// Settles only when the request's signal aborts, like a request still in flight.
const pendingAdapter: AxiosAdapter = (config: InternalAxiosRequestConfig) => {
  seenSignals.push(config.signal);
  markStarted();
  return new Promise((_resolve, reject) => {
    const signal = config.signal;
    if (!signal || !(signal instanceof AbortSignal)) return;
    const fail = () => reject(Object.assign(new Error("canceled"), { code: "ERR_CANCELED" }));
    if (signal.aborted) fail();
    else signal.addEventListener("abort", fail, { once: true });
  });
};

const okAdapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
  seenSignals.push(config.signal);
  seenTimeouts[config.url ?? ""] = config.timeout;
  return { data: { ok: true }, status: 200, statusText: "OK", headers: {}, config };
};

beforeEach(() => {
  seenSignals = [];
  seenTimeouts = {};
  started = new Promise((resolve) => {
    markStarted = resolve;
  });
});

afterEach(() => {
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
});

describe("customInstance", () => {
  it("resolves with the response and forwards its own AbortSignal", async () => {
    AXIOS_INSTANCE.defaults.adapter = okAdapter;

    const response = await customInstance<{ ok: boolean }>({ url: "/ping", method: "GET" });

    expect(response.data).toEqual({ ok: true });
    expect(seenSignals).toHaveLength(1);
    expect(seenSignals[0]).toBeInstanceOf(AbortSignal);
    expect(seenSignals[0]?.aborted).toBe(false);
  });

  it("aborts the request when cancel() is called", async () => {
    AXIOS_INSTANCE.defaults.adapter = pendingAdapter;

    const promise = customInstance({ url: "/slow", method: "GET" });
    await started;
    promise.cancel();

    const error: unknown = await promise.catch((err: unknown) => err);
    expect(isApiCancellation(error)).toBe(true);
    expect(seenSignals[0]?.aborted).toBe(true);
  });

  it("aborts the request when the caller's config.signal aborts", async () => {
    AXIOS_INSTANCE.defaults.adapter = pendingAdapter;
    const caller = new AbortController();

    const promise = customInstance({ url: "/slow", method: "GET", signal: caller.signal });
    await started;
    // The request carries its own signal, chained to the caller's.
    expect(seenSignals[0]).not.toBe(caller.signal);
    caller.abort();

    const error: unknown = await promise.catch((err: unknown) => err);
    expect(isApiCancellation(error)).toBe(true);
    expect(seenSignals[0]?.aborted).toBe(true);
  });

  it("aborts the request when a signal passed in options aborts", async () => {
    AXIOS_INSTANCE.defaults.adapter = pendingAdapter;
    const caller = new AbortController();

    const promise = customInstance({ url: "/slow", method: "GET" }, { signal: caller.signal });
    await started;
    caller.abort();

    await expect(promise).rejects.toMatchObject({ code: "ERR_CANCELED" });
    expect(seenSignals[0]?.aborted).toBe(true);
  });

  it("aborts at once when the caller's signal is already aborted", async () => {
    AXIOS_INSTANCE.defaults.adapter = pendingAdapter;
    const caller = new AbortController();
    caller.abort();

    const promise = customInstance({ url: "/slow", method: "GET", signal: caller.signal });

    await expect(promise).rejects.toMatchObject({ code: "ERR_CANCELED" });
    // Axios refuses an already aborted request before it reaches the adapter.
    expect(seenSignals).toHaveLength(0);
  });

  it("detaches its listener from the caller's signal once the request settles", async () => {
    AXIOS_INSTANCE.defaults.adapter = okAdapter;
    const caller = new AbortController();
    const add = vi.spyOn(caller.signal, "addEventListener");
    const remove = vi.spyOn(caller.signal, "removeEventListener");

    await customInstance({ url: "/ping", method: "GET", signal: caller.signal });

    expect(add).toHaveBeenCalledTimes(1);
    expect(remove).toHaveBeenCalledWith("abort", add.mock.calls[0]?.[1]);
    // Aborting the caller afterwards no longer reaches the finished request.
    caller.abort();
    expect(seenSignals[0]?.aborted).toBe(false);
  });

  it("applies the default timeout unless the request sets its own", async () => {
    AXIOS_INSTANCE.defaults.adapter = okAdapter;

    await Promise.all([
      customInstance({ url: "/a", method: "GET" }),
      customInstance({ url: "/b", method: "GET" }, { timeout: 5_000 }),
      customInstance({ url: "/c", method: "GET", timeout: 0 }),
      customInstance({ url: "/d", method: "GET", responseType: "blob" }),
    ]);

    expect(seenTimeouts).toEqual({
      "/a": DEFAULT_REQUEST_TIMEOUT_MS,
      "/b": 5_000,
      "/c": 0,
      "/d": 0,
    });
  });
});
