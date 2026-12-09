import { QueryClient } from "@tanstack/react-query";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";

import { getListTaskInfoQueryKey } from "@/client/task-file/task-file";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import {
  prefetchDefaultBackendTasks,
  prefetchLoaderDeps,
  prefetchLoaderDepsOn,
  prefetchProjectId,
  startPagePrefetch,
  type PagePrefetch,
} from "@/lib/router/prefetch";

const session = vi.hoisted(() => ({
  token: null as string | null,
  projectId: null as string | null,
}));
vi.mock("@/lib/auth/session", () => ({
  getAccessToken: () => session.token,
  getProjectId: () => session.projectId,
}));

function signIn(projectId: string | null = "project-a") {
  session.token = "token";
  session.projectId = projectId;
}

afterEach(() => {
  session.token = null;
  session.projectId = null;
});

describe("prefetchProjectId", () => {
  it("returns the stored project for a signed-in user", () => {
    signIn();
    expect(prefetchProjectId(new URLSearchParams())).toBe("project-a");
    expect(prefetchProjectId(new URLSearchParams("project=project-a"))).toBe("project-a");
  });

  it("refuses without a session", () => {
    session.projectId = "project-a";
    expect(prefetchProjectId(new URLSearchParams())).toBeNull();
  });

  it("refuses before a project is selected", () => {
    signIn(null);
    expect(prefetchProjectId(new URLSearchParams())).toBeNull();
  });

  it("refuses when the URL names another project than the requests would carry", () => {
    signIn();
    expect(prefetchProjectId(new URLSearchParams("project=project-b"))).toBeNull();
  });
});

describe("prefetchLoaderDeps", () => {
  it("keys the loader by the query string", () => {
    expect(prefetchLoaderDeps({ search: { chip: "64Q", project: "p1" } })).toEqual({
      searchStr: "?chip=64Q&project=p1",
    });
    expect(prefetchLoaderDeps({ search: {} })).toEqual({ searchStr: "" });
  });
});

describe("prefetchLoaderDepsOn", () => {
  it("keys the loader by the project and the named params only", () => {
    const deps = prefetchLoaderDepsOn("chip");
    expect(deps({ search: { chip: "64Q", project: "p1", aview: "cdf" } })).toEqual({
      searchStr: "?project=p1&chip=64Q",
    });
    expect(deps({ search: { aview: "cdf" } })).toEqual({ searchStr: "" });
    expect(prefetchLoaderDepsOn()({ search: { project: "p1", start: "x" } })).toEqual({
      searchStr: "?project=p1",
    });
  });
});

describe("startPagePrefetch", () => {
  it("hands the prefetch the client, the project and the query string", () => {
    signIn();
    const queryClient = new QueryClient();
    const prefetch = vi.fn<PagePrefetch>().mockResolvedValue(undefined);

    startPagePrefetch(queryClient, { searchStr: "?chip=64Q" }, prefetch);

    expect(prefetch).toHaveBeenCalledOnce();
    const [request] = prefetch.mock.calls[0];
    expect(request.queryClient).toBe(queryClient);
    expect(request.projectId).toBe("project-a");
    expect(request.searchParams.get("chip")).toBe("64Q");
  });

  it.each([
    ["signed out", () => undefined, ""],
    ["no project selected", () => signIn(null), ""],
    ["another project in the URL", () => signIn(), "?project=project-b"],
  ])("does not start when %s", (_label, arrange, searchStr) => {
    arrange();
    const prefetch = vi.fn<PagePrefetch>().mockResolvedValue(undefined);

    startPagePrefetch(new QueryClient(), { searchStr }, prefetch);

    expect(prefetch).not.toHaveBeenCalled();
  });

  it("returns normally when the prefetch throws or rejects", async () => {
    signIn();
    const throwing = vi.fn<PagePrefetch>(() => {
      throw new Error("bad options");
    });
    const rejecting = vi.fn<PagePrefetch>().mockRejectedValue(new Error("offline"));

    expect(() => startPagePrefetch(new QueryClient(), { searchStr: "" }, throwing)).not.toThrow();
    expect(() => startPagePrefetch(new QueryClient(), { searchStr: "" }, rejecting)).not.toThrow();
    // A rejection left unhandled would fail the run once the microtask queue drains.
    await Promise.resolve();
    expect(throwing).toHaveBeenCalledOnce();
    expect(rejecting).toHaveBeenCalledOnce();
  });
});

describe("prefetchDefaultBackendTasks", () => {
  const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

  afterEach(() => {
    AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  });

  function serveSettings(defaultBackend: string | null) {
    const urls: { url: string; params: unknown }[] = [];
    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const url = config.url ?? "";
      urls.push({ url, params: config.params });
      const data =
        url === "/task-files/settings"
          ? { default_backend: defaultBackend }
          : { backend: defaultBackend, tasks: [] };
      return { data, status: 200, statusText: "OK", headers: {}, config };
    };
    AXIOS_INSTANCE.defaults.adapter = adapter;
    return urls;
  }

  it("warms the configured backend's task list", async () => {
    const requests = serveSettings("custom_sim");
    const queryClient = new QueryClient();

    await prefetchDefaultBackendTasks(queryClient);

    expect(requests).toEqual([
      { url: "/task-files/settings", params: undefined },
      { url: "/task-files/tasks", params: { backend: "custom_sim" } },
    ]);
    expect(
      queryClient.getQueryData(getListTaskInfoQueryKey({ backend: "custom_sim" })),
    ).toBeDefined();
  });

  it.each([null, ""])("skips the task list when the default backend is %j", async (backend) => {
    const requests = serveSettings(backend);

    await prefetchDefaultBackendTasks(new QueryClient());

    expect(requests.map((request) => request.url)).toEqual(["/task-files/settings"]);
  });
});
