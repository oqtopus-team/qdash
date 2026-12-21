import Axios, { AxiosHeaders } from "axios";

import type { AxiosRequestConfig, AxiosResponse } from "axios";

import { API_BASE_URL } from "@/lib/api/baseUrl";
import { getAccessToken, getProjectId } from "@/lib/auth/session";

export const AXIOS_INSTANCE = Axios.create({
  baseURL: API_BASE_URL,
});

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

type CallerSignal = NonNullable<AxiosRequestConfig["signal"]>;

/** Abort `controller` when the caller's signal aborts; returns the listener's cleanup. */
function followSignal(controller: AbortController, signal: CallerSignal | undefined): () => void {
  if (!signal) return () => {};
  if (signal.aborted) {
    controller.abort();
    return () => {};
  }
  const onAbort = () => controller.abort();
  signal.addEventListener?.("abort", onAbort);
  return () => signal.removeEventListener?.("abort", onAbort);
}

export const customInstance = <T>(
  config: AxiosRequestConfig,
  options?: AxiosRequestConfig,
): CancellablePromise<AxiosResponse<T>> => {
  const merged: AxiosRequestConfig = { ...config, ...options };
  // One controller serves both the caller's signal (TanStack Query's) and `cancel()`.
  const controller = new AbortController();
  const unfollow = followSignal(controller, merged.signal);
  const timeout =
    merged.timeout ?? (merged.responseType === "blob" ? 0 : DEFAULT_REQUEST_TIMEOUT_MS);
  const promise = AXIOS_INSTANCE<T>({
    ...merged,
    timeout,
    signal: controller.signal,
  }).finally(unfollow) as CancellablePromise<AxiosResponse<T>>;

  promise.cancel = () => {
    controller.abort();
  };

  return promise;
};
