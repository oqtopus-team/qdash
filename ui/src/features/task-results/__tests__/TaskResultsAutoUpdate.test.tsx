import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import type { AxiosAdapter } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { getGetTaskResultQueryKey } from "@/client/task/task";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { scopedQueryKey } from "@/lib/browse/scope";
import type { TaskResultListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { createApiError } from "@/test/apiError";
import { renderAtRoute } from "@/test/router";

import { TaskResultsBrowseView } from "../browse/TaskResultsBrowseView";

const STORAGE_KEY = "qdash_task_results_auto_update";
const POLL_MS = 20_000;
const ROW = 56;

const mocks = vi.hoisted(() => ({ projectId: "project-a" }));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: mocks.projectId }),
  useProjectOptional: () => ({ browseProjectId: mocks.projectId }),
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ accessToken: "session-1" }) }));
vi.mock("@/lib/auth/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/session")>()),
  getAccessToken: () => "session-1",
}));
vi.mock("@/client/task-file/task-file", () => ({
  useGetTaskFileSettings: () => ({ data: undefined }),
  useListTaskInfo: () => ({ data: { data: { tasks: [{ name: "CheckRabi" }] } } }),
}));
vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({ data: { data: { chips: [] } }, isLoading: false, isError: false }),
}));

/** The fake project, newest first. */
let results: TaskResultListItem[];
/** The reported size of the project, when larger than `results`. */
let reportedTotal: number | null;
let listRequests: Record<string, unknown>[];
let figureRequests: string[];
let figuresDown: boolean;
let listDown: boolean;
/** The counts by status the server reports. */
let statusTotals: Record<string, number>;
/** Whether only the chunks of the index fail. */
let indexDown: boolean;
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

function result(index: number, fields: Partial<TaskResultListItem> = {}): TaskResultListItem {
  return {
    task_id: `task-${String(index).padStart(4, "0")}`,
    task_name: "CheckRabi",
    qid: String(index),
    chip_id: "64Q",
    status: "completed",
    execution_id: "20261031-000",
    username: "admin",
    message: "",
    figure_count: 0,
    start_at: new Date(Date.UTC(2026, 9, 31, 10) - index * 60_000).toISOString(),
    elapsed_time: "0:00:12",
    ...fields,
  };
}

const project = (count: number) => Array.from({ length: count }, (_, index) => result(index));
/** Results recorded after every other one so far; the last of them is the newest. */
function record(count: number, fields: Partial<TaskResultListItem> = {}) {
  for (let added = 0; added < count; added += 1) {
    const index = -1 - results.filter(({ task_id }) => task_id.startsWith("new-")).length;
    results = [result(index, { task_id: `new-${-index}`, ...fields }), ...results];
  }
}
const change = (taskId: string, fields: Partial<TaskResultListItem>) => {
  results = results.map((item) => (item.task_id === taskId ? { ...item, ...fields } : item));
};

const fakeAdapter: AxiosAdapter = async (config) => {
  const params: Record<string, unknown> = { ...config.params };
  const respond = (data: unknown) => ({ data, status: 200, statusText: "OK", headers: {}, config });
  if (config.url?.includes("/figures/")) {
    figureRequests.push(config.url);
    if (figuresDown) throw createApiError(500, { detail: "Down" });
    return respond(new Blob(["figure"], { type: "image/png" }));
  }
  listRequests.push(params);
  if (listDown && Number(params.limit) >= 50 && !params.status) {
    throw createApiError(500, { detail: "Down" });
  }
  if (indexDown && params.limit === 500 && !params.status) {
    throw createApiError(500, { detail: "Down" });
  }
  const matches = results.filter((item) => !params.status || item.status === params.status);
  if (params.sort_order === "asc") matches.reverse();
  const previous = matches.findIndex((item) => `after:${item.task_id}` === params.cursor);
  const skip = params.cursor ? previous + 1 : Number(params.skip ?? 0);
  const items = matches.slice(skip, skip + Number(params.limit));
  const isFull = items.length === Number(params.limit);
  const total = params.status ? matches.length : (reportedTotal ?? matches.length);
  return respond({
    items,
    // As the API answers: without counts, the total is the size of the page.
    total: params.include_counts ? total : items.length,
    skip,
    limit: params.limit,
    status_counts: params.include_counts ? statusTotals : {},
    next_cursor: isFull ? `after:${items[items.length - 1].task_id}` : undefined,
  });
};

