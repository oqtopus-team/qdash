import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectProvider, useProject } from "@/contexts/ProjectContext";
import { getProjectId, setActiveProjectId } from "@/lib/auth/session";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { scopedQueryKey } from "@/lib/browse/scope";
import { renderWithRouter } from "@/test/router";

const PROJECT_STORAGE_KEY = "qdash_current_project_id";

const SIGNED_IN_USER = { username: "alice", default_project_id: null as string | null };

const authState = vi.hoisted(() => ({
  accessToken: "token" as string | null,
  loading: false,
  // The signed-in user arrives from `/auth/me` after the token; null until then.
  user: null as { username: string; default_project_id: string | null } | null,
  // Whether `/auth/me` is still on its way; false once it answered or failed.
  userLoading: false,
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({
    user: authState.user,
    accessToken: authState.accessToken,
    loading: authState.loading,
    userLoading: authState.userLoading,
  }),
}));

/**
 * Projects the server lists; a test adds one to stand for a project created meanwhile, or names
 * one the user has lost access to.
 */
const listState = vi.hoisted(() => ({
  projects: [] as Array<{ project_id: string; name: string; role?: string }>,
  removed: null as string | null,
}));

function listedProjects() {
  return [
    { project_id: "project-1", name: "One", role: "owner" },
    { project_id: "project-2", name: "Two", role: "viewer" },
    ...listState.projects,
  ].filter((project) => project.project_id !== listState.removed);
}

vi.mock("@/client/projects/projects", () => ({
  // Like the generated hook, which is disabled until there is a token.
  useListProjects: () => ({
    data: authState.accessToken ? { data: { projects: listedProjects() } } : undefined,
    isLoading: false,
    // The server answers after the request, so the answer includes what was created meanwhile.
    refetch: () =>
      Promise.resolve().then(() => ({ data: { data: { projects: listedProjects() } } })),
  }),
}));

/** One request of the probe: the project header it carried, answered by the test. */
interface ChipRequest {
  project: string | null;
  resolve: (chips: string) => void;
}

let chipRequests: ChipRequest[] = [];
let projectListRequests = 0;

/** A project-scoped query and a project-independent one, like the app's generated hooks. */
function Probe() {
  const { projectId, role, isOwner, loading, switchProject } = useProject();
  const chips = useQuery({
    queryKey: ["/chips"],
    // Like the axios interceptor, the project header is read per request.
    queryFn: () =>
      new Promise<string>((resolve) => {
        chipRequests.push({ project: getProjectId(), resolve });
      }),
  });
  const projects = useQuery({
    queryKey: ["/projects", "probe"],
    queryFn: async () => {
      projectListRequests += 1;
      return "projects";
    },
  });
  return (
    <div>
      <p data-testid="project">{projectId ?? "none"}</p>
      <p data-testid="loading">{loading ? "loading" : "ready"}</p>
      <p data-testid="role">{`${role ?? "none"}${isOwner ? " (owner)" : ""}`}</p>
      <p data-testid="chips">{chips.data ?? "loading"}</p>
      <p data-testid="projects">{projects.data ?? "loading"}</p>
      <button type="button" onClick={() => switchProject("project-2")}>
        Switch
      </button>
      <button type="button" onClick={() => switchProject("project-3")}>
        Switch to new
      </button>
    </div>
  );
}

function renderProvider(url = "/chip") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = () => (
    <QueryClientProvider client={client}>
      <ProjectProvider>
        <Probe />
      </ProjectProvider>
    </QueryClientProvider>
  );
  const { rerender, setUrl } = renderWithRouter(tree(), { url });
  return { client, rerender: () => rerender(tree()), setUrl };
}

function answer(project: string, chips: string) {
  const request = chipRequests.filter((item) => item.project === project).pop();
  if (!request) throw new Error(`No request for ${project}`);
  act(() => request.resolve(chips));
}

function query(): URLSearchParams {
  return new URLSearchParams(window.location.search);
}

