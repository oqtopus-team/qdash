// @vitest-environment happy-dom
import {
  type FetchQueryOptions,
  QueryClient,
  type QueryKey,
  QueryObserver,
} from "@tanstack/react-query";
import type { AxiosAdapter } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { getListTaskResultsQueryKey } from "@/client/task-result/task-result";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";
import { resultScopeKey } from "@/lib/browse/figureRenditionCache";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { BROWSE_FRESHNESS, browseStaleTime } from "@/lib/browse/freshness";
import {
  disposeAllBrowseCaches,
  disposeBrowseProject,
  disposeBrowseProjectsNotIn,
  invalidateBrowseProject,
  invalidateBrowseResource,
} from "@/lib/browse/invalidation";
import {
  scopedExecutionDetailQueryOptions,
  scopedExecutionGraphQueryOptions,
  scopedExecutionsListQueryOptions,
  scopedTaskResultDetailQueryOptions,
  scopedTaskResultsListQueryOptions,
} from "@/lib/browse/queryOptions";
import {
  isBrowseScopedQueryKey,
  pinnedProjectRequest,
  projectIdFromBrowseKey,
  scopedQueryKey,
} from "@/lib/browse/scope";

interface HeldRequest {
  url: string;
  project: string;
  signal: AbortSignal;
  answer: (data: unknown) => void;
}

let client: QueryClient;
let requests: HeldRequest[];
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

/** Holds every request until the test answers it, and fails it when it is aborted. */
const heldAdapter: AxiosAdapter = (config) =>
  new Promise((resolve, reject) => {
    const signal = config.signal as AbortSignal;
    signal.addEventListener("abort", () => reject(new Error("aborted")));
    requests.push({
      url: config.url ?? "",
      project: String(config.headers.get("X-Project-Id")),
      signal,
      answer: (data) => resolve({ data, status: 200, statusText: "OK", headers: {}, config }),
    });
  });

/** The query options of every resource, all with IDs that exist in more than one project. */
const resources = (projectId: string) => [
  scopedTaskResultsListQueryOptions(projectId, { chip_id: "64Q" }),
  scopedTaskResultDetailQueryOptions(projectId, "task-1"),
  scopedExecutionsListQueryOptions(projectId, { chip_id: "64Q" }),
  scopedExecutionDetailQueryOptions(projectId, "exec-1"),
  scopedExecutionDetailQueryOptions(projectId, "exec-1", {
    include_tasks: false,
    include_run_progress: false,
  }),
  scopedExecutionGraphQueryOptions(projectId, "exec-1", { include_qids: false }),
];

const resourceKeys = (projectId: string): QueryKey[] =>
  resources(projectId).map(({ queryKey }) => queryKey);

function fillBothProjects() {
  for (const projectId of ["proj-a", "proj-b"]) {
    for (const queryKey of resourceKeys(projectId)) client.setQueryData(queryKey, projectId);
  }
}

const cachedProjects = () =>
  client
    .getQueryCache()
    .getAll()
    .map(({ queryKey }) => projectIdFromBrowseKey(queryKey));

const invalidatedKeys = () =>
  client
    .getQueryCache()
    .findAll({ stale: true, predicate: (query) => query.state.isInvalidated })
    .map(({ queryKey }) => queryKey);

function showFigure(projectId: string, scopeKey = "scope") {
  figurePreviewCache.setScope(scopeKey, projectId);
  figurePreviewCache.prefetch(scopeKey, {
    taskId: "task-1",
    version: "1",
    figureIndex: 0,
    variant: "thumbnail",
  });
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  requests = [];
  AXIOS_INSTANCE.defaults.adapter = heldAdapter;
  document.cookie = "access_token=token";
  setActiveProjectId("proj-a");
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:1");
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue(undefined);
});

afterEach(() => {
  client.clear();
  figurePreviewCache.setScope(null);
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  document.cookie = "access_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  setActiveProjectId(null);
  vi.restoreAllMocks();
});

