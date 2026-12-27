import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import type { AxiosAdapter } from "axios";
import { afterEach, beforeEach, expect, it, vi } from "vite-plus/test";

import { getGetTaskResultQueryKey } from "@/client/task/task";
import { AuthProvider, useAuth } from "@/contexts/AuthContext";
import { ProjectProvider, useProject } from "@/contexts/ProjectContext";
import { useBrowseExecution, useBrowseTaskResult } from "@/hooks/useBrowseQueries";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { scopedQueryKey } from "@/lib/browse/scope";
import { createApiError } from "@/test/apiError";
import { renderWithRouter } from "@/test/router";

/*
 * The real auth and project providers over a faked network, so what a page asks for, and under
 * which session and project, is what the app would send.
 */

const PROJECT_STORAGE_KEY = "qdash_current_project_id";

/** What each session token stands for. */
const SESSIONS: Record<string, { username: string; projects: string[] }> = {
  "alice-token": { username: "alice", projects: ["project-a", "project-b"] },
  "bob-token": { username: "bob", projects: ["project-b"] },
};

interface TaskRequest {
  project: string;
  token: string;
  signal: AbortSignal;
}

let taskRequests: TaskRequest[];
/** Holds the project list back until the test releases it. */
let projectList: Promise<void>;
/** Task results that never answer, by project. */
let hangingProjects: Set<string>;
let client: QueryClient;
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

const adapter: AxiosAdapter = async (config) => {
  const token = String(config.headers.get("Authorization")).replace("Bearer ", "");
  const respond = (data: unknown) => ({ data, status: 200, statusText: "OK", headers: {}, config });
  const session = SESSIONS[token];
  if (!session) throw createApiError(401, { detail: "Signed out" });
  if (config.url === "/auth/me") {
    return respond({ username: session.username, default_project_id: session.projects[0] });
  }
  if (config.url === "/projects") {
    await projectList;
    return respond({
      projects: session.projects.map((id) => ({ project_id: id, name: id, role: "owner" })),
    });
  }
  const project = String(config.headers.get("X-Project-Id"));
  if (config.url === "/executions/exec-1") return respond({ chip_id: `chip of ${project}` });
  taskRequests.push({ project, token, signal: config.signal as AbortSignal });
  if (hangingProjects.has(project)) await new Promise(() => undefined);
  return respond({ task_id: "task-1", status: "completed", task_name: `${project} by ${token}` });
};

/** The page of the current path, which asks for the task result its last segment names. */
function Page() {
  const pathname = useLocation({ select: (location) => location.pathname });
  return <TaskPage key={pathname} taskId={pathname.split("/").pop() ?? ""} />;
}

function TaskPage({ taskId }: { taskId: string }) {
  const { username } = useAuth();
  const { projectId, switchProject } = useProject();
  const { data, isLoading } = useBrowseTaskResult(taskId);
  const execution = useBrowseExecution("exec-1");
  return (
    <div>
      <p data-testid="user">{username ?? "nobody"}</p>
      <p data-testid="project">{projectId ?? "none"}</p>
      <p data-testid="result">{isLoading ? "loading" : (data?.data.task_name ?? "nothing")}</p>
      <p data-testid="execution">
        {execution.isLoading ? "loading" : (execution.data?.data.chip_id ?? "nothing")}
      </p>
      <button type="button" onClick={() => switchProject("project-b")}>
        Switch
      </button>
    </div>
  );
}

const text = (id: string) => screen.getByTestId(id).textContent;
const taskKey = (project: string) => scopedQueryKey(project, getGetTaskResultQueryKey("task-1"));
const setCookie = (token: string) => {
  document.cookie = `access_token=${token}; path=/`;
};
const clearCookie = () => {
  document.cookie = "access_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
};
const focusWindow = () => act(() => void window.dispatchEvent(new Event("focus")));

