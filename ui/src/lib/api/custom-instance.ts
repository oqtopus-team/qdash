import Axios, { AxiosHeaders } from "axios";

import type { AxiosRequestConfig, AxiosResponse } from "axios";

import { API_BASE_URL } from "@/lib/api/baseUrl";
import { createDemoAdapter } from "@/lib/demo/demoAdapter";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { getAccessToken, getProjectId } from "@/lib/auth/session";

export const AXIOS_INSTANCE = Axios.create({
  baseURL: API_BASE_URL,
});

if (IS_DEMO_MODE) AXIOS_INSTANCE.defaults.adapter = createDemoAdapter();

// Add request interceptor
AXIOS_INSTANCE.interceptors.request.use((config) => {
  const token = getAccessToken();

  if (token) {
    if (!config.headers) {
      config.headers = new AxiosHeaders();
    }
    if (config.headers instanceof AxiosHeaders) {
      config.headers.set("Authorization", `Bearer ${token}`);
      // A request pinned to a project keeps it; others follow the currently selected project.
      const projectId = getProjectId();
      if (projectId && !config.headers.has("X-Project-Id")) {
        config.headers.set("X-Project-Id", projectId);
      }
    }
  }

  return config;
});

/**
 * Milliseconds a generated API request may take before it fails with a timeout, so a hung
 * connection surfaces as an error instead of an endless spinner. A request may pass its own
 * `timeout` (`0` waits forever). Blob downloads stream large exports and have no default.
 */
export const DEFAULT_REQUEST_TIMEOUT_MS = 120_000;

interface CancellablePromise<T> extends Promise<T> {
  cancel: () => void;
}

/**
 * Sends a request through the shared Axios instance. The returned promise's `cancel()`
 * aborts it, and so does a caller-supplied `signal` (TanStack Query passes one). A request
 * without its own `timeout` gets `DEFAULT_REQUEST_TIMEOUT_MS`, except a blob download.
 */
export const customInstance = <T>(
  config: AxiosRequestConfig,
  options?: AxiosRequestConfig,
): CancellablePromise<AxiosResponse<T>> => {
  const controller = new AbortController();
  const callerSignals = [config.signal, options?.signal].filter(
    (signal): signal is AbortSignal => signal instanceof AbortSignal,
  );
  const abort = () => controller.abort();
  for (const signal of callerSignals) {
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  }
  const detach = () => {
    for (const signal of callerSignals) signal.removeEventListener("abort", abort);
  };

  const merged: AxiosRequestConfig = { ...config, ...options };
  const timeout =
    merged.timeout ?? (merged.responseType === "blob" ? 0 : DEFAULT_REQUEST_TIMEOUT_MS);
  const promise = AXIOS_INSTANCE<T>({
    ...merged,
    timeout,
    signal: controller.signal,
  }).finally(detach) as CancellablePromise<AxiosResponse<T>>;

  promise.cancel = abort;

  return promise;
};
