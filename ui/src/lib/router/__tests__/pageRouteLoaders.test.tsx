import { createMemoryHistory, createRouter } from "@tanstack/react-router";
import { QueryClient, QueryClientProvider, type QueryKey } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getGetChipQueryKey, getListChipsQueryKey, useListChips } from "@/client/chip/chip";
import { getListCooldownsQueryKey } from "@/client/cooldown/cooldown";
import {
  getGetExecutionActivityQueryKey,
  getGetExecutionQueryKey,
  useGetExecutionActivity,
} from "@/client/execution/execution";
import { getListAllFlowSchedulesQueryKey } from "@/client/flow/flow";
import { getGetMetricsConfigQueryKey } from "@/client/metrics/metrics";
import {
  getGetTaskFileSettingsQueryKey,
  getListTaskInfoQueryKey,
} from "@/client/task-file/task-file";
import { getListTaskResultsQueryKey, useListTaskResults } from "@/client/task-result/task-result";
import { HOME_STALE_TIME_MS, homeActivityRequest } from "@/features/home/homeQueries";
import {
  TASK_RESULTS_STALE_TIME_MS,
  readTaskResultFilters,
  readTaskResultsSkip,
  taskResultsListParams,
} from "@/features/task-results/taskResultsQuery";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { parseSearch, stringifySearch } from "@/lib/router/search";
import { routeTree } from "@/routeTree.gen";

/*
 * The app's route tree, so the real session guard and page loaders run as they do in the app.
 * Only the network adapter is faked: the generated query options, the request interceptor, and
 * a real QueryClient decide what is fetched and cached. Nothing is rendered; the test checks what
 * the loaders put in the cache, not how the pages show it.
 */

const PROJECT_STORAGE_KEY = "qdash_current_project_id";

interface RecordedRequest {
  url: string;
  params: unknown;
  project: string | null;
}

let requests: RecordedRequest[] = [];
let failRequests = false;
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

const RESPONSES: Record<string, unknown> = {
  "/chips": { chips: [{ chip_id: "64Q" }] },
  "/task-files/settings": { default_backend: "qubex" },
};

const fakeAdapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
  const url = config.url ?? "";
  const project = config.headers.get("X-Project-Id");
  requests.push({ url, params: config.params, project: project ? String(project) : null });
  if (failRequests) {
    throw Object.assign(new Error("Request failed with status code 500"), { config });
  }
  return { data: RESPONSES[url] ?? {}, status: 200, statusText: "OK", headers: {}, config };
};

function createAppRouter(queryClient: QueryClient) {
  return createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: ["/login"] }),
    defaultPreload: "intent",
    parseSearch,
    stringifySearch,
  });
}

function setup() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000 } } });
  const router = createAppRouter(queryClient);
  return { queryClient, router };
}

async function settled(queryClient: QueryClient) {
  await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));
}

function cachedKeys(queryClient: QueryClient): QueryKey[] {
  return queryClient
    .getQueryCache()
    .getAll()
    .map((query) => query.queryKey);
}

/** Asserts the cache holds a successful answer under each key, matched by the hooks' hashing. */
function expectCached(queryClient: QueryClient, keys: QueryKey[]) {
  for (const key of keys) {
    expect(queryClient.getQueryState(key)?.status, JSON.stringify(key)).toBe("success");
  }
  expect(cachedKeys(queryClient)).toHaveLength(keys.length);
}

beforeEach(() => {
  requests = [];
  failRequests = false;
  localStorage.setItem(PROJECT_STORAGE_KEY, "project-a");
  document.cookie = "access_token=token";
  AXIOS_INSTANCE.defaults.adapter = fakeAdapter;
});

afterEach(() => {
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  localStorage.removeItem(PROJECT_STORAGE_KEY);
  document.cookie = "access_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
});