async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
/** Let the next polls answer, and what follows from them. */
async function poll() {
  await advance(POLL_MS);
  await advance(1);
  await advance(1);
}

async function renderView(search = "") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = (
    <QueryClientProvider client={client}>
      <TaskResultsBrowseView selectedTaskId={null} onSelect={() => undefined} />
    </QueryClientProvider>
  );
  const rendered = await renderAtRoute(view, {
    path: "/task-results",
    url: `/task-results?${search}`,
    validateSearch: (value: Record<string, unknown>) => value,
    searchDefaults: {},
  });
  await advance(50);
  await advance(1);
  return { ...rendered, client, view };
}

const shownTasks = () =>
  [...document.querySelectorAll<HTMLElement>("tr[data-task-id]")].map((row) => row.dataset.taskId);
const rowOf = (taskId: string) => {
  const row = document.querySelector<HTMLElement>(`tr[data-task-id="${taskId}"]`);
  if (!row) throw new Error(`No row for ${taskId}`);
  return row;
};
const thumbnail = (taskId: string) =>
  within(rowOf(taskId)).getByRole("button", { name: /^Figure 1 / });
const scroller = () => {
  const element = screen.getByRole("table", { name: "Task results" }).parentElement;
  if (!element) throw new Error("The table has no scroll container");
  return element;
};
const scrollTo = async (scrollTop: number) => {
  scroller().scrollTop = scrollTop;
  fireEvent.scroll(scroller());
  await advance();
};
const autoButton = () => screen.getByRole("button", { name: "Auto" });
const applyButton = () => screen.queryByRole("button", { name: "Apply updates" });
const pressSpace = () => {
  fireEvent.keyDown(document.body, { key: " " });
  fireEvent.keyUp(document.body, { key: " " });
};
/** Requests other than the two polls, which load a list or a part of one. */
const reloads = () =>
  listRequests.filter(({ limit, status }) => limit !== 20 && !(limit === 500 && status));

