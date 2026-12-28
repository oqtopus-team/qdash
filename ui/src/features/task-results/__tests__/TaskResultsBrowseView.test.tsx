import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, renderHook, screen, within } from "@testing-library/react";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { getListTaskResultsQueryKey } from "@/client/task-result/task-result";
import { getGetTaskResultQueryKey } from "@/client/task/task";
import { scopedQueryKey } from "@/lib/browse/scope";
import { figurePreviewCache } from "@/lib/browse/figureRenditionLoader";
import { DEFAULT_CRITERIA } from "@/features/task-results/browse/taskResultsFilter";
import { useTaskResultsIndex } from "@/features/task-results/browse/useTaskResultsIndex";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";
import type { TaskResultListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { createApiError } from "@/test/apiError";
import { renderAtRoute } from "@/test/router";

import { TaskResultsPageContent } from "../TaskResultsPageContent";

const mocks = vi.hoisted(() => ({
  projectId: "project-a" as string | null,
  accessToken: "session-1",
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: mocks.projectId }),
  useProjectOptional: () => ({ browseProjectId: mocks.projectId }),
}));
vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ accessToken: mocks.accessToken }),
}));
vi.mock("@/lib/auth/session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/session")>()),
  getAccessToken: () => mocks.accessToken,
}));
vi.mock("@/client/task-file/task-file", () => ({
  useGetTaskFileSettings: () => ({ data: undefined }),
  useListTaskInfo: () => ({
    data: { data: { tasks: [{ name: "CheckRabi" }, { name: "CheckT1" }] } },
  }),
}));
vi.mock("@/client/execution/execution", () => ({
  useListExecutions: () => ({ data: undefined, isLoading: false }),
}));
vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: { data: { chips: [{ chip_id: "64Q", activity_status: "active" }] } },
    isLoading: false,
    isError: false,
  }),
}));
vi.mock("@/features/task-results/TaskResultPreviewSidebar", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/features/task-results/TaskResultPreviewSidebar")>();
  return {
    ...actual,
    TaskResultPreviewSidebar: ({
      taskId,
      onClose,
    }: {
      taskId: string | null;
      onClose: () => void;
    }) =>
      taskId ? (
        <div data-testid="sidebar">
          {taskId}
          <button type="button" onClick={onClose}>
            Close sidebar
          </button>
        </div>
      ) : null,
  };
});

/** The fake project: what the list and figure endpoints answer from. */
let results: TaskResultListItem[];
/** The reported size of the project, when larger than `results`. */
let reportedTotal: number | null;
let listRequests: Record<string, unknown>[];
/** The project each list request named, in the same order. */
let listProjects: unknown[];
let figureRequests: string[];
/** The project each figure request named, in the same order. */
let figureProjects: unknown[];
/** Whether the figure endpoint fails. */
let figuresDown: boolean;
/** Whether a full page names where the next one starts. */
let namesCursors: boolean;
/** The offsets whose page fails. */
let failingSkips: Set<number>;
/** Answers held back until the test releases them, by figure request. */
let heldFigures: Map<string, (blob: Blob) => void>;
let holdFigures: boolean;
/** Resolves when the test lets the index chunks past the first one through. */
let laterChunks: Promise<void>;
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

function result(index: number, fields: Partial<TaskResultListItem> = {}): TaskResultListItem {
  return {
    task_id: `task-${String(index).padStart(4, "0")}`,
    task_name: index % 2 === 0 ? "CheckRabi" : "CheckT1",
    qid: String(index),
    chip_id: "64Q",
    status: index % 3 === 0 ? "failed" : "completed",
    execution_id: `20261031-${String(index % 5).padStart(3, "0")}`,
    username: "admin",
    message: index % 3 === 0 ? "Fit did not converge" : "",
    figure_count: 0,
    start_at: new Date(Date.UTC(2026, 9, 31, 10) - index * 60_000).toISOString(),
    elapsed_time: "0:00:12",
    ...fields,
  };
}

const fakeAdapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
  const params: Record<string, unknown> = { ...config.params };
  const respond = (data: unknown) => ({ data, status: 200, statusText: "OK", headers: {}, config });
  const figurePath = /^\/task-results\/(.+)\/figures\/(\d+)$/.exec(config.url ?? "");
  if (figurePath) {
    const [, taskId, figureIndex] = figurePath;
    const name = `${taskId}/${figureIndex}/${String(params.variant)}`;
    figureRequests.push(name);
    figureProjects.push(config.headers.get("X-Project-Id"));
    if (figuresDown) throw createApiError(500, { detail: "Down" });
    if (taskId === "task-gone") throw createApiError(404, { detail: "Not found" });
    if (holdFigures) {
      return respond(await new Promise<Blob>((resolve) => heldFigures.set(name, resolve)));
    }
    return respond(new Blob([name], { type: "image/png" }));
  }

  listRequests.push(params);
  listProjects.push(config.headers.get("X-Project-Id"));
  const matches = results.filter(
    (item) =>
      (!params.status || item.status === params.status) &&
      (!params.qid || item.qid === params.qid) &&
      (!params.execution_id || item.execution_id === params.execution_id) &&
      (!params.task_name || item.task_name === params.task_name),
  );
  if (params.sort_order === "asc") matches.reverse();
  // A cursor names the last result of the page before.
  const previous = matches.findIndex((item) => `after:${item.task_id}` === params.cursor);
  const skip = params.cursor ? previous + 1 : Number(params.skip ?? 0);
  if (skip > 0) await laterChunks;
  if (failingSkips.has(skip)) throw createApiError(500, { detail: "Down" });
  const items = matches.slice(skip, skip + Number(params.limit));
  const unfiltered = matches.length === results.length;
  const isFull = items.length === Number(params.limit);
  const next_cursor =
    namesCursors && isFull ? `after:${items[items.length - 1].task_id}` : undefined;
  return respond({
    items,
    total: params.include_counts
      ? unfiltered && reportedTotal !== null
        ? reportedTotal
        : matches.length
      : items.length,
    skip,
    limit: params.limit,
    status_counts: params.include_counts ? { failed: 1, completed: 2 } : {},
    next_cursor,
  });
};

/** Let timers of up to `ms` and the answers they lead to run. */
async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function renderPage(search = "view=compact") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const page = (
    <QueryClientProvider client={client}>
      <TaskResultsPageContent />
    </QueryClientProvider>
  );
  const rendered = await renderAtRoute(page, {
    path: "/task-results",
    url: `/task-results?${search}`,
    validateSearch: (value: Record<string, unknown>) => value,
    searchDefaults: {},
  });
  await advance(50);
  return { ...rendered, client, page };
}

const shownTasks = () =>
  [...document.querySelectorAll<HTMLElement>("tr[data-task-id]")].map((row) => row.dataset.taskId);
const rowOf = (taskId: string) => {
  const row = document.querySelector<HTMLElement>(`tr[data-task-id="${taskId}"]`);
  if (!row) throw new Error(`No row for ${taskId}`);
  return row;
};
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
const thumbnails = (taskId: string) =>
  within(rowOf(taskId)).getAllByRole("button", { name: /^Figure / });
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
/** Offer updates instead of merging them, as this browser chose earlier. */
const turnAutoUpdateOff = () => localStorage.setItem("qdash_task_results_auto_update", "false");
const sortByStart = () =>
  fireEvent.click(screen.getByRole("button", { name: "Started / Duration" }));