function openPage(url = "/task-results/task-1") {
  window.history.replaceState(null, "", url);
  return renderWithRouter(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <ProjectProvider>
          <Page />
        </ProjectProvider>
      </AuthProvider>
    </QueryClientProvider>,
    { url },
  );
}

beforeEach(() => {
  taskRequests = [];
  projectList = Promise.resolve();
  hangingProjects = new Set();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  AXIOS_INSTANCE.defaults.adapter = adapter;
  localStorage.setItem(PROJECT_STORAGE_KEY, "project-a");
  setCookie("alice-token");
});

afterEach(() => {
  cleanup();
  client.clear();
  figurePreviewCache.setScope(null);
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  setActiveProjectId(null);
  localStorage.clear();
  clearCookie();
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
});

it("starts on the saved project before the project list has loaded", async () => {
  projectList = new Promise(() => undefined);
  openPage();
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  expect(text("project")).toBe("none");
});

it("never asks for the saved project when the URL names another one", async () => {
  let release = () => {};
  projectList = new Promise((resolve) => (release = resolve));
  openPage("/task-results/task-1?project=project-b");
  await waitFor(() => expect(text("user")).toBe("alice"));
  expect(text("result")).toBe("loading");
  expect(taskRequests).toEqual([]);

  await act(async () => release());

  await waitFor(() => expect(text("result")).toBe("project-b by alice-token"));
  expect(taskRequests.map(({ project }) => project)).toEqual(["project-b"]);
  expect(client.getQueryState(taskKey("project-a"))).toBeUndefined();
});

it("falls back to an accessible project when the URL names one the user cannot open", async () => {
  openPage("/task-results/task-1?project=project-x");
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  expect(taskRequests.map(({ project }) => project)).toEqual(["project-a"]);
});

it("follows a link to another project on the same page", async () => {
  const { setUrl } = openPage("/task-results/task-1?project=project-a");
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));

  window.history.pushState(null, "", "/task-results/task-1?project=project-b");
  await setUrl("/task-results/task-1?project=project-b");

  await waitFor(() => expect(text("result")).toBe("project-b by alice-token"));
  expect(text("project")).toBe("project-b");
});

it("opens another page in the project its link names, and asks for nothing else there", async () => {
  const { setUrl } = openPage("/task-results?project=project-a");
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  taskRequests = [];

  window.history.pushState(null, "", "/task-results/t1?project=project-b");
  await setUrl("/task-results/t1?project=project-b");

  await waitFor(() => expect(text("result")).toBe("project-b by alice-token"));
  expect(text("project")).toBe("project-b");
  expect(window.location.pathname + window.location.search).toBe(
    "/task-results/t1?project=project-b",
  );
  expect(taskRequests.map(({ project }) => project)).toEqual(["project-b"]);
});

it("puts the project back in the URL of a page whose link names none", async () => {
  const { setUrl } = openPage("/task-results?project=project-a");
  await waitFor(() => expect(text("project")).toBe("project-a"));

  window.history.pushState(null, "", "/task-results/t1");
  await setUrl("/task-results/t1");

  await waitFor(() => expect(window.location.search).toBe("?project=project-a"));
  expect(text("project")).toBe("project-a");
});

it("shows nothing cached under a key of no project while the project is pending", async () => {
  projectList = new Promise(() => undefined);
  client.setQueryData(["/tasks/task-1/result"], { data: { task_name: "of another project" } });
  client.setQueryData(["/executions/exec-1"], { data: { chip_id: "chip of another project" } });
  openPage("/task-results/task-1?project=project-b");
  await waitFor(() => expect(text("user")).toBe("alice"));
  expect(text("result")).toBe("loading");
  expect(text("execution")).toBe("loading");
});