beforeEach(() => {
  vi.useFakeTimers();
  mocks.projectId = "project-a";
  AXIOS_INSTANCE.defaults.adapter = fakeAdapter;
  results = project(40);
  reportedTotal = null;
  listRequests = [];
  figureRequests = [];
  figuresDown = false;
  listDown = false;
  statusTotals = { completed: 90, running: 5 };
  indexDown = false;
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:figure");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  figurePreviewCache.setScope(null);
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("merging what the polls find", () => {
  it.each([
    ["a project that fits the first page", 40],
    ["the local index", 600],
  ])("adds new results to %s without loading it again", async (_label, count) => {
    results = project(count);
    await renderView();
    await advance(1);
    const loaded = reloads().length;
    const updatedLabel = () => screen.getByText(/^Updated /).textContent;
    const before = updatedLabel();

    record(2);
    await poll();
    expect(shownTasks().slice(0, 3)).toEqual(["new-2", "new-1", "task-0000"]);
    expect(applyButton()).not.toBeInTheDocument();
    expect(screen.getByText(`Local index · ${count + 2} results`)).toBeInTheDocument();
    expect(screen.getByText(`${count + 2} of ${count + 2}`)).toBeInTheDocument();
    expect(updatedLabel()).not.toBe(before);

    // Earlier additions stay once newer ones push them out of the polled results.
    for (let round = 0; round < 3; round += 1) {
      record(15);
      await poll();
    }
    expect(screen.getByText(`Local index · ${count + 47} results`)).toBeInTheDocument();
    expect(reloads()).toHaveLength(loaded);
  });

  it("updates running results in and beyond the newest ones", async () => {
    change("task-0001", { status: "running" });
    change("task-0030", { status: "running" });
    const { client } = await renderView();
    const loaded = reloads().length;
    const detailKey = (taskId: string) =>
      scopedQueryKey("project-a", getGetTaskResultQueryKey(taskId));
    client.setQueryData(detailKey("task-0001"), "running");
    client.setQueryData(detailKey("task-0002"), "completed");

    change("task-0001", { status: "failed" });
    change("task-0030", { message: "Sweep 3 of 5" });
    await poll();
    expect(within(rowOf("task-0001")).getByText("failed")).toBeInTheDocument();
    await scrollTo(25 * ROW);
    expect(within(rowOf("task-0030")).getByText("Sweep 3 of 5")).toBeInTheDocument();
    expect(reloads()).toHaveLength(loaded);
    // The preview of an updated result reloads with its row.
    expect(client.getQueryState(detailKey("task-0001"))?.isInvalidated).toBe(true);
    expect(client.getQueryState(detailKey("task-0002"))?.isInvalidated).toBe(false);
  });

  it("asks again for failed figures once their result has changed", async () => {
    change("task-0001", { figure_count: 1 });
    change("task-0000", { status: "running" });
    figuresDown = true;
    await renderView();
    const asked = () => figureRequests.filter((url) => url.includes("task-0001")).length;
    expect(asked()).toBe(1);
    figuresDown = false;
    change("task-0000", { status: "completed", figure_count: 1 });
    await poll();
    expect(asked()).toBe(2);
    expect(within(thumbnail("task-0000")).getByRole("presentation")).toBeInTheDocument();
  });

  it("keeps the totals of a list from the server current", async () => {
    results = project(80);
    change("task-0003", { status: "running" });
    reportedTotal = 100_000;
    await renderView();
    const loaded = reloads().length;
    record(2);
    change("task-0003", { status: "completed" });
    await poll();
    expect(screen.getByText(/showing 52 of 100,002/)).toBeInTheDocument();
    expect(screen.getByText("100,002 in project")).toBeInTheDocument();
    const status = within(screen.getByLabelText("Status"));
    expect(status.getByRole("option", { name: "Completed (93)" })).toBeInTheDocument();
    expect(status.getByRole("option", { name: "Running (4)" })).toBeInTheDocument();
    expect(reloads()).toHaveLength(loaded);
  });

  it("adds new results to an oldest-first list only once its end is loaded", async () => {
    results = project(80);
    reportedTotal = 100_000;
    await renderView("sort=oldest");
    record(1);
    await poll();
    expect(screen.getByText(/showing 50 of 100,001/)).toBeInTheDocument();
    await scrollTo(45 * ROW);
    expect(shownTasks()).not.toContain("new-1");

    const load = screen.queryByRole("button", { name: "Load more results" });
    if (load) fireEvent.click(load);
    await advance(1);
    await scrollTo(75 * ROW);
    expect(shownTasks().slice(-2)).toEqual(["task-0000", "new-1"]);
    expect(screen.getByText(/showing 81 of 100,001/)).toBeInTheDocument();
  });

  it("keeps merged results out of other projects and shows them again on return", async () => {
    const { rerender, view } = await renderView();
    record(1);
    await poll();
    expect(shownTasks()[0]).toBe("new-1");

    results = project(3);
    mocks.projectId = "project-b";
    rerender(<div>{view}</div>);
    await advance(50);
    expect(shownTasks()).toEqual(["task-0000", "task-0001", "task-0002"]);
    mocks.projectId = "project-a";
    rerender(view);
    expect(shownTasks()[0]).toBe("new-1");
  });
});

describe("loading the list again", () => {
  it("fills the gap when more results arrived than a poll holds", async () => {
    results = project(10);
    await renderView();
    const loaded = reloads().length;
    record(25);
    await poll();
    expect(reloads()).toHaveLength(loaded + 1);
    await poll();
    expect(screen.getByRole("table", { name: "Task results" })).toHaveAttribute(
      "aria-rowcount",
      "36",
    );
  });

  it("loads the outcome of a running result that ended outside the newest ones", async () => {
    change("task-0030", { status: "running" });
    await renderView();
    await poll();
    const loaded = reloads().length;
    change("task-0030", { status: "failed" });
    await poll();
    await scrollTo(25 * ROW);
    expect(within(rowOf("task-0030")).getByText("failed")).toBeInTheDocument();
    expect(reloads()).toHaveLength(loaded + 1);
    await poll();
    expect(reloads()).toHaveLength(loaded + 1);
  });

  it("tries a reload that failed again with the next poll, not at once", async () => {
    results = project(10);
    await renderView();
    const loaded = reloads().length;
    listDown = true;
    record(25);
    await poll();
    await advance(5_000);
    expect(reloads()).toHaveLength(loaded + 1);
    expect(screen.getByText(/Could not refresh task results/)).toBeInTheDocument();
    listDown = false;
    await poll();
    expect(reloads()).toHaveLength(loaded + 2);
    expect(shownTasks()[0]).toBe("new-25");
  });
});

describe("a reload of which only a part succeeds", () => {
  it.each([
    ["more results than a poll holds", () => record(25)],
    ["a running result that ended", () => change("task-0300", { status: "failed" })],
  ])("waits for the next poll after %s", async (_label, happen) => {
    results = project(600);
    change("task-0300", { status: "running" });
    await renderView();
    await advance(1);
    await poll();
    const loaded = reloads().length;

    // The first page answers, so its newest results are newer than the index on screen.
    indexDown = true;
    happen();
    await poll();
    await advance(10_000);
    expect(
      reloads()
        .slice(loaded)
        .map(({ limit }) => limit),
    ).toEqual([50, 500]);
    expect(screen.getByText(/Could not refresh task results/)).toBeInTheDocument();

    indexDown = false;
    await advance(10_000);
    for (let chunk = 0; chunk < 4; chunk += 1) await advance(1);
    expect(screen.queryByText(/Could not refresh task results/)).not.toBeInTheDocument();
    expect(screen.getByText(`Local index · ${results.length} results`)).toBeInTheDocument();
    const settled = reloads().length;
    await poll();
    expect(reloads()).toHaveLength(settled);
  });
});

describe("totals of a large project", () => {
  const settle = async () => {
    await advance(250);
    await advance(1);
  };
  const chooseStatus = async (value: string) => {
    fireEvent.change(screen.getByLabelText("Status"), { target: { value } });
    await settle();
  };
  const chooseOldest = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Started / Duration" }));
    await settle();
  };

  it.each([
    ["that a poll merged", true],
    ["that the filtered list brought first", false],
  ])("keep the additions %s when the filters change", async (_label, polled) => {
    results = project(6_000);
    await renderView();
    record(2);
    if (polled) await poll();
    await chooseStatus("completed");
    expect(screen.getByText(/showing 50 of 6,002/)).toBeInTheDocument();
    expect(screen.getByText("6,002 in project")).toBeInTheDocument();
    // No result fails, so only what was seen before tells the project's size.
    await chooseStatus("failed");
    expect(screen.getByText("0 of 6,002")).toBeInTheDocument();
    await chooseStatus("all");
    expect(screen.getByText("6,002 in project")).toBeInTheDocument();
    await poll();
    expect(shownTasks()[0]).toBe("new-2");
    expect(screen.getByText(/showing 52 of 6,002/)).toBeInTheDocument();
    expect(screen.getByText("6,002 in project")).toBeInTheDocument();
  });

  it("do not count merged results twice in an oldest-first list opened later", async () => {
    results = project(6_000);
    await renderView();
    record(2);
    await poll();
    await chooseOldest();
    await poll();
    expect(screen.getByText(/showing 50 of 6,002/)).toBeInTheDocument();
    expect(screen.getByText("6,002 in project")).toBeInTheDocument();
    record(1);
    await poll();
    expect(screen.getByText(/showing 50 of 6,003/)).toBeInTheDocument();
    expect(screen.getByText("6,003 in project")).toBeInTheDocument();
  });

  it.each([
    ["the whole project", ""],
    ["one status", "status=completed"],
  ])(
    "do not count twice what an oldest-first list of %s counted before a poll",
    async (_label, search) => {
      // The results are recorded as time passes, as their times tell for a filtered list.
      vi.setSystemTime(Date.UTC(2026, 9, 31, 10, 0, 30));
      results = project(6_000);
      await renderView(search);
      statusTotals = { completed: 6_002 };
      record(2, { start_at: new Date().toISOString() });
      await chooseOldest();
      const expectTotal = (total: string) => {
        expect(screen.getByText(new RegExp(`showing 50 of ${total} `))).toBeInTheDocument();
        expect(screen.getByText(`${total} in project`)).toBeInTheDocument();
        expect(screen.getByRole("option", { name: `Completed (${total})` })).toBeInTheDocument();
      };
      expectTotal("6,002");
      for (let round = 0; round < 2; round += 1) {
        await poll();
        expectTotal("6,002");
      }
      record(1, { start_at: new Date().toISOString() });
      await poll();
      expectTotal("6,003");
    },
  );

  it("count results that the last page of an oldest-first list brings before a poll", async () => {
    results = project(5_051);
    await renderView("sort=oldest");
    const loadMore = async () => {
      const more = screen.queryByRole("button", { name: "Load more results" });
      if (more) fireEvent.click(more);
      await advance(1);
    };
    while (!screen.queryByText(/showing 5,050 of 5,051/)) await loadMore();
    record(2);
    await loadMore();
    const expectTotal = (total: string) => {
      expect(screen.getByText(`Server filtered · ${total} results`)).toBeInTheDocument();
      expect(screen.getByText(`${total} of ${total}`)).toBeInTheDocument();
      expect(screen.getByRole("option", { name: `Completed (${total})` })).toBeInTheDocument();
    };
    expectTotal("5,053");
    await poll();
    expectTotal("5,053");
    record(1);
    await poll();
    expectTotal("5,054");
  });
});

describe("what the user looks at", () => {
  it("stays in place while results are added above it", async () => {
    results = project(200);
    await renderView();
    for (let chunk = 0; chunk < 3; chunk += 1) await advance(1);
    await scrollTo(100 * ROW + 8);
    record(3);
    await poll();
    expect(scroller().scrollTop).toBe(103 * ROW + 8);
    expect(shownTasks()).toContain("task-0100");
    record(2);
    await poll();
    expect(scroller().scrollTop).toBe(105 * ROW + 8);

    await scrollTo(0);
    expect(shownTasks()[0]).toBe("new-5");
    record(1);
    await poll();
    expect(scroller().scrollTop).toBe(0);
    expect(shownTasks()[0]).toBe("new-6");
  });

  it.each([
    ["pointer", fireEvent.mouseEnter, fireEvent.mouseLeave],
    ["focus", fireEvent.focus, fireEvent.blur],
    ["Space", pressSpace, pressSpace],
  ])("does not move while a figure is enlarged by %s", async (_label, open, close) => {
    change("task-0002", { figure_count: 1 });
    await renderView();
    for (let move = 0; move < 3; move += 1) fireEvent.keyDown(document.body, { key: "j" });
    open(thumbnail("task-0002"));
    record(2);
    await poll();
    expect(screen.getByTestId("figure-hover-preview")).toBeInTheDocument();
    expect(shownTasks()[0]).toBe("task-0000");
    expect(applyButton()).not.toBeInTheDocument();

    const asked = listRequests.length;
    close(thumbnail("task-0002"));
    await advance(1);
    expect(shownTasks().slice(0, 3)).toEqual(["new-2", "new-1", "task-0000"]);
    expect(listRequests).toHaveLength(asked);
  });
});

describe("the Auto button", () => {
  it("is on by default and offers updates instead once it is off", async () => {
    const { unmount } = await renderView();
    expect(autoButton()).toHaveAttribute("aria-pressed", "true");
    record(1);
    await poll();
    fireEvent.click(autoButton());
    expect(autoButton()).toHaveAttribute("aria-pressed", "false");
    // What was merged stays.
    expect(shownTasks()[0]).toBe("new-1");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("false");

    record(1);
    await poll();
    expect(shownTasks()[0]).toBe("new-1");
    expect(screen.getByText("1 new")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Apply updates" }));
    await advance(100);
    expect(shownTasks()[0]).toBe("new-2");
    expect(applyButton()).not.toBeInTheDocument();
    unmount();

    await renderView();
    expect(autoButton()).toHaveAttribute("aria-pressed", "false");
    record(1);
    await poll();
    expect(applyButton()).toBeInTheDocument();
    // Turning it on applies what is on offer.
    fireEvent.click(autoButton());
    await advance(1);
    expect(shownTasks()[0]).toBe("new-3");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("true");
  });

  it("works where the browser denies storage", async () => {
    const denied = () => {
      throw new DOMException("The operation is insecure.", "SecurityError");
    };
    // The session module reads its project outside this view.
    const getItem = (key: string) => (key.startsWith("qdash_task_results") ? denied() : null);
    const storage = { getItem, setItem: denied, removeItem: denied };
    vi.stubGlobal("localStorage", storage);
    vi.stubGlobal("sessionStorage", storage);
    const { unmount } = await renderView();
    expect(autoButton()).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(autoButton());
    expect(autoButton()).toHaveAttribute("aria-pressed", "false");
    await scrollTo(10 * ROW);
    expect(() => window.dispatchEvent(new Event("pagehide"))).not.toThrow();
    expect(unmount).not.toThrow();
  });

  it("has no blocking accessibility violations", async () => {
    await renderView();
    vi.useRealTimers();
    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});