const lastSearch = (urlUpdates: { searchStr: string }[]) =>
  new URLSearchParams(urlUpdates[urlUpdates.length - 1].searchStr);

beforeEach(() => {
  vi.useFakeTimers();
  mocks.projectId = "project-a";
  mocks.accessToken = "session-1";
  AXIOS_INSTANCE.defaults.adapter = fakeAdapter;
  results = Array.from({ length: 6 }, (_, index) => result(index));
  reportedTotal = null;
  listRequests = [];
  listProjects = [];
  figureRequests = [];
  figureProjects = [];
  figuresDown = false;
  namesCursors = true;
  failingSkips = new Set();
  heldFigures = new Map();
  holdFigures = false;
  laterChunks = Promise.resolve();
  let created = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:${(created += 1)}`);
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  figurePreviewCache.setScope(null);
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("view toggle", () => {
  it("opens the compact view by default, listed first", async () => {
    await renderPage("");
    const views = within(screen.getByRole("group", { name: "View" })).getAllByRole("button");
    expect(
      views.map((button) => [button.textContent, button.getAttribute("aria-pressed")]),
    ).toEqual([
      ["Compact preview", "true"],
      ["Classic", "false"],
    ]);
    expect(shownTasks()).toHaveLength(6);
    expect(screen.queryByRole("button", { name: "Apply" })).not.toBeInTheDocument();
  });

  it("keeps every filter, and the focus, when the view changes", async () => {
    const filters =
      "status=failed&chip_id=64Q&task_name=CheckRabi&qid=0&execution_id=20261031-000&username=admin" +
      "&message_contains=fit&start_from=2026-10-01T00%3A00%3A00.000Z&include=rabi&exclude=t1&sort=oldest";
    const { urlUpdates } = await renderPage(`${filters}&view=classic`);
    expect(screen.getByRole("button", { name: "Classic" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent(/apply only in Compact preview/);

    const compact = screen.getByRole("button", { name: "Compact preview" });
    compact.focus();
    fireEvent.click(compact);
    await advance(50);
    expect(compact).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Apply" })).not.toBeInTheDocument();
    expect(shownTasks()).toEqual(["task-0000"]);
    const search = lastSearch(urlUpdates);
    expect(search.get("view")).toBe("compact");
    search.delete("view");
    expect(search.toString()).toBe(new URLSearchParams(filters).toString());
    expect(urlUpdates.every(({ history }) => history === "replace")).toBe(true);
  });

  it("remembers the chosen view for links that name none, and lets the URL override it", async () => {
    localStorage.setItem("qdash_task_results_view_mode", "classic");
    await renderPage("");
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    cleanup();

    await renderPage("view=compact");
    expect(screen.getByLabelText("Include")).toBeInTheDocument();
  });
});

describe("sorting by start time", () => {
  it("switches between newest and oldest first from the column header", async () => {
    const { urlUpdates } = await renderPage();
    const header = screen.getByRole("columnheader", { name: "Started / Duration" });
    const button = within(header).getByRole("button");
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(button).toHaveAttribute("title", "Newest first — click to sort oldest first");
    expect(document.querySelectorAll("th[aria-sort]")).toHaveLength(1);

    button.focus();
    fireEvent.click(button);
    expect(header).toHaveAttribute("aria-sort", "ascending");
    expect(button).toHaveAttribute("title", "Oldest first — click to sort newest first");
    expect(button).toHaveFocus();
    expect(shownTasks()[0]).toBe("task-0005");
    await advance();
    expect(lastSearch(urlUpdates).get("sort")).toBe("oldest");

    fireEvent.click(button);
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(shownTasks()[0]).toBe("task-0000");
    await advance();
    expect(lastSearch(urlUpdates).has("sort")).toBe(false);
  });
});

describe("compact layout", () => {
  it("keeps the actions and the status line in one row below the filters", async () => {
    await renderPage("view=compact&username=admin");
    const toolbar = screen.getByTestId("browse-status-line").parentElement;
    if (!toolbar) throw new Error("The status line has no toolbar");
    const names = within(toolbar)
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual([
      "More filters1",
      "Clear user filterUser: admin",
      "Clear all",
      "Auto",
      "Refresh",
    ]);
    // The further filters open between the toolbar and the table.
    expect(toolbar.nextElementSibling).toHaveAttribute("id", "task-results-browse-more");
    expect(screen.queryByRole("group", { name: "Status" })).not.toBeInTheDocument();
  });

  it("gives the table all the height the controls leave", async () => {
    await renderPage();
    const view = screen.getByRole("region", { name: "Compact preview" });
    expect(scroller().parentElement).toBe(view);
    expect(scroller()).toHaveClass("flex-1", "min-h-80", "overflow-auto");
    expect(view).toHaveClass("flex", "min-h-0", "flex-1", "flex-col");
    expect(view.parentElement).toHaveClass("flex", "min-h-0", "flex-1", "flex-col");
    expect(view.parentElement).not.toHaveClass("max-w-[1600px]");
    const page = view.parentElement?.parentElement;
    expect(page).toHaveClass("flex", "h-full", "flex-col");
    expect(page?.className).toContain("--agent-tab-inset");
    expect(page).not.toHaveClass("min-h-screen");
  });

  it("leaves the Classic page as tall as its content", async () => {
    await renderPage("view=classic");
    const content = screen.getByRole("heading", { name: "Task Results" }).closest(".mx-auto");
    expect(content).toHaveClass("max-w-[1600px]");
    expect(content?.parentElement).toHaveClass("min-h-screen");
  });
});

describe("keyboard", () => {
  it("focuses Include with /, where letters no longer move the cursor", async () => {
    await renderPage();
    const include = screen.getByLabelText("Include");
    expect(include).toHaveAttribute("aria-keyshortcuts", "/");
    vi.spyOn(include, "getClientRects").mockReturnValue(
      Object.assign([new DOMRect(0, 0, 10, 10)], { item: () => null }),
    );
    fireEvent.keyDown(document.body, { key: "/" });
    expect(include).toHaveFocus();
    fireEvent.keyDown(include, { key: "j" });
    expect(document.querySelector("[data-active]")).toBeNull();
  });

  it("moves through the results and opens one", async () => {
    await renderPage();
    fireEvent.keyDown(document.body, { key: "j" });
    fireEvent.keyDown(document.body, { key: "j" });
    expect(rowOf("task-0001")).toHaveAttribute("data-active", "true");
    fireEvent.keyDown(document.body, { key: "Enter" });
    expect(screen.getByTestId("sidebar")).toHaveTextContent("task-0001");
  });
});

describe("live filters", () => {
  it("filters the local index as the user types, without requests or an Apply button", async () => {
    results = Array.from({ length: 60 }, (_, index) => result(index));
    const { urlUpdates } = await renderPage();
    expect(screen.getByText("Local index · 60 results")).toBeInTheDocument();
    const loaded = listRequests.length;

    // A target matches as a whole, as it does on the server.
    type("QID", "5");
    expect(shownTasks()).toEqual(["task-0005"]);
    type("QID", "");
    type("Include", "converge 005");
    expect(shownTasks()).toEqual(["task-0051", "task-0054", "task-0057"]);
    type("Exclude", "t1");
    expect(shownTasks()).toEqual(["task-0054"]);
    type("Execution", "20261031-004");
    expect(shownTasks()).toEqual(["task-0054"]);
    type("Execution", "-004");
    expect(screen.getByText("No task results match these filters")).toBeInTheDocument();

    // Typing is one URL change after a pause, not one per keystroke.
    expect(urlUpdates).toHaveLength(0);
    await advance(250);
    expect(urlUpdates).toHaveLength(1);
    expect(urlUpdates[0].history).toBe("replace");
    expect(Object.fromEntries(lastSearch(urlUpdates))).toEqual({
      view: "compact",
      exclude: "t1",
      include: "converge 005",
      execution_id: "-004",
    });
    expect(screen.getByLabelText("Include")).toHaveValue("converge 005");

    fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
    expect(shownTasks().length).toBeGreaterThan(5);
    await advance(250);
    expect(lastSearch(urlUpdates).toString()).toBe("view=compact");
    expect(listRequests).toHaveLength(loaded);
  });

  it("applies the task, status, and sort choices at once and clears one filter alone", async () => {
    const { urlUpdates } = await renderPage();
    fireEvent.keyDown(screen.getByLabelText("Task"), { key: "ArrowDown" });
    fireEvent.click(screen.getByRole("option", { name: "CheckRabi" }));
    expect(shownTasks()).toEqual(["task-0000", "task-0002", "task-0004"]);

    sortByStart();
    expect(shownTasks()).toEqual(["task-0004", "task-0002", "task-0000"]);
    const status = screen.getByLabelText("Status");
    expect(
      within(status)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["All", "Failed (1)", "Running (0)", "Completed (2)", "Cancelled (0)"]);
    expect(screen.queryByRole("button", { name: "Clear status filter" })).not.toBeInTheDocument();
    type("Status", "failed");
    expect(shownTasks()).toEqual(["task-0000"]);

    fireEvent.click(screen.getByRole("button", { name: "Clear task filter" }));
    expect(shownTasks()).toEqual(["task-0003", "task-0000"]);
    await advance();
    expect(Object.fromEntries(lastSearch(urlUpdates))).toEqual({
      view: "compact",
      status: "failed",
      sort: "oldest",
    });

    fireEvent.click(screen.getByRole("button", { name: "Clear status filter" }));
    expect(status).toHaveValue("all");
    expect(shownTasks()).toHaveLength(6);
    await advance();
    expect(Object.fromEntries(lastSearch(urlUpdates))).toEqual({ view: "compact", sort: "oldest" });
  });

  it("names the statuses alone while the server's counts do not apply", async () => {
    results = Array.from({ length: 80 }, (_, index) => result(index));
    reportedTotal = 100_000;
    await renderPage();
    const status = within(screen.getByLabelText("Status"));
    expect(status.getByRole("option", { name: "Failed (1)" })).toBeInTheDocument();
    // The server does not count what Include leaves.
    type("Include", "rabi");
    expect(status.getByRole("option", { name: "Failed" })).toBeInTheDocument();
  });

  it("shows a status from the URL that the list does not offer", async () => {
    await renderPage("view=compact&status=pending");
    expect(screen.getByLabelText("Status")).toHaveDisplayValue("Pending (0)");
  });

  it("follows the URL when something else changes it, dropping text not written yet", async () => {
    const { goTo } = await renderPage();
    type("QID", "4");
    expect(shownTasks()).toEqual(["task-0004"]);
    await goTo("/task-results?view=compact&qid=2");
    await advance(250);
    expect(screen.getByLabelText("QID")).toHaveValue("2");
    expect(shownTasks()).toEqual(["task-0002"]);
  });
});

describe("large projects", () => {
  it("asks the server after a pause and never calls partial results complete", async () => {
    results = Array.from({ length: 80 }, (_, index) => result(index));
    reportedTotal = 100_000;
    await renderPage();
    expect(
      screen.getByText("Server filtered · showing 50 of 100,000 (provisional)"),
    ).toBeInTheDocument();
    expect(listRequests).toEqual([{ skip: 0, limit: 50, include_counts: true }]);

    type("QID", "7");
    // The rows already loaded are refined while the request waits for the typing to stop.
    expect(shownTasks()).toEqual(["task-0007"]);
    expect(screen.getByText(/\(provisional\)/)).toBeInTheDocument();
    type("QID", "70");
    await advance(150);
    expect(listRequests).toHaveLength(1);
    await advance(100);
    await advance(1);
    expect(listRequests).toHaveLength(2);
    expect(listRequests[1]).toMatchObject({ qid: "70", limit: 50, include_counts: true });
    expect(shownTasks()).toEqual(["task-0070"]);
    expect(screen.getByText("Server filtered · 1 results")).toBeInTheDocument();
  });

  it("asks the server for the oldest results at once", async () => {
    results = Array.from({ length: 6_000 }, (_, index) => result(index));
    await renderPage();
    expect(shownTasks()[0]).toBe("task-0000");

    sortByStart();
    await advance(1);
    expect(listRequests[listRequests.length - 1]).toEqual({
      sort_order: "asc",
      skip: 0,
      limit: 50,
      include_counts: true,
    });
    expect(shownTasks().slice(0, 2)).toEqual(["task-5999", "task-5998"]);
    expect(
      screen.getByText("Server filtered · showing 50 of 6,000 (provisional)"),
    ).toBeInTheDocument();
  });

  it("loads further pages to the end of a list longer than the local index", async () => {
    results = Array.from({ length: 6_000 }, (_, index) => result(index));
    await renderPage();
    // The table loads the next page as the end of the list comes into view.
    await scrollTo(50 * 56);
    expect(screen.getByText(/showing 550 of 6,000/)).toBeInTheDocument();
    const loadMore = () => screen.queryByRole("button", { name: "Load more results" });
    for (let page = 0; page < 20 && loadMore(); page += 1) {
      fireEvent.click(screen.getByRole("button", { name: "Load more results" }));
      await advance(1);
    }
    expect(screen.getByText("Server filtered · 6,000 results")).toBeInTheDocument();
    expect(listRequests[1]).toEqual({
      cursor: "after:task-0049",
      limit: 500,
      include_counts: false,
    });
    expect(listRequests[listRequests.length - 1]).toEqual({
      cursor: "after:task-5549",
      limit: 500,
      include_counts: false,
    });
    await scrollTo(5_999 * 56);
    expect(shownTasks()).toContain("task-5999");
  });

  it("does not load the whole project in search of a rare word", async () => {
    results = Array.from({ length: 6_000 }, (_, index) => result(index));
    await renderPage();
    type("Include", "task-0001");
    await advance(1_000);
    expect(shownTasks()).toEqual(["task-0001"]);
    expect(listRequests).toHaveLength(1);
    expect(
      screen.getByText("Include and Exclude cover only the results loaded so far."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more results" }));
    await advance(1);
    expect(listRequests).toHaveLength(2);
  });

  it("retries only the page that failed", async () => {
    results = Array.from({ length: 6_000 }, (_, index) => result(index));
    failingSkips.add(50);
    await renderPage();
    await scrollTo(50 * 56);
    await advance(1);
    expect(screen.getByText(/Could not refresh task results/)).toBeInTheDocument();
    failingSkips.clear();
    const asked = listRequests.length;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await advance(1);
    expect(listRequests.slice(asked)).toEqual([
      { cursor: "after:task-0049", limit: 500, include_counts: false },
    ]);
    expect(screen.getByText(/showing 550 of 6,000/)).toBeInTheDocument();
  });

  it.each([
    ["the whole project", "view=compact", [{ skip: 0, limit: 50, include_counts: true }]],
    [
      "a filtered list",
      "view=compact&task_name=CheckRabi",
      [
        { skip: 0, limit: 50, include_counts: true },
        { task_name: "CheckRabi", skip: 0, limit: 50, include_counts: true },
      ],
    ],
  ])("refreshes %s with one request per list", async (_label, search, expected) => {
    results = Array.from({ length: 80 }, (_, index) => result(index));
    reportedTotal = 100_000;
    await renderPage(search);
    const asked = listRequests.length;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(listRequests.slice(asked)).toEqual(expected);
  });

  it("falls back to the server's filters when the index cannot be loaded", async () => {
    results = Array.from({ length: 600 }, (_, index) => result(index));
    laterChunks = Promise.reject(new Error("offline"));
    laterChunks.catch(() => undefined);
    await renderPage();
    expect(
      screen.getByText("Server filtered · showing 50 of 600 (provisional)"),
    ).toBeInTheDocument();
    // The failed chunk is not requested over and over.
    await advance(5_000);
    expect(listRequests.filter(({ cursor }) => cursor === "after:task-0499")).toHaveLength(1);
    type("QID", "599");
    await advance(250);
    await advance(1);
    expect(shownTasks()).toEqual(["task-0599"]);
  });

  it("loads the index in chunks and reports its progress", async () => {
    results = Array.from({ length: 1_600 }, (_, index) => result(index));
    let release: () => void = () => undefined;
    laterChunks = new Promise((resolve) => (release = resolve));
    await renderPage();
    expect(screen.getByText("Loading index (500/1,600)…")).toBeInTheDocument();
    expect(screen.getByText("Showing 50 of 1,600 (provisional)")).toBeInTheDocument();
    release();
    for (let chunk = 0; chunk < 4; chunk += 1) await advance(1);
    expect(screen.getByText("Local index · 1,600 results")).toBeInTheDocument();
    expect(listRequests.filter(({ limit }) => limit === 500)).toEqual(
      [
        { skip: 0 },
        { cursor: "after:task-0499" },
        { cursor: "after:task-0999" },
        { cursor: "after:task-1499" },
      ].map((start) => ({ ...start, limit: 500, include_counts: false })),
    );
    // Only the rows near the viewport are in the document.
    expect(shownTasks().length).toBeLessThan(40);
    expect(screen.getByRole("table", { name: "Task results" })).toHaveAttribute(
      "aria-rowcount",
      "1601",
    );
  });
});

describe("updates beyond the newest results", () => {
  const olderRunning = (fields: Partial<TaskResultListItem> = {}) =>
    result(40, { status: "running", ...fields });

  it.each([
    ["All, in the local index", "view=compact", null, "completed"],
    ["Running, in the local index", "view=compact&status=running", null, "failed"],
    ["All, from the server", "view=compact", 100_000, "failed"],
    ["Running, from the server", "view=compact&status=running", 100_000, "completed"],
    ["Completed, from the server", "view=compact&status=completed", 100_000, "completed"],
  ])(
    "offers an older running result that has ended under %s",
    async (_label, search, total, status) => {
      turnAutoUpdateOff();
      results = Array.from({ length: 60 }, (_, index) => result(index));
      results[40] = olderRunning();
      reportedTotal = total;
      await renderPage(search);
      await advance(250);
      await advance(20_000);
      expect(screen.queryByText(/updated$/)).not.toBeInTheDocument();

      results[40] = olderRunning({ status });
      await advance(20_000);
      await advance(1);
      expect(screen.getByText("1 updated")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: "Apply updates" }));
      await advance(100);
      expect(screen.queryByRole("button", { name: "Apply updates" })).not.toBeInTheDocument();
      await advance(20_000);
      expect(screen.queryByRole("button", { name: "Apply updates" })).not.toBeInTheDocument();
    },
  );

  it("does not ask for running results while the newest ones include them all", async () => {
    results[2] = result(2, { status: "running" });
    await renderPage();
    await advance(40_000);
    expect(listRequests.filter(({ status }) => status === "running")).toEqual([]);
  });

  it("polls a server list with its filters", async () => {
    turnAutoUpdateOff();
    results = Array.from({ length: 80 }, (_, index) => result(index));
    reportedTotal = 100_000;
    await renderPage("view=compact&task_name=CheckRabi&status=failed");
    // Results the filters leave out are no news, however many there are.
    const other = Array.from({ length: 25 }, (_, index) =>
      result(-1 - index, { task_id: `other-${index}`, task_name: "CheckT1" }),
    );
    results = [...other, ...results];
    await advance(20_000);
    expect(listRequests[listRequests.length - 1]).toEqual({
      task_name: "CheckRabi",
      status: "failed",
      skip: 0,
      limit: 20,
      include_counts: false,
    });
    expect(screen.queryByRole("button", { name: "Apply updates" })).not.toBeInTheDocument();

    const failed = result(-30, { task_id: "new", task_name: "CheckRabi", status: "failed" });
    results = [failed, ...results];
    await advance(20_000);
    expect(screen.getByText("1 new")).toBeInTheDocument();
  });

  it("does not take results that an oldest-first list has not loaded for new ones", async () => {
    turnAutoUpdateOff();
    results = Array.from({ length: 600 }, (_, index) => result(index));
    reportedTotal = 100_000;
    await renderPage("view=compact&execution_id=20261031-000&sort=oldest");
    await advance(20_000);
    expect(screen.queryByRole("button", { name: "Apply updates" })).not.toBeInTheDocument();
    results = [result(-5, { task_id: "new", execution_id: "20261031-000" }), ...results];
    await advance(20_000);
    expect(screen.getByText("1 new")).toBeInTheDocument();
  });

  it("refreshes the lists of other filters too", async () => {
    results = Array.from({ length: 80 }, (_, index) => result(index));
    results[4] = result(4, { status: "running" });
    reportedTotal = 100_000;
    const { client } = await renderPage();
    const classicKey = getListTaskResultsQueryKey({ limit: 50 });
    client.setQueryData(classicKey, "older");
    const detailKey = (project: string) =>
      scopedQueryKey(project, getGetTaskResultQueryKey("task-0004"));
    client.setQueryData(detailKey("project-a"), "running");
    client.setQueryData(detailKey("project-b"), "running");
    type("Status", "completed");
    await advance(250);
    await advance(1);
    expect(shownTasks()).not.toContain("task-0004");
    type("Status", "all");
    await advance(250);

    results[4] = result(4);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(client.getQueryState(classicKey)?.isInvalidated).toBe(true);
    // The sidebar's result reloads with the list, in this project only.
    expect(client.getQueryState(detailKey("project-a"))?.isInvalidated).toBe(true);
    expect(client.getQueryState(detailKey("project-b"))?.isInvalidated).toBe(false);
    const asked = listRequests.length;
    type("Status", "completed");
    // The refreshed rows stand in at once, before the server answers.
    expect(shownTasks()).toContain("task-0004");
    await advance(250);
    await advance(1);
    expect(shownTasks()).toContain("task-0004");
    expect(listRequests.slice(asked)).toEqual([
      { status: "completed", skip: 0, limit: 50, include_counts: true },
    ]);
  });
});

describe("lists without cursors", () => {
  it("loads further pages and index chunks by offset", async () => {
    namesCursors = false;
    results = Array.from({ length: 1_100 }, (_, index) => result(index));
    const { unmount } = await renderPage();
    for (let chunk = 0; chunk < 3; chunk += 1) await advance(1);
    expect(screen.getByText("Local index · 1,100 results")).toBeInTheDocument();
    expect(listRequests.slice(1)).toEqual(
      [0, 500, 1000].map((skip) => ({ skip, limit: 500, include_counts: false })),
    );
    unmount();

    reportedTotal = 100_000;
    listRequests = [];
    await renderPage();
    await scrollTo(50 * 56);
    expect(listRequests[1]).toEqual({ skip: 50, limit: 500, include_counts: false });
  });
});

describe("figure prefetch", () => {
  const asked = (variant: string) =>
    figureRequests.filter((name) => name.endsWith(`/${variant}`)).map((name) => name.slice(5, 11));

  beforeEach(() => {
    results = Array.from({ length: 200 }, (_, index) => result(index, { figure_count: 3 }));
    results[4] = result(4);
  });

  it.each([
    ["pointer", (element: HTMLElement) => fireEvent.mouseEnter(element)],
    ["focus", (element: HTMLElement) => fireEvent.focus(element)],
  ])("loads the enlarged figure first, then its likely successors, on %s", async (_label, on) => {
    await renderPage();
    expect(asked("preview")).toEqual([]);
    on(thumbnails("task-0003")[0]);
    await advance();
    // The next figure of the row, then the rows around it; task-0004 has no figures.
    expect(asked("preview")).toEqual(["0003/0", "0003/1", "0002/0", "0001/0", "0005/0"]);

    on(thumbnails("task-0003")[2]);
    await advance();
    // The last figure has no next one, and the rows around it are loaded.
    expect(asked("preview").slice(5)).toEqual(["0003/2"]);
  });

  it("does not delay the figure under the pointer with what may come next", async () => {
    await renderPage();
    holdFigures = true;
    fireEvent.mouseEnter(thumbnails("task-0003")[0]);
    await advance();
    // One enlarged figure and three prefetches run; two slots stay free.
    expect(asked("preview")).toEqual(["0003/0", "0003/1", "0002/0", "0001/0"]);
    fireEvent.mouseLeave(thumbnails("task-0003")[0]);
    fireEvent.mouseEnter(thumbnails("task-0008")[0]);
    await advance();
    expect(asked("preview")).toContain("0008/0");
  });

  it("loads the first thumbnails of the rows ahead in the scroll direction", async () => {
    await renderPage();
    const rendered = () => shownTasks().map((taskId) => Number(taskId?.slice(5)));
    const rowsAsked = () => new Set(asked("thumbnail").map((name) => Number(name.slice(0, 4))));
    expect(Math.max(...rowsAsked())).toBe(Math.max(...rendered()));

    const rowCount = rendered().length;
    await scrollTo(100 * 56);
    await advance();
    const last = Math.max(...rendered());
    const first = Math.min(...rendered());
    expect(Math.max(...rowsAsked())).toBe(last + 10);
    expect(rowsAsked().has(first - 1)).toBe(false);
    const ahead = String(last + 10).padStart(4, "0");
    expect(asked("thumbnail").filter((name) => name.startsWith(ahead))).toEqual([
      `${ahead}/0`,
      `${ahead}/1`,
    ]);
    // Rows ahead are warmed, not rendered.
    expect(rendered().length).toBeLessThanOrEqual(rowCount + 6);

    await scrollTo(98 * 56);
    await advance();
    // The first rows were on screen before the list scrolled.
    const askedBelowTheTop = [...rowsAsked()].filter((row) => row > 50);
    expect(Math.min(...askedBelowTheTop)).toBe(Math.min(...rendered()) - 10);
    expect(Math.max(...rowsAsked())).toBe(last + 10);
  });
});

describe("figure previews", () => {
  beforeEach(() => {
    results = [
      result(0, { figure_count: 2 }),
      result(1, { figure_count: 40 }),
      result(2, { task_id: "task-gone", figure_count: 1 }),
      result(3),
    ];
  });

  it("shows the thumbnails in stored order and loads only those in view", async () => {
    await renderPage();
    expect(thumbnails("task-0000").map((button) => button.getAttribute("aria-label"))).toEqual([
      "Figure 1 of 2, CheckRabi for 0",
      "Figure 2 of 2, CheckRabi for 0",
    ]);
    expect(thumbnails("task-0001")).toHaveLength(40);
    expect(within(rowOf("task-0003")).getByText("No figures")).toBeInTheDocument();
    const requested = figureRequests.filter((name) => name.startsWith("task-0001/"));
    expect(requested).toEqual([0, 1, 2, 3].map((index) => `task-0001/${index}/thumbnail`));

    const strip = within(rowOf("task-0001")).getByTestId("figure-strip");
    strip.scrollLeft = 680;
    fireEvent.scroll(strip);
    await advance();
    expect(figureRequests).toContain("task-0001/10/thumbnail");
    expect(figureRequests).not.toContain("task-0001/20/thumbnail");
  });

  it("enlarges the figure under the pointer or focus and dismisses it", async () => {
    await renderPage();
    const [first, second] = thumbnails("task-0000");
    const listed = listRequests.length;
    fireEvent.mouseEnter(first);
    const preview = screen.getByTestId("figure-hover-preview");
    // The cached thumbnail stands in at once.
    expect(within(preview).getByRole("img")).toHaveAttribute(
      "src",
      within(first).getByRole("presentation").getAttribute("src"),
    );
    expect(preview).toHaveTextContent("CheckRabi");
    expect(preview).toHaveTextContent("20261031-000");
    expect(preview).toHaveTextContent("1 / 2");
    await advance();
    expect(figureRequests).toContain("task-0000/0/preview");
    expect(within(preview).getByRole("img").getAttribute("src")).not.toBe(
      within(first).getByRole("presentation").getAttribute("src"),
    );
    fireEvent.mouseLeave(first);
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();

    fireEvent.focus(second);
    expect(screen.getByTestId("figure-hover-preview")).toHaveTextContent("2 / 2");
    fireEvent.keyDown(second, { key: "Escape" });
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();
    fireEvent.focus(first);
    fireEvent.blur(first);
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();
    // Pointing at a figure never loads the full result.
    expect(listRequests).toHaveLength(listed);
  });

  it("shows no earlier figure while the pointer moves quickly", async () => {
    await renderPage();
    holdFigures = true;
    const [first, second] = thumbnails("task-0000");
    fireEvent.mouseEnter(first);
    fireEvent.mouseLeave(first);
    fireEvent.mouseEnter(second);
    await advance();
    const shown = () =>
      within(screen.getByTestId("figure-hover-preview")).getByRole("img").getAttribute("src");
    const secondThumbnail = within(second).getByRole("presentation").getAttribute("src");
    expect(shown()).toBe(secondThumbnail);

    heldFigures.get("task-0000/0/preview")?.(new Blob(["late"]));
    await advance();
    expect(shown()).toBe(secondThumbnail);
    heldFigures.get("task-0000/1/preview")?.(new Blob(["wanted"]));
    await advance();
    expect(shown()).not.toBe(secondThumbnail);
    expect(screen.getByTestId("figure-hover-preview")).toHaveTextContent("2 / 2");
  });

  it("keeps a placeholder for a figure that is gone and does not ask again", async () => {
    await renderPage();
    const [thumbnail] = thumbnails("task-gone");
    expect(within(thumbnail).getByTitle("Figure not found")).toBeInTheDocument();
    fireEvent.mouseEnter(thumbnail);
    await advance();
    expect(screen.getByTestId("figure-hover-preview")).toHaveTextContent("Figure not found");
    fireEvent.mouseLeave(thumbnail);
    fireEvent.mouseEnter(thumbnail);
    await advance();
    expect(figureRequests.filter((name) => name.startsWith("task-gone/"))).toEqual([
      "task-gone/0/thumbnail",
      "task-gone/0/preview",
    ]);
  });

  it("asks again for the failed thumbnails on screen on Refresh", async () => {
    figuresDown = true;
    await renderPage();
    const [thumbnail] = thumbnails("task-0000");
    expect(within(thumbnail).getByTitle("Figure unavailable")).toBeInTheDocument();
    figuresDown = false;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(within(thumbnail).getByRole("presentation")).toBeInTheDocument();
  });

  it("loads the figures again once their task has ended", async () => {
    results[0] = result(0, { figure_count: 1, status: "running" });
    await renderPage();
    const src = () =>
      within(thumbnails("task-0000")[0]).getByRole("presentation").getAttribute("src");
    const earlier = src();
    results = [
      result(0, { figure_count: 1, status: "completed", end_at: "2026-10-31T10:01:00Z" }),
      ...results.slice(1),
    ];
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(src()).not.toBe(earlier);
    expect(figureRequests.filter((name) => name === "task-0000/0/thumbnail")).toHaveLength(2);
  });

  it.each([
    ["pointer", (element: HTMLElement) => fireEvent.mouseEnter(element)],
    ["focus", (element: HTMLElement) => fireEvent.focus(element)],
  ])("updates the figure enlarged by %s with its result", async (_label, enlarge) => {
    results[0] = result(0, { figure_count: 2, status: "running" });
    await renderPage();
    enlarge(thumbnails("task-0000")[1]);
    await advance();
    const preview = () => screen.getByTestId("figure-hover-preview");
    const src = () => within(preview()).getByRole("img").getAttribute("src");
    const earlier = src();

    const ended = { status: "completed", end_at: "2026-10-31T10:01:00Z" };
    results = [result(0, { figure_count: 3, ...ended }), ...results.slice(1)];
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(preview()).toHaveTextContent("2 / 3");
    expect(src()).not.toBe(earlier);
    expect(figureRequests.filter((name) => name === "task-0000/1/preview")).toHaveLength(2);

    // The first figure stays, but the enlarged one is gone.
    results = [result(0, { figure_count: 1, ...ended }), ...results.slice(1)];
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(thumbnails("task-0000")).toHaveLength(1);
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();
  });

  it("closes the enlarged figure when its result leaves the list", async () => {
    await renderPage();
    fireEvent.mouseEnter(thumbnails("task-0000")[0]);
    expect(screen.getByTestId("figure-hover-preview")).toBeInTheDocument();
    results = results.slice(1);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    expect(shownTasks()).not.toContain("task-0000");
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();
  });

  it("does not load the full result while the pointer is on its link", async () => {
    const { router } = await renderPage();
    const preload = vi.spyOn(router, "preloadRoute").mockResolvedValue(undefined);
    // The app preloads links on intent; rows mounted from here on read that default.
    router.options.defaultPreload = "intent";
    type("Include", "no such row");
    type("Include", "");
    const point = async (link: HTMLElement) => {
      fireEvent.mouseEnter(link);
      fireEvent.mouseOver(link);
      fireEvent.focus(link);
      fireEvent.touchStart(link);
      await advance(1_000);
    };
    const row = within(rowOf("task-0000"));
    await point(row.getByRole("link", { name: "Open full page of CheckRabi for 0" }));
    expect(preload).not.toHaveBeenCalled();
    await point(row.getByRole("link", { name: "20261031-000" }));
    expect(preload).toHaveBeenCalled();
  });

  it("names its own project in each figure request", async () => {
    // Requests that name no project follow the tab's selection, which may already be another.
    setActiveProjectId("project-z");
    await renderPage();
    expect(figureProjects.length).toBeGreaterThan(0);
    expect(new Set(figureProjects)).toEqual(new Set(["project-a"]));
    setActiveProjectId(null);
  });

  it("drops its figures when another tab has replaced the session", async () => {
    await renderPage();
    const oldUrl = within(thumbnails("task-0000")[0]).getByRole("presentation").getAttribute("src");
    mocks.accessToken = "session-2";
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(oldUrl);
    expect(shownTasks()).toEqual([]);
    await advance(50);
    expect(thumbnails("task-0000")).toHaveLength(2);
  });

  it("drops the rows and figures of the previous project", async () => {
    const { rerender, page } = await renderPage();
    const oldThumbnail = within(thumbnails("task-0000")[0]).getByRole("presentation");
    const oldUrl = oldThumbnail.getAttribute("src");

    holdFigures = true;
    results = [result(0, { figure_count: 1, message: "From project B" })];
    mocks.projectId = "project-b";
    rerender(<div>{page}</div>);
    expect(shownTasks()).toEqual([]);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(oldUrl);
    await advance(50);
    expect(screen.getByText("From project B")).toBeInTheDocument();
    expect(within(thumbnails("task-0000")[0]).queryByRole("presentation")).not.toBeInTheDocument();
  });

  it("asks for nothing until the project is known", async () => {
    mocks.projectId = null;
    const { rerender, page } = await renderPage();
    await advance(20_000);
    expect(screen.getByLabelText("Loading task results")).toBeInTheDocument();
    expect(listProjects).toEqual([]);
    const refresh = screen.getByRole("button", { name: "Refresh" });
    expect(refresh).toBeDisabled();
    fireEvent.click(refresh);
    await advance(50);
    expect(listProjects).toEqual([]);

    mocks.projectId = "project-b";
    rerender(<div>{page}</div>);
    await advance(50);
    expect(listProjects).toEqual(["project-b"]);
  });

  it("ignores a refresh requested while the project is not known", async () => {
    mocks.projectId = null;
    const client = new QueryClient();
    const { result } = renderHook(
      () =>
        useTaskResultsIndex(DEFAULT_CRITERIA, { key: "no-project:session", projectId: null }, true),
      {
        wrapper: ({ children }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    expect(result.current.canRefresh).toBe(false);
    act(() => {
      result.current.refresh();
      result.current.retry();
    });
    await advance(50);
    expect(listProjects).toEqual([]);
  });

  it("shows a project's rows again without a request when the user returns to it", async () => {
    const { rerender, page } = await renderPage();
    const rows = shownTasks();
    results = [result(0, { message: "From project B" })];
    mocks.projectId = "project-b";
    rerender(<div>{page}</div>);
    await advance(50);
    expect(shownTasks()).toEqual(["task-0000"]);
    // The projects have results with the same ID, and each request names its own project.
    expect(listProjects).toEqual(["project-a", "project-b"]);

    mocks.projectId = "project-a";
    rerender(page);
    expect(shownTasks()).toEqual(rows);
    expect(screen.queryByText("From project B")).not.toBeInTheDocument();
    await advance(50);
    expect(listProjects).toHaveLength(2);
  });
});

describe("browsing position", () => {
  beforeEach(() => {
    results = Array.from({ length: 200 }, (_, index) => result(index, { figure_count: 1 }));
  });

  it("opens the sidebar from a row or a thumbnail without moving the list", async () => {
    await renderPage();
    await scrollTo(5_600);
    fireEvent.click(rowOf("task-0100"));
    expect(screen.getByTestId("sidebar")).toHaveTextContent("task-0100");
    expect(rowOf("task-0100")).toHaveAttribute("aria-current", "true");
    expect(scroller().scrollTop).toBe(5_600);

    const [thumbnail] = thumbnails("task-0102");
    fireEvent.focus(thumbnail);
    fireEvent.click(thumbnail);
    expect(screen.getByTestId("sidebar")).toHaveTextContent("task-0102");
    expect(screen.queryByTestId("figure-hover-preview")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Preview CheckT1 task result for 101" }));
    expect(screen.getByTestId("sidebar")).toHaveTextContent("task-0101");
    fireEvent.click(screen.getByRole("button", { name: "Close sidebar" }));
    expect(scroller().scrollTop).toBe(5_600);
  });

  it("returns to the same rows and preview after leaving the page", async () => {
    const { unmount } = await renderPage("view=compact&task_name=CheckRabi");
    await scrollTo(2_800);
    fireEvent.click(rowOf("task-0100"));
    unmount();

    await renderPage("view=compact&task_name=CheckRabi");
    await advance(50);
    expect(scroller().scrollTop).toBe(2_800);
    expect(screen.getByTestId("sidebar")).toHaveTextContent("task-0100");

    // Another set of filters is another list, which starts at its top.
    fireEvent.click(screen.getByRole("button", { name: "Clear task filter" }));
    expect(scroller().scrollTop).toBe(0);
  });

  it("returns to the same row when newer results were recorded meanwhile", async () => {
    const { unmount } = await renderPage();
    await scrollTo(100 * 56 + 20);
    unmount();
    results = [result(-2, { task_id: "new-1" }), result(-1, { task_id: "new-2" }), ...results];
    await renderPage();
    await advance(50);
    expect(scroller().scrollTop).toBe(102 * 56 + 20);
  });

  it("offers updates in place and keeps the row in view when they are applied", async () => {
    turnAutoUpdateOff();
    results[1] = result(1, { figure_count: 1, status: "running" });
    await renderPage("view=compact&task_name=CheckRabi");
    await scrollTo(20 * 56 + 8);
    const before = shownTasks();
    const layout = () => screen.getByTestId("browse-status-line").className;
    const layoutBefore = layout();
    results = [
      result(-2, { task_id: "new-1", task_name: "CheckRabi" }),
      result(-1, { task_id: "new-2", task_name: "CheckRabi" }),
      results[0],
      result(1, { figure_count: 1, status: "completed" }),
      ...results.slice(2),
    ];
    await advance(20_000);
    const statusLine = screen.getByTestId("browse-status-line");
    expect(within(statusLine).getByText("2 new, 1 updated")).toBeInTheDocument();
    // The offer takes a line of fixed height that was there before.
    expect(layout()).toBe(layoutBefore);
    expect(statusLine).toHaveClass("h-8", "overflow-hidden");
    expect(listRequests[listRequests.length - 1]).toEqual({
      skip: 0,
      limit: 20,
      include_counts: false,
    });
    expect(shownTasks()).toEqual(before);
    expect(scroller().scrollTop).toBe(20 * 56 + 8);

    fireEvent.click(screen.getByRole("button", { name: "Apply updates" }));
    await advance(100);
    expect(screen.queryByRole("button", { name: "Apply updates" })).not.toBeInTheDocument();
    expect(screen.getByText("Local index · 102 results")).toBeInTheDocument();
    // Two rows were added above; the row that was first in view still is.
    expect(scroller().scrollTop).toBe(22 * 56 + 8);
    await scrollTo(0);
    expect(shownTasks().slice(0, 3)).toEqual(["new-1", "new-2", "task-0000"]);
  });

  it("offers a running result that has ended and shows its status once applied", async () => {
    turnAutoUpdateOff();
    results[0] = result(0, { status: "running" });
    await renderPage();
    results = [result(0, { status: "failed", message: "Timed out" }), ...results.slice(1)];
    await advance(20_000);
    expect(within(rowOf("task-0000")).getByText("running")).toBeInTheDocument();
    expect(screen.getByText("1 updated")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Apply updates" }));
    await advance(100);
    expect(within(rowOf("task-0000")).getByText("failed")).toBeInTheDocument();
    expect(screen.queryByText("1 updated")).not.toBeInTheDocument();
  });

  it.each([
    ["the first page", 50, 30],
    ["a chunk", 499, 200],
    ["the largest index it starts", 5_000, 4_000],
  ])("keeps the rows and position when the list outgrows %s", async (_label, count, anchor) => {
    results = Array.from({ length: count }, (_, index) => result(index));
    await renderPage();
    for (let chunk = 0; chunk < 11; chunk += 1) await advance(1);
    const label = `${count.toLocaleString("en-US")} results`;
    expect(screen.getByText(`Local index · ${label}`)).toBeInTheDocument();
    await scrollTo(anchor * 56 + 8);

    let release: () => void = () => undefined;
    laterChunks = new Promise((resolve) => (release = resolve));
    results = [result(-1, { task_id: "new-1" }), ...results];
    const table = () => screen.getByRole("table", { name: "Task results" });
    const rowCounts = new Set<string | null>();
    const observer = new MutationObserver(() => {
      rowCounts.add(table().getAttribute("aria-rowcount"));
    });
    observer.observe(table(), { attributeFilter: ["aria-rowcount"] });
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    const anchorRow = `task-${String(anchor).padStart(4, "0")}`;
    expect(shownTasks()).toContain(anchorRow);
    release();
    for (let chunk = 0; chunk < 13; chunk += 1) await advance(1);
    observer.disconnect();

    // The header is a row too. The list never had fewer rows than before.
    expect([...rowCounts]).toEqual([String(count + 2)]);
    expect(scroller().scrollTop).toBe((anchor + 1) * 56 + 8);
    expect(shownTasks()).toContain(anchorRow);
    expect(
      screen.getByText(`Local index · ${(count + 1).toLocaleString("en-US")} results`),
    ).toBeInTheDocument();
  });

  it("keeps the rows and offers a retry when the added chunk fails to load", async () => {
    results = Array.from({ length: 499 }, (_, index) => result(index));
    await renderPage();
    await scrollTo(200 * 56);
    results = [result(-1, { task_id: "new-1" }), ...results];
    failingSkips.add(500);
    type("Include", "task");
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(1);
    await advance(1);
    expect(screen.getByText(/Could not refresh task results/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Task results" })).toHaveAttribute(
      "aria-rowcount",
      "500",
    );
    failingSkips.clear();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    for (let chunk = 0; chunk < 3; chunk += 1) await advance(1);
    expect(screen.queryByText(/Could not refresh task results/)).not.toBeInTheDocument();
    expect(screen.getByText("Local index · 499 results")).toBeInTheDocument();
  });

  it("does not call an index that stopped at its size limit complete", async () => {
    results = Array.from({ length: 5_000 }, (_, index) => result(index));
    await renderPage();
    for (let chunk = 0; chunk < 11; chunk += 1) await advance(1);
    expect(screen.getByText("Local index · 5,000 results")).toBeInTheDocument();

    // The project is counted at 9,900 results and grows past the limit while the chunks load.
    results = Array.from({ length: 10_050 }, (_, index) => result(index));
    reportedTotal = 9_900;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    for (let chunk = 0; chunk < 22; chunk += 1) await advance(1);
    expect(listRequests.filter(({ cursor }) => cursor === "after:task-9499")).toHaveLength(1);
    expect(listRequests.filter(({ cursor }) => cursor === "after:task-9999")).toEqual([]);
    expect(screen.queryByText(/^Local index/)).not.toBeInTheDocument();
    expect(
      screen.getByText("Server filtered · showing 50 of 9,900 (provisional)"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load more results" })).toBeInTheDocument();
  });

  describe("beyond the first page of a server list", () => {
    /** Leave the list scrolled to row 1,200, which takes three further pages to reach. */
    async function leaveAtRow1200(search?: string) {
      results = Array.from({ length: 6_000 }, (_, index) => result(index));
      const { unmount } = await renderPage(search);
      for (let page = 0; page < 3; page += 1) {
        fireEvent.click(screen.getByRole("button", { name: "Load more results" }));
        await advance(1);
      }
      await scrollTo(1_200 * 56 + 8);
      unmount();
      listRequests = [];
    }
    const furtherPages = () => listRequests.filter(({ limit }) => limit === 500).length;
    const settlePages = async () => {
      for (let page = 0; page < 15; page += 1) await advance(1);
      // A browser reports the restored position as a scroll; happy-dom does not.
      fireEvent.scroll(scroller());
      await advance();
    };

    it("loads the pages up to the row it returns to", async () => {
      await leaveAtRow1200();
      results = [result(-1, { task_id: "new-1" }), ...results];
      await renderPage();
      await settlePages();
      expect(scroller().scrollTop).toBe(1_201 * 56 + 8);
      expect(shownTasks()).toContain("task-1200");
      expect(furtherPages()).toBe(3);
    });

    it("loads them although the text filter leaves the first page empty", async () => {
      const older = (index: number) => ({ message: index >= 1_000 ? "older" : "" });
      results = Array.from({ length: 6_000 }, (_, index) => result(index, older(index)));
      const search = "view=compact&include=older";
      const { unmount } = await renderPage(search);
      for (let page = 0; page < 3; page += 1) {
        fireEvent.click(screen.getByRole("button", { name: "Load more results" }));
        await advance(1);
      }
      await scrollTo(100 * 56);
      unmount();

      await renderPage(search);
      await settlePages();
      expect(scroller().scrollTop).toBe(100 * 56);
      expect(shownTasks()).toContain("task-1100");
    });

    it("falls back to the stored offset when the list ends without the row", async () => {
      await leaveAtRow1200();
      results = results.filter(({ task_id }, index) => task_id !== "task-1200" && index < 1_500);
      reportedTotal = 6_000;
      await renderPage();
      await settlePages();
      expect(scroller().scrollTop).toBe(1_200 * 56 + 8);
      expect(furtherPages()).toBe(3);
    });

    it("gives up on a row that is gone before it loads the whole project", async () => {
      await leaveAtRow1200();
      results = results.filter(({ task_id }) => task_id !== "task-1200");
      await renderPage();
      await settlePages();
      expect(scroller().scrollTop).toBe(1_200 * 56 + 8);
      // Three pages reach the stored offset; five more look for the row.
      expect(furtherPages()).toBe(8);
    });

    it("stops at a page that fails", async () => {
      await leaveAtRow1200();
      failingSkips.add(550);
      await renderPage();
      await settlePages();
      expect(screen.getByText(/Could not refresh task results/)).toBeInTheDocument();
      expect(furtherPages()).toBe(2);
      expect(scroller().scrollTop).toBe(1_200 * 56 + 8);
    });

    it("stops once the user scrolls", async () => {
      await leaveAtRow1200();
      let release: () => void = () => undefined;
      laterChunks = new Promise((resolve) => (release = resolve));
      await renderPage();
      await scrollTo(56);
      release();
      await settlePages();
      expect(scroller().scrollTop).toBe(56);
      expect(furtherPages()).toBe(1);
    });
  });

  it("stays at the top of the list to show what is new there", async () => {
    await renderPage();
    results = [result(-1, { task_id: "new-1" }), ...results];
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(100);
    expect(scroller().scrollTop).toBe(0);
    expect(shownTasks()[0]).toBe("new-1");
  });

  it("keeps the next row in place when the first one in view leaves the list", async () => {
    results = results.map((item) => ({ ...item, status: "running" }));
    await renderPage("view=compact&status=running");
    await scrollTo(100 * 56);
    results = results.map((item, index) =>
      index === 5 || index === 100 ? { ...item, status: "completed" } : item,
    );
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(100);
    // task-0101 was the second row in view and still is, one row's height below the edge.
    expect(scroller().scrollTop).toBe(98 * 56);
    expect(shownTasks()).toContain("task-0101");
    expect(shownTasks()).not.toContain("task-0100");
  });
});

it("has no blocking accessibility violations with its filters and a preview open", async () => {
  results = [result(0, { figure_count: 2, has_stack_trace: true }), result(1)];
  await renderPage("view=compact&username=admin");
  fireEvent.click(screen.getByRole("button", { name: "More filters 1" }));
  fireEvent.click(screen.getByRole("button", { name: "More filters 1" }));
  expect(screen.getByLabelText("Message")).toBeVisible();
  fireEvent.focus(thumbnails("task-0000")[0]);
  await advance();
  vi.useRealTimers();
  await act(async () => {
    await expectNoA11yViolations();
  });
});
