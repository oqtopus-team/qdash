import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useDefaultBackendTaskInfo } from "@/hooks/useDefaultBackendTaskInfo";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";

interface RecordedRequest {
  url: string;
  params: unknown;
}

let requests: RecordedRequest[] = [];
let settingsResponse: Promise<unknown>;
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

const fakeAdapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
  const url = config.url ?? "";
  requests.push({ url, params: config.params });
  const data = url === "/task-files/settings" ? await settingsResponse : { backend: "", tasks: [] };
  return { data, status: 200, statusText: "OK", headers: {}, config };
};

function renderTaskInfo(options?: { enabled?: boolean }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(() => useDefaultBackendTaskInfo(options), { wrapper });
}

function taskInfoRequests() {
  return requests.filter((request) => request.url === "/task-files/tasks");
}

beforeEach(() => {
  requests = [];
  AXIOS_INSTANCE.defaults.adapter = fakeAdapter;
});

afterEach(() => {
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
});

describe("useDefaultBackendTaskInfo", () => {
  it("asks for no task list while the settings are pending", async () => {
    settingsResponse = new Promise(() => {});
    const { result } = renderTaskInfo();

    await vi.waitFor(() =>
      expect(requests.map((request) => request.url)).toContain("/task-files/settings"),
    );
    expect(result.current.isLoading).toBe(true);
    expect(result.current.backend).toBe("");
    expect(taskInfoRequests()).toEqual([]);
  });

  it("asks for the configured backend's task list, never a guessed one", async () => {
    settingsResponse = Promise.resolve({ default_backend: "custom_sim" });
    const { result } = renderTaskInfo();

    await vi.waitFor(() => expect(result.current.taskInfoData).toBeDefined());
    expect(result.current.backend).toBe("custom_sim");
    expect(taskInfoRequests()).toEqual([
      { url: "/task-files/tasks", params: { backend: "custom_sim" } },
    ]);
  });

  it("asks for no task list when no default backend is configured", async () => {
    settingsResponse = Promise.resolve({ default_backend: null });
    const { result } = renderTaskInfo();

    await vi.waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.taskInfoData).toBeUndefined();
    expect(taskInfoRequests()).toEqual([]);
  });

  it("fetches nothing while disabled", () => {
    settingsResponse = Promise.resolve({ default_backend: "custom_sim" });
    const { result } = renderTaskInfo({ enabled: false });

    expect(result.current.isLoading).toBe(false);
    expect(requests).toEqual([]);
  });
});
