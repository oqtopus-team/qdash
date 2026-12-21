import Axios, { CanceledError, type AxiosAdapter, type InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";

import {
  AXIOS_INSTANCE,
  customInstance,
  DEFAULT_REQUEST_TIMEOUT_MS,
} from "@/lib/api/custom-instance";

let seen: InternalAxiosRequestConfig[] = [];
let originalAdapter: typeof AXIOS_INSTANCE.defaults.adapter;

/**
 * Holds every request until `settle()`, or rejects one as the real adapters do once its
 * signal aborts. `reached` resolves when the first request arrives.
 */
function pendingAdapter(): { adapter: AxiosAdapter; settle: () => void; reached: Promise<void> } {
  const pending: Array<() => void> = [];
  let arrive = () => {};
  const reached = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  const adapter: AxiosAdapter = (config) => {
    seen.push(config);
    return new Promise((resolve, reject) => {
      const signal = config.signal as AbortSignal;
      signal.addEventListener("abort", () =>
        reject(new CanceledError(undefined, undefined, config)),
      );
      pending.push(() =>
        resolve({ data: "ok", status: 200, statusText: "OK", headers: {}, config }),
      );
      arrive();
    });
  };
  return { adapter, settle: () => pending.forEach((answer) => answer()), reached };
}

describe("customInstance", () => {
  beforeEach(() => {
    seen = [];
    originalAdapter = AXIOS_INSTANCE.defaults.adapter;
  });

  afterEach(() => {
    AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  });

  it("applies the default timeout unless the request sets its own", async () => {
    AXIOS_INSTANCE.defaults.adapter = async (config) => {
      seen.push(config);
      return { data: "ok", status: 200, statusText: "OK", headers: {}, config };
    };

    await Promise.all([
      customInstance({ url: "/a", method: "GET" }),
      customInstance({ url: "/b", method: "GET" }, { timeout: 5_000 }),
      customInstance({ url: "/c", method: "GET", timeout: 0 }),
      customInstance({ url: "/d", method: "GET", responseType: "blob" }),
    ]);

    expect(Object.fromEntries(seen.map((config) => [config.url, config.timeout]))).toEqual({
      "/a": DEFAULT_REQUEST_TIMEOUT_MS,
      "/b": 5_000,
      "/c": 0,
      "/d": 0,
    });
  });

  it("aborts the request when the caller's signal aborts", async () => {
    const { adapter, reached } = pendingAdapter();
    AXIOS_INSTANCE.defaults.adapter = adapter;
    const caller = new AbortController();

    const request = customInstance({ url: "/slow", method: "GET", signal: caller.signal });
    await reached;
    caller.abort();

    await expect(request).rejects.toSatisfy(Axios.isCancel);
    expect(seen[0]?.signal?.aborted).toBe(true);
  });

  it("never sends a request whose caller signal has already aborted", async () => {
    const { adapter } = pendingAdapter();
    AXIOS_INSTANCE.defaults.adapter = adapter;
    const caller = new AbortController();
    caller.abort();

    await expect(customInstance({ url: "/gone", signal: caller.signal })).rejects.toSatisfy(
      Axios.isCancel,
    );
    expect(seen).toEqual([]);
  });

  it("cancel() aborts the request", async () => {
    const { adapter, reached } = pendingAdapter();
    AXIOS_INSTANCE.defaults.adapter = adapter;

    const request = customInstance({ url: "/cancel", method: "GET" });
    await reached;
    request.cancel();

    await expect(request).rejects.toSatisfy(Axios.isCancel);
  });

  it("stops listening to the caller's signal once the request settles", async () => {
    const { adapter, settle, reached } = pendingAdapter();
    AXIOS_INSTANCE.defaults.adapter = adapter;
    const caller = new AbortController();

    const request = customInstance<string>({ url: "/done", signal: caller.signal });
    await reached;
    settle();
    await expect(request).resolves.toMatchObject({ data: "ok" });
    caller.abort();

    expect(seen[0]?.signal?.aborted).toBe(false);
  });
});