describe("page route loaders", () => {
  it("fills the Home sections' queries for the stored project", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/home" });
    await settled(queryClient);

    expectCached(queryClient, [
      getListChipsQueryKey(),
      getListTaskResultsQueryKey({ status: "failed", limit: 5 }),
      getListAllFlowSchedulesQueryKey(),
      homeActivityRequest("project-a").queryKey,
    ]);
    expect(homeActivityRequest("project-a").queryKey).toEqual([
      ...getGetExecutionActivityQueryKey(homeActivityRequest(null).params),
      "project-a",
    ]);
    expect(requests).toHaveLength(4);
    expect(requests.every((request) => request.project === "project-a")).toBe(true);
  });

  it("fills the Overview queries, with the URL's chip", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/overview?chip=64Q" });
    await settled(queryClient);

    expectCached(queryClient, [
      getListChipsQueryKey(),
      getGetMetricsConfigQueryKey(),
      getGetChipQueryKey("64Q"),
      getListCooldownsQueryKey({ chip_id: "64Q" }),
    ]);
  });

  it("fills the Metrics queries, and leaves the chip out when the URL has none", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/metrics" });
    await settled(queryClient);

    expectCached(queryClient, [getListChipsQueryKey(), getGetMetricsConfigQueryKey()]);
  });

  it("fills the Chip page queries, asking for the URL's chip only when the project has it", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/chip?chip=64Q" });
    await settled(queryClient);

    expectCached(queryClient, [
      getListChipsQueryKey(),
      getGetTaskFileSettingsQueryKey(),
      getListTaskInfoQueryKey({ backend: "qubex" }),
      getGetChipQueryKey("64Q"),
    ]);

    await router.navigate({ href: "/chip?chip=OTHER" });
    await settled(queryClient);

    expect(requests.some((request) => request.url === "/chips/OTHER")).toBe(false);
  });

  it("fills the execution detail query", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/execution/64Q/exec-1" });
    await settled(queryClient);

    expectCached(queryClient, [getGetExecutionQueryKey("exec-1")]);
  });

  it("fills the Task results list the URL's filters and page select", async () => {
    const { queryClient, router } = setup();

    await router.navigate({ href: "/task-results?status=failed&chip_id=64Q&skip=50" });
    await settled(queryClient);

    expectCached(queryClient, [
      getGetTaskFileSettingsQueryKey(),
      getListTaskInfoQueryKey({ backend: "qubex" }),
      getListTaskResultsQueryKey({ status: "failed", chip_id: "64Q", skip: 50, limit: 50 }),
    ]);
  });

  it("serves the pages' own queries from the prefetched cache without a second request", async () => {
    const { queryClient, router } = setup();
    const search = new URLSearchParams("status=failed&skip=50");

    await router.navigate({ href: `/task-results?${search.toString()}` });
    await router.navigate({ href: "/home" });
    await settled(queryClient);
    const prefetched = requests.length;

    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(
      () => {
        const activity = homeActivityRequest("project-a");
        return [
          useListTaskResults(
            taskResultsListParams(readTaskResultFilters(search), readTaskResultsSkip(search)),
            { query: { staleTime: TASK_RESULTS_STALE_TIME_MS } },
          ),
          useListChips({ query: { staleTime: HOME_STALE_TIME_MS.chips } }),
          useGetExecutionActivity(activity.params, {
            query: { queryKey: activity.queryKey, staleTime: HOME_STALE_TIME_MS.activity },
            request: activity.request,
          }),
        ];
      },
      { wrapper },
    );

    expect(result.current.every((query) => query.isSuccess && !query.isFetching)).toBe(true);
    await settled(queryClient);
    expect(requests).toHaveLength(prefetched);
  });

  it("reuses fresh cached data on a repeated preload and navigation", async () => {
    const { queryClient, router } = setup();
    const prefetchQuery = vi.spyOn(queryClient, "prefetchQuery");

    await router.preloadRoute({ to: "/home" });
    await settled(queryClient);
    expect(requests).toHaveLength(4);

    await router.navigate({ href: "/home" });
    await router.navigate({ href: "/metrics" });
    await router.navigate({ href: "/home" });
    await settled(queryClient);

    // The loader ran again, but every Home query was still fresh; only Metrics' config is new.
    expect(prefetchQuery.mock.calls.length).toBeGreaterThan(4);
    expect(requests.map((request) => request.url).sort()).toEqual(
      [
        "/chips",
        "/executions/activity",
        "/flows/schedules",
        "/metrics/config",
        "/task-results",
      ].sort(),
    );
  });

  it("makes no request for a signed-out visitor, who is sent to sign in", async () => {
    document.cookie = "access_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    const { queryClient, router } = setup();

    await router.preloadRoute({ to: "/home" });
    await router.navigate({ href: "/home" });
    await settled(queryClient);

    expect(router.state.location.pathname).toBe("/login");
    expect(requests).toEqual([]);
    expect(cachedKeys(queryClient)).toEqual([]);
  });

  it.each([
    [
      "no project is selected",
      () => localStorage.removeItem(PROJECT_STORAGE_KEY),
      "/overview?chip=64Q",
    ],
    ["the URL names another project", () => undefined, "/overview?chip=64Q&project=project-b"],
  ])("makes no request when %s", async (_label, arrange, href) => {
    arrange();
    const { queryClient, router } = setup();

    await router.navigate({ href });
    await settled(queryClient);

    expect(router.state.location.pathname).toBe("/overview");
    expect(requests).toEqual([]);
    expect(cachedKeys(queryClient)).toEqual([]);
  });

  it("completes the navigation when every prefetch request fails", async () => {
    failRequests = true;
    const { queryClient, router } = setup();

    await router.navigate({ href: "/chip?chip=64Q" });
    await settled(queryClient);

    expect(router.state.location.pathname).toBe("/chip");
    expect(router.state.status).toBe("idle");
    expect(router.state.matches.every((match) => match.status === "success")).toBe(true);
    // The failures stay in the cache for the page's own queries to retry and report.
    expect(queryClient.getQueryState(getListChipsQueryKey())?.status).toBe("error");
  });
});