it("drops the saved project's answers when the first project list leaves it out", async () => {
  setCookie("bob-token");
  let release = () => {};
  projectList = new Promise((resolve) => (release = resolve));
  hangingProjects.add("project-a");
  openPage();
  await waitFor(() => expect(taskRequests).toHaveLength(1));
  client.setQueryData(scopedQueryKey("project-a", ["/executions/exec-2"]), "cached");
  figurePreviewCache.setScope("scope", "project-a");

  await act(async () => release());

  await waitFor(() => expect(text("result")).toBe("project-b by bob-token"));
  expect(taskRequests[0].signal.aborted).toBe(true);
  expect(client.getQueryCache().findAll({ queryKey: ["browse", "project-a"] })).toEqual([]);
  expect(figurePreviewCache.scope).toBeNull();
  expect(taskRequests.map(({ project }) => project)).toEqual(["project-a", "project-b"]);
});

it("drops everything of the previous session when another tab signs someone else in", async () => {
  openPage();
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  void client.prefetchQuery({
    queryKey: scopedQueryKey("project-b", ["/executions/exec-1"]),
    queryFn: () => new Promise<string>(() => undefined),
  });
  figurePreviewCache.setScope("scope-of-alice", "project-a");
  let release = () => {};
  projectList = new Promise((resolve) => (release = resolve));

  setCookie("bob-token");
  // Nothing changes until the tab is used again.
  expect(text("result")).toBe("project-a by alice-token");
  focusWindow();

  expect(client.getQueryCache().findAll({ queryKey: ["browse"] })).toEqual([]);
  expect(figurePreviewCache.scope).toBeNull();
  expect(text("result")).toBe("loading");
  await waitFor(() => expect(text("user")).toBe("bob"));
  // Bob's memberships are still unknown, so the saved project is not asked for with his session.
  expect(text("project")).toBe("none");
  expect(taskRequests.filter(({ token }) => token === "bob-token")).toEqual([]);

  await act(async () => release());

  await waitFor(() => expect(text("result")).toBe("project-b by bob-token"));
  expect(taskRequests.map(({ project, token }) => [project, token])).toEqual([
    ["project-a", "alice-token"],
    ["project-b", "bob-token"],
  ]);
});

it("drops the session when another tab signs out, and starts afresh with the next one", async () => {
  const { navigate } = openPage();
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));

  clearCookie();
  act(() => void document.dispatchEvent(new Event("visibilitychange")));

  await waitFor(() => expect(text("user")).toBe("nobody"));
  expect(navigate).toHaveBeenCalledWith({ to: "/login", replace: true });
  expect(
    client
      .getQueryCache()
      .findAll({ queryKey: ["browse"] })
      .filter((q) => q.state.data),
  ).toEqual([]);
  expect(client.getQueryData(["/projects"])).toBeUndefined();
  expect(client.getQueryData(["/auth/me"])).toBeUndefined();

  setCookie("bob-token");
  focusWindow();
  await waitFor(() => expect(text("result")).toBe("project-b by bob-token"));
  expect(text("user")).toBe("bob");
  expect(
    taskRequests.filter(({ project, token }) => project === "project-a" && token === "bob-token"),
  ).toEqual([]);
});

it("shows a project again without a request when the user switches back to it", async () => {
  openPage();
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  act(() => screen.getByRole("button", { name: "Switch" }).click());
  await waitFor(() => expect(text("result")).toBe("project-b by alice-token"));

  act(() => window.history.back());
  await waitFor(() => expect(text("project")).toBe("project-a"));
  expect(text("result")).toBe("project-a by alice-token");
  expect(taskRequests).toHaveLength(2);
});

it("keeps the cache when the window regains focus with the same session", async () => {
  openPage();
  await waitFor(() => expect(text("project")).toBe("project-a"));
  await waitFor(() => expect(text("result")).toBe("project-a by alice-token"));
  focusWindow();
  expect(text("result")).toBe("project-a by alice-token");
  expect(client.getQueryData(taskKey("project-a"))).toBeDefined();
  expect(taskRequests).toHaveLength(1);
});