describe("ProjectProvider project switch", () => {
  beforeEach(() => {
    chipRequests = [];
    projectListRequests = 0;
    authState.user = SIGNED_IN_USER;
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
  });

  afterEach(() => {
    cleanup();
    authState.accessToken = "token";
    authState.loading = false;
    authState.userLoading = false;
    listState.projects = [];
    listState.removed = null;
    figurePreviewCache.setScope(null);
    setActiveProjectId(null);
    window.localStorage.clear();
    window.history.replaceState(null, "", "/");
  });

  it("keeps a deep link's chip and cached answers when it names the stored project", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1&chip=chip-a");
    renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    answer("project-1", "chips of project-1");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-1"));
    expect(chipRequests).toHaveLength(1);
    expect(query().get("chip")).toBe("chip-a");
  });

  it("drops what was fetched for the stored project when a deep link names another", async () => {
    window.history.replaceState(null, "", "/chip?project=project-2&chip=chip-b");
    renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
    // Whatever was requested before the provider chose project 2 never reaches the screen.
    for (const request of chipRequests.filter((item) => item.project === "project-1")) {
      act(() => request.resolve("chips of project-1"));
    }
    await waitFor(() =>
      expect(chipRequests.some((item) => item.project === "project-2")).toBe(true),
    );
    answer("project-2", "chips of project-2");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-2"));
    expect(query().get("chip")).toBe("chip-b");
  });

  it("writes a navigation still waiting for the URL before it adds the project", async () => {
    window.history.replaceState(null, "", "/overview");
    // The browser history delays its URL writes; the test's memory history has none to delay.
    function PendingDefaultChip() {
      const { history } = useRouter();
      useLayoutEffect(() => {
        vi.spyOn(history, "flush").mockImplementationOnce(() => {
          window.history.replaceState(null, "", "/overview?chip=chip-a");
        });
      }, [history]);
      return null;
    }
    renderWithRouter(
      <QueryClientProvider client={new QueryClient()}>
        <PendingDefaultChip />
        <ProjectProvider>
          <Probe />
        </ProjectProvider>
      </QueryClientProvider>,
      { url: "/overview" },
    );

    await waitFor(() => expect(query().get("project")).toBe("project-1"));
    expect(query().get("chip")).toBe("chip-a");
  });

  it("clears the previous project's records from the URL and the cache on an explicit switch", async () => {
    window.history.replaceState(
      null,
      "",
      "/chip?project=project-1&chip=chip-a&cooldown=cd-1&date=20261101&view=2q&task=CheckT1",
    );
    const { client } = renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    answer("project-1", "chips of project-1");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-1"));
    await waitFor(() => expect(screen.getByTestId("projects").textContent).toBe("projects"));

    // A refetch for project 1 is still on its way when the user switches.
    act(() => {
      void client.invalidateQueries({ queryKey: ["/chips"] });
    });
    const lateProject1 = chipRequests[chipRequests.length - 1];
    expect(lateProject1?.project).toBe("project-1");

    const historyLength = window.history.length;
    act(() => screen.getByRole("button", { name: "Switch" }).click());

    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
    // Records of project 1 leave the URL; filters that mean the same in every project stay.
    expect(query().get("project")).toBe("project-2");
    expect(query().has("chip")).toBe(false);
    expect(query().has("cooldown")).toBe(false);
    expect(query().get("date")).toBe("20261101");
    expect(query().get("view")).toBe("2q");
    expect(query().get("task")).toBe("CheckT1");
    // A new history entry, so Back can return to project 1.
    expect(window.history.length).toBe(historyLength + 1);

    // Project 1's answer is not shown while project 2 loads, even when it arrives late.
    expect(screen.getByTestId("chips").textContent).toBe("loading");
    act(() => lateProject1?.resolve("late chips of project-1"));
    await act(async () => {});
    expect(screen.getByTestId("chips").textContent).toBe("loading");

    answer("project-2", "chips of project-2");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-2"));
    // Answers that do not depend on the project are kept.
    expect(screen.getByTestId("projects").textContent).toBe("projects");
    expect(projectListRequests).toBe(1);
  });

  it("selects a project created after the list loaded once the refetched list has it", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1");
    const { rerender } = renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));

    act(() => screen.getByRole("button", { name: "Switch to new" }).click());
    // Until the list has it, the current project stays instead of falling back elsewhere.
    expect(screen.getByTestId("project").textContent).toBe("project-1");
    expect(query().get("project")).toBe("project-1");
    listState.projects = [{ project_id: "project-3", name: "Three" }];
    rerender();

    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-3"));
    expect(query().get("project")).toBe("project-3");
    expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBe("project-3");
  });

  it("keeps a loaded project chosen while a new project was still pending", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1");
    const { rerender } = renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));

    act(() => screen.getByRole("button", { name: "Switch to new" }).click());
    act(() => screen.getByRole("button", { name: "Switch" }).click());
    listState.projects = [{ project_id: "project-3", name: "Three" }];
    await act(async () => rerender());

    expect(screen.getByTestId("project").textContent).toBe("project-2");
    expect(query().get("project")).toBe("project-2");
    expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBe("project-2");
  });

  it("stays on the current project when the requested one never appears", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1");
    const { rerender } = renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));

    await act(async () => screen.getByRole("button", { name: "Switch to new" }).click());
    rerender();

    expect(screen.getByTestId("project").textContent).toBe("project-1");
    expect(query().get("project")).toBe("project-1");
  });

  it("returns to the previous project and its chip with Back", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1&chip=chip-a");
    renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    answer("project-1", "chips of project-1");

    act(() => screen.getByRole("button", { name: "Switch" }).click());
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
    answer("project-2", "chips of project-2");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-2"));

    act(() => window.history.back());
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    expect(query().get("chip")).toBe("chip-a");
    expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBe("project-1");
    // Project 2's list is not shown as project 1's.
    expect(screen.getByTestId("chips").textContent).toBe("loading");
    answer("project-1", "chips of project-1 again");
    await waitFor(() =>
      expect(screen.getByTestId("chips").textContent).toBe("chips of project-1 again"),
    );
  });

  it("keeps the stored project and in-flight queries while auth is still reading the cookie", async () => {
    authState.accessToken = null;
    authState.loading = true;
    window.history.replaceState(null, "", "/chip?project=project-1");
    const { rerender } = renderProvider();
    expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBe("project-1");

    authState.accessToken = "token";
    authState.loading = false;
    rerender();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    // The first request carried the stored project, so it is kept rather than reset and refetched.
    expect(chipRequests).toHaveLength(1);
    answer("project-1", "chips of project-1");
    await waitFor(() => expect(screen.getByTestId("chips").textContent).toBe("chips of project-1"));
  });

  it("forgets the stored project once auth has finished without a token", async () => {
    authState.accessToken = null;
    authState.loading = false;
    renderProvider();
    await waitFor(() => expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBeNull());
  });

  it("waits for the user's default project instead of taking the first listed one", async () => {
    window.localStorage.clear();
    authState.user = null;
    authState.userLoading = true;
    const { rerender } = renderProvider();
    await act(async () => {});
    expect(screen.getByTestId("project").textContent).toBe("none");

    authState.user = { username: "alice", default_project_id: "project-2" };
    authState.userLoading = false;
    rerender();

    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
    expect(query().get("project")).toBe("project-2");
    expect(window.localStorage.getItem(PROJECT_STORAGE_KEY)).toBe("project-2");
  });

  it("reports loading while the first project waits for /auth/me", async () => {
    window.localStorage.clear();
    authState.user = null;
    authState.userLoading = true;
    const { rerender } = renderProvider();
    await act(async () => {});
    // The list has loaded, but without a project yet the tab is not ready to show anything.
    expect(screen.getByTestId("project").textContent).toBe("none");
    expect(screen.getByTestId("loading").textContent).toBe("loading");

    authState.user = { username: "alice", default_project_id: "project-2" };
    authState.userLoading = false;
    rerender();

    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
    expect(screen.getByTestId("loading").textContent).toBe("ready");
  });

  it("falls back to the first project when /auth/me has failed", async () => {
    window.localStorage.clear();
    authState.user = null;
    authState.userLoading = true;
    const { rerender } = renderProvider();
    await act(async () => {});
    expect(screen.getByTestId("project").textContent).toBe("none");
    expect(screen.getByTestId("loading").textContent).toBe("loading");

    // The request failed (a 500 or a network error): no user will come.
    authState.userLoading = false;
    rerender();

    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    expect(screen.getByTestId("loading").textContent).toBe("ready");
    expect(screen.getByTestId("role").textContent).toBe("owner (owner)");
    expect(query().get("project")).toBe("project-1");
  });

  it("keeps this tab's requests on its project when another tab switches", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1");
    const { client, rerender } = renderProvider();
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
    answer("project-1", "chips of project-1");

    // Another tab saves its own choice; only new tabs start from it.
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-2");
    act(() => {
      void client.invalidateQueries({ queryKey: ["/chips"] });
    });
    rerender();

    expect(chipRequests[chipRequests.length - 1]?.project).toBe("project-1");
    expect(screen.getByTestId("project").textContent).toBe("project-1");
  });

  it("takes the role from the user's entry in the project list", async () => {
    window.history.replaceState(null, "", "/chip?project=project-1");
    renderProvider();
    await waitFor(() => expect(screen.getByTestId("role").textContent).toBe("owner (owner)"));

    act(() => screen.getByRole("button", { name: "Switch" }).click());

    await waitFor(() => expect(screen.getByTestId("role").textContent).toBe("viewer"));
  });

  it("puts the project back when a navigation on the same page drops it", async () => {
    window.history.replaceState(null, "", "/settings?project=project-2&tab=agent");
    const { setUrl } = renderProvider("/settings?project=project-2&tab=agent");
    await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));

    // As a link to `/settings?tab=project` would, from Settings.
    window.history.replaceState(null, "", "/settings?tab=project");
    await setUrl("/settings?tab=project");

    await waitFor(() => expect(query().get("project")).toBe("project-2"));
    expect(query().get("tab")).toBe("project");
    expect(screen.getByTestId("project").textContent).toBe("project-2");
  });

  describe("browse-scoped queries", () => {
    const resultKey = (project: string) => scopedQueryKey(project, ["/tasks/task-1/result"]);

    /** Opens project 1 with a cached browse entry for each project and figures of project 1. */
    async function openWithBrowseCache() {
      window.history.replaceState(null, "", "/chip?project=project-1");
      const rendered = renderProvider();
      await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-1"));
      for (const project of ["project-1", "project-2"]) {
        rendered.client.setQueryData(resultKey(project), `result of ${project}`);
      }
      figurePreviewCache.setScope("session-of-alice", "project-1");
      return rendered;
    }

    it("keeps them on a project switch, which resets the unscoped ones", async () => {
      const { client } = await openWithBrowseCache();
      client.setQueryData(["/tasks/task-1/result"], "unscoped result");

      act(() => screen.getByRole("button", { name: "Switch" }).click());
      await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));

      expect(client.getQueryData(["/tasks/task-1/result"])).toBeUndefined();
      expect(client.getQueryData(resultKey("project-1"))).toBe("result of project-1");
      expect(client.getQueryData(resultKey("project-2"))).toBe("result of project-2");
    });

    it("drops them on sign-out and aborts their requests", async () => {
      const { client, rerender } = await openWithBrowseCache();
      let signal: AbortSignal | undefined;
      void client.prefetchQuery({
        queryKey: scopedQueryKey("project-1", ["/executions/exec-1"]),
        queryFn: (context) => {
          signal = context.signal;
          return new Promise<string>(() => undefined);
        },
      });

      authState.accessToken = null;
      authState.user = null;
      rerender();

      await waitFor(() =>
        expect(client.getQueryCache().findAll({ queryKey: ["browse"] })).toEqual([]),
      );
      expect(signal?.aborted).toBe(true);
      expect(figurePreviewCache.scope).toBeNull();
    });

    it("drops them when another user signs in", async () => {
      const { client, rerender } = await openWithBrowseCache();

      authState.user = { username: "bob", default_project_id: null };
      rerender();

      await waitFor(() =>
        expect(client.getQueryCache().findAll({ queryKey: ["browse"] })).toEqual([]),
      );
      expect(figurePreviewCache.scope).toBeNull();
    });

    it("drops those of a project the user can no longer open", async () => {
      const { client, rerender } = await openWithBrowseCache();

      listState.removed = "project-1";
      rerender();

      await waitFor(() => expect(screen.getByTestId("project").textContent).toBe("project-2"));
      expect(client.getQueryState(resultKey("project-1"))).toBeUndefined();
      expect(client.getQueryData(resultKey("project-2"))).toBe("result of project-2");
      expect(figurePreviewCache.scope).toBeNull();
    });
  });
});