describe("browse scope", () => {
  it("names the project of its own keys only", () => {
    const base = getListTaskResultsQueryKey({ limit: 5 });
    const key = scopedQueryKey("proj-a", base);
    expect(key).toEqual(["browse", "proj-a", "/task-results", { limit: 5 }]);
    expect(isBrowseScopedQueryKey(key)).toBe(true);
    expect(projectIdFromBrowseKey(key)).toBe("proj-a");
    for (const other of [base, ["browse"], []]) {
      expect(isBrowseScopedQueryKey(other)).toBe(false);
      expect(projectIdFromBrowseKey(other)).toBeNull();
    }
  });

  it("pins the project over any the request options name", () => {
    expect(
      pinnedProjectRequest("proj-a", { timeout: 5, headers: { "X-Project-Id": "x", Accept: "y" } }),
    ).toEqual({ timeout: 5, headers: { "X-Project-Id": "proj-a", Accept: "y" } });
  });

  it("keeps records with the same IDs in two projects apart", () => {
    fillBothProjects();
    expect(client.getQueryCache().getAll()).toHaveLength(12);
    for (const projectId of ["proj-a", "proj-b"]) {
      for (const queryKey of resourceKeys(projectId)) {
        expect(client.getQueryData(queryKey)).toBe(projectId);
      }
    }
  });

  it("pins every resource's request to the project of its key", async () => {
    setActiveProjectId("proj-b");
    for (const { queryKey, queryFn } of resources("proj-a")) {
      void client.prefetchQuery({ queryKey, queryFn } as FetchQueryOptions);
    }
    await vi.waitFor(() => expect(requests).toHaveLength(6));
    expect(requests.map(({ url, project }) => [url, project])).toEqual([
      ["/task-results", "proj-a"],
      ["/tasks/task-1/result", "proj-a"],
      ["/executions", "proj-a"],
      ["/executions/exec-1", "proj-a"],
      ["/executions/exec-1", "proj-a"],
      ["/executions/exec-1/graph", "proj-a"],
    ]);
  });

  it("sends the pinned project and stores a late answer under it after a switch", async () => {
    const optionsA = scopedTaskResultDetailQueryOptions("proj-a", "task-1");
    const optionsB = scopedTaskResultDetailQueryOptions("proj-b", "task-1");
    const fetchA = client.fetchQuery(optionsA);
    // The interceptor reads the tab's project only after this switch.
    setActiveProjectId("proj-b");
    const fetchB = client.fetchQuery(optionsB);
    await vi.waitFor(() => expect(requests).toHaveLength(2));
    expect(requests.map(({ project }) => project)).toEqual(["proj-a", "proj-b"]);

    requests[1].answer({ task_id: "task-1", message: "from b" });
    await fetchB;
    requests[0].answer({ task_id: "task-1", message: "from a" });
    await fetchA;

    expect(client.getQueryData(optionsA.queryKey)).toMatchObject({ data: { message: "from a" } });
    expect(client.getQueryData(optionsB.queryKey)).toMatchObject({ data: { message: "from b" } });
  });
});

describe("browse freshness", () => {
  it("gives a record that has ended more time than one in progress", async () => {
    vi.useFakeTimers();
    try {
      const { active, historical, list } = BROWSE_FRESHNESS;
      expect(browseStaleTime("list")).toBe(list);
      const options = scopedExecutionDetailQueryOptions("proj-a", "exec-1");
      const key: QueryKey = options.queryKey;
      const isStale = () => new QueryObserver(client, options).getCurrentResult().isStale;

      client.setQueryData(key, { data: { status: "running" } });
      vi.advanceTimersByTime(active + 1);
      expect(isStale()).toBe(true);

      client.setQueryData(key, { data: { status: "completed" } });
      vi.advanceTimersByTime(active + 1);
      expect(isStale()).toBe(false);
      vi.advanceTimersByTime(historical);
      expect(isStale()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["skipped", BROWSE_FRESHNESS.historical],
    ["completed", BROWSE_FRESHNESS.historical],
    ["running", BROWSE_FRESHNESS.active],
  ])("keeps a %s task result fresh for %i ms", (status, freshFor) => {
    vi.useFakeTimers();
    try {
      const options = scopedTaskResultDetailQueryOptions("proj-a", "task-1");
      const key: QueryKey = options.queryKey;
      const isStale = () => new QueryObserver(client, options).getCurrentResult().isStale;

      client.setQueryData(key, { data: { status } });
      vi.advanceTimersByTime(freshFor - 1);
      expect(isStale()).toBe(false);
      vi.advanceTimersByTime(1);
      expect(isStale()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("browse invalidation", () => {
  it("invalidates every resource of one project only", async () => {
    fillBothProjects();
    client.setQueryData(getListTaskResultsQueryKey(), "legacy");
    await invalidateBrowseProject(client, "proj-a");
    expect(invalidatedKeys()).toEqual(resourceKeys("proj-a"));
  });

  it("invalidates one resource and the paths below it, in one project only", async () => {
    fillBothProjects();
    const lookalike = scopedQueryKey("proj-a", ["/executions-archive"]);
    client.setQueryData(lookalike, "other");
    await invalidateBrowseResource(client, "proj-a", "/executions");
    expect(invalidatedKeys()).toEqual(resourceKeys("proj-a").slice(2));
  });

  it("can leave the queries on screen alone until they are next used", async () => {
    const options = scopedTaskResultsListQueryOptions("proj-a", {});
    const unsubscribe = new QueryObserver(client, options).subscribe(() => undefined);
    await vi.waitFor(() => expect(requests).toHaveLength(1));
    requests[0].answer({ items: [] });
    await vi.waitFor(() => expect(client.isFetching()).toBe(0));

    await invalidateBrowseResource(client, "proj-a", "/task-results", { refetchType: "none" });
    expect(invalidatedKeys()).toEqual([options.queryKey]);
    expect(requests).toHaveLength(1);
    unsubscribe();
  });
});

describe("browse disposal", () => {
  it("aborts and removes one project's queries and its figures", async () => {
    fillBothProjects();
    const inFlight = scopedExecutionDetailQueryOptions("proj-a", "exec-2");
    void client.prefetchQuery(inFlight);
    showFigure("proj-a");
    await vi.waitFor(() => expect(requests).toHaveLength(2));

    disposeBrowseProject(client, "proj-a");

    expect(requests.every(({ signal }) => signal.aborted)).toBe(true);
    expect(cachedProjects()).toEqual(Array(6).fill("proj-b"));
    expect(figurePreviewCache.scope).toBeNull();
    requests[0].answer({ execution_id: "exec-2" });
    await Promise.resolve();
    expect(client.getQueryState(inFlight.queryKey)).toBeUndefined();
  });

  it("removes the queries and figures of every project outside the memberships", async () => {
    fillBothProjects();
    void client.prefetchQuery(scopedExecutionDetailQueryOptions("proj-a", "exec-2"));
    client.setQueryData(["/projects"], "projects");
    showFigure("proj-c");
    await vi.waitFor(() => expect(requests).toHaveLength(2));

    disposeBrowseProjectsNotIn(client, new Set(["proj-b"]));

    expect(requests.every(({ signal }) => signal.aborted)).toBe(true);
    expect(cachedProjects()).toEqual([...Array(6).fill("proj-b"), null]);
    expect(figurePreviewCache.scope).toBeNull();
  });

  it("keeps the figures of another project", () => {
    showFigure("proj-b");
    disposeBrowseProject(client, "proj-a");
    expect(figurePreviewCache.scope).toEqual({ key: "scope", projectId: "proj-b" });
  });

  it("removes every project's queries and the figures, but no other query", async () => {
    fillBothProjects();
    client.setQueryData(["/projects"], "projects");
    showFigure("proj-a");
    await vi.waitFor(() => expect(requests).toHaveLength(1));

    disposeAllBrowseCaches(client);

    expect(client.getQueryCache().getAll()).toHaveLength(1);
    expect(client.getQueryData(["/projects"])).toBe("projects");
    expect(requests[0].signal.aborted).toBe(true);
    expect(figurePreviewCache.scope).toBeNull();
  });

  it("keeps figures a mounted view already loads for the current session", () => {
    const key = resultScopeKey("proj-a", "token");
    showFigure("proj-a", key);
    disposeAllBrowseCaches(client);
    expect(figurePreviewCache.scope?.key).toBe(key);

    document.cookie = "access_token=another-session";
    disposeAllBrowseCaches(client);
    expect(figurePreviewCache.scope).toBeNull();
  });

  it("clears the data a mounted view still shows", async () => {
    const [queryKey] = resourceKeys("proj-a");
    client.setQueryData(queryKey, "secret");
    const observer = new QueryObserver(client, { queryKey, enabled: false });
    const unsubscribe = observer.subscribe(() => undefined);
    expect(observer.getCurrentResult().data).toBe("secret");

    disposeAllBrowseCaches(client);

    expect(observer.getCurrentResult().data).toBeUndefined();
    unsubscribe();
  });
});
