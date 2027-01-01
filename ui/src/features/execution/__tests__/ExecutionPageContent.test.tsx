import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionPageContent } from "@/features/execution/ExecutionPageContent";
import { EXECUTION_SEARCH_DEFAULTS, executionSearchSchema } from "@/hooks/url-state";
import { setActiveProjectId } from "@/lib/auth/session";
import { expectNoA11yViolations } from "@/test/a11y";
import { fakeMutate } from "@/test/mutation";
import { type UrlUpdate, renderAtRoute } from "@/test/router";

import { type TaskFixture, graphOf } from "./executionGraphFixture";

let loadingNextPage = false;
const DEFAULT_DETAIL = { note: { flow_run_id: "flow-123" }, task: [] };
let executionDetail: Record<string, unknown> = DEFAULT_DETAIL;
/** The tasks the graph and the task lists are answered from. */
let executionTasks: TaskFixture[] = [];
let isDetailPending = false;
let isGraphError = false;
let hasGraph = true;
const mockRefetchGraph = vi.fn();
const mockGetExecution = vi.fn();
const mockGetGraph = vi.fn();
const mockListTasks = vi.fn();
const mockGetTask = vi.fn();
const mockInvestigate = vi.fn();
const mockCancelMutate = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockInvalidateQueries = vi.fn();

vi.mock("@tanstack/react-query", async () => {
  const actual =
    await vi.importActual<typeof import("@tanstack/react-query")>("@tanstack/react-query");
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
  };
});

const DEFAULT_CHIPS = [
  { chip_id: "chip-1", installed_at: "2026-06-01T00:00:00Z" },
  { chip_id: "chip-2", installed_at: "2026-01-01T00:00:00Z" },
];
// The chips of the open project; null while a switched project's chips load.
let chipList: typeof DEFAULT_CHIPS | null = DEFAULT_CHIPS;
vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({ data: chipList ? { data: { chips: chipList } } : undefined }),
}));

type QueryArgs = { query: { enabled?: boolean; refetchInterval?: number | false } };
type ListArgs = { skip: number; chip_id: string; date?: string; timezone?: string };

/** The one day with runs; the API returns nothing for any other picked day. */
const BUSY_DAY = "20261120";

function flatExecutions({ skip, chip_id, date }: ListArgs) {
  const empty = !!date && date !== BUSY_DAY;
  return {
    total: empty ? 0 : 40,
    executions: empty
      ? [] // the API returns nothing for a day with no runs
      : skip > 0 || chip_id === "chip-2"
        ? [
            {
              execution_id: "exec-3",
              name: "Other Execution",
              status: "completed",
              start_at: "2026-06-02T00:00:00Z",
            },
          ]
        : [
            {
              execution_id: "exec-1",
              name: "Running Execution",
              status: "running",
              start_at: "2026-06-01T00:00:00Z",
              elapsed_time: "1m",
              username: "tester",
            },
            {
              execution_id: "exec-2",
              name: "Completed Execution",
              status: "completed",
              start_at: "2026-06-01T00:00:00Z",
              username: "tester",
            },
          ],
  };
}

// Rows the grouped list returns; null means "the flat rows, none grouped".
let groupedItems: Record<string, unknown>[] | null = null;
let groupedSummary: Record<string, number> = {
  total: 0,
  total_executions: 0,
  grouped_executions: 0,
  agent_sessions: 0,
};
let groupedError = false;
let currentProjectId = "project-1";
const mockListExecutions = vi.fn();
const mockListGroups = vi.fn();

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: currentProjectId }),
  useProjectOptional: () => ({ browseProjectId: currentProjectId }),
}));

vi.mock("@/client/execution/execution", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/execution/execution")>()),
  useListExecutions: (args: ListArgs, options: { query: { enabled: boolean } }) => {
    mockListExecutions(args, options);
    return {
      data: { data: flatExecutions(args) },
      isError: false,
      isLoading: args.skip > 0 && loadingNextPage,
    };
  },
  useListExecutionGroups: (args: ListArgs, options: { query: { enabled: boolean } }) => {
    mockListGroups(args, options);
    const flat = flatExecutions(args);
    const items =
      groupedItems ??
      flat.executions.map((execution) => ({
        kind: "execution",
        execution,
        children: [],
        children_total: 0,
        children_in_filter: 0,
        children_omitted: 0,
      }));
    return {
      data: {
        data: groupedItems
          ? { items, skip: args.skip, limit: 20, children_limit: 20, ...groupedSummary }
          : {
              items,
              total: flat.total,
              total_executions: flat.total,
              grouped_executions: 0,
              agent_sessions: 0,
              skip: args.skip,
              limit: 20,
              children_limit: 20,
            },
      },
      isError: groupedError,
      isLoading: args.skip > 0 && loadingNextPage,
    };
  },
  useGetExecution: (id: string, params: unknown, options: QueryArgs) => {
    if (!options.query.enabled) return { data: undefined, isLoading: false, isError: false };
    mockGetExecution(id, params);
    if (isDetailPending) return { data: undefined, isLoading: true, isError: false };
    return { data: { data: executionDetail }, isLoading: false, isError: false };
  },
  useGetExecutionGraph: (id: string, params: unknown, options: QueryArgs) => {
    if (!options.query.enabled) return { data: undefined, isLoading: false, isError: false };
    mockGetGraph(id, params, options.query.refetchInterval);
    return {
      data: hasGraph ? { data: { ...graphOf(executionTasks), execution_id: id } } : undefined,
      isLoading: false,
      isError: isGraphError,
      refetch: mockRefetchGraph,
    };
  },
  useCancelExecution: (options?: object) => ({
    mutate: fakeMutate(mockCancelMutate, options),
    isPending: false,
    isError: false,
    isSuccess: false,
    error: null,
  }),
}));

vi.mock("@/client/task-result/task-result", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task-result/task-result")>()),
  useListTaskResults: (params: { skip: number; limit: number }) => {
    mockListTasks(params);
    const items = executionTasks.slice(params.skip, params.skip + params.limit);
    return {
      data: { data: { ...params, items, total: executionTasks.length, status_counts: {} } },
      isLoading: false,
      isError: false,
    };
  },
}));

vi.mock("@/client/task/task", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task/task")>()),
  useGetTaskResult: (taskId: string) => {
    mockGetTask(taskId);
    const result = { task_id: taskId, status: "completed", qid: "0", figure_path: ["a.png"] };
    return { data: { data: result }, isLoading: false, isError: false };
  },
}));

vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ investigate: mockInvestigate }),
}));

vi.mock("@/hooks/useDateNavigation", () => ({
  useDateNavigation: () => undefined,
}));

// The page keeps its chip, day, grouping and page in the URL; tests start on chip-1.
let urlUpdates: UrlUpdate[] = [];
async function render(ui: React.ReactElement, search = "?chip=chip-1") {
  const view = await renderAtRoute(ui, {
    url: `/execution${search}`,
    path: "/execution/",
    validateSearch: executionSearchSchema,
    searchDefaults: EXECUTION_SEARCH_DEFAULTS,
  });
  urlUpdates = view.urlUpdates;
  return view;
}
const lastUpdate = () => urlUpdates[urlUpdates.length - 1];
const lastQuery = () => lastUpdate()?.searchStr;

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({
    success: mockToastSuccess,
    error: mockToastError,
    info: vi.fn(),
    warning: vi.fn(),
  }),
}));

vi.mock("@/features/execution/ExecutionActivityChart", () => ({
  ExecutionActivityChart: ({
    days,
    selectedDate,
    onDateSelect,
  }: {
    days: number;
    selectedDate: string;
    onDateSelect: (date: string) => void;
  }) => (
    <div>
      <span>ActivityChart {days}d</span>
      <span>selected:{selectedDate}</span>
      <button type="button" onClick={() => onDateSelect("20260101")}>
        pick-day
      </button>
    </div>
  ),
}));

vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: () => <div>TaskFigure</div>,
}));

vi.mock("@/components/selectors/ChipSelector", () => ({
  ChipSelector: ({ onChipSelect }: { onChipSelect: (chip: string) => void }) => (
    <button onClick={() => onChipSelect("chip-2")}>Change chip</button>
  ),
}));

vi.mock("@/components/selectors/DateSelector", () => ({
  DateSelector: ({ onDateSelect }: { onDateSelect: (date: string) => void }) => (
    <button onClick={() => onDateSelect("20260602")}>Change date</button>
  ),
}));

vi.mock("@/components/ui/PageContainer", () => ({
  PageContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));

vi.mock("@/components/ui/PageFiltersBar", () => ({
  PageFiltersBar: Object.assign(
    ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    {
      Group: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
      Item: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    },
  ),
}));

vi.mock("@/components/ui/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));

vi.mock("@/components/ui/Skeleton/PageSkeletons", () => ({
  ExecutionPageSkeleton: () => <div>Skeleton</div>,
}));

function openSidebarAndClickCancel() {
  // Open the sidebar for the running execution.
  fireEvent.click(screen.getByText("Running Execution"));
  // Click the list-page Cancel button inside the sidebar.
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
}

describe("ExecutionPageContent cancel confirmation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = DEFAULT_DETAIL;
    // Reset the mutate implementation so callback-driven tests don't leak into others.
    mockCancelMutate.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("does not cancel immediately but shows a confirmation dialog when Cancel is clicked", async () => {
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();

    // The project-specific confirmation dialog is shown.
    expect(
      screen.getByText(
        "Are you sure you want to cancel this execution? This action cannot be undone.",
      ),
    ).toBeTruthy();
    // The cancellation is NOT triggered until the user confirms.
    expect(mockCancelMutate).not.toHaveBeenCalled();
  });

  it("shows the activity chart and lets it pick the day filter", async () => {
    await render(<ExecutionPageContent />);

    expect(screen.getByText("ActivityChart 30d")).toBeTruthy();
    expect(screen.getByText("selected:latest")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "pick-day" }));

    expect(await screen.findByText("selected:20260101")).toBeTruthy();
  });

  it("opens a non-modal details panel", async () => {
    await render(<ExecutionPageContent />);

    fireEvent.click(screen.getByText("Running Execution"));

    const panel = screen.getByRole("complementary", { name: "Execution details" });
    expect(panel.getAttribute("aria-hidden")).toBe("false");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(panel.getAttribute("aria-hidden")).toBe("true");
  });

  it("links the details panel to the execution's calibration session in this project", async () => {
    executionDetail = {
      ...DEFAULT_DETAIL,
      calibration_session: {
        calibration_session_id: "cs-1",
        chip_id: "chip-1",
        objective: "Bring up qubits",
        status: "open",
        via: "calibration_run",
        calibration_run_id: "cpr-1",
      },
    };
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    expect(
      within(panel).getByRole("link", { name: "Open calibration session" }).getAttribute("href"),
    ).toBe("/calibration-sessions/cs-1?project=project-1&from=executions&chip=chip-1");
  });

  it("shows no calibration notice for an ordinary execution", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    expect(screen.queryByTestId("execution-calibration-notice")).toBeNull();
  });

  it("browses adjacent executions without closing the panel and resets its scroll", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    const previous = within(panel).getByRole("button", {
      name: "Previous execution",
    }) as HTMLButtonElement;
    const next = within(panel).getByRole("button", { name: "Next execution" }) as HTMLButtonElement;
    expect(previous.disabled).toBe(true);
    expect(next.disabled).toBe(false);
    expect(within(panel).getByText("1 of 2 on this page")).toBeTruthy();

    panel.scrollTop = 300;
    fireEvent.click(next);
    expect(panel.scrollTop).toBe(0);
    expect(within(panel).getByRole("heading", { name: "Completed Execution" })).toBeTruthy();
    expect(within(panel).getByRole("link", { name: "View Details" }).getAttribute("href")).toBe(
      "/execution/chip-1/exec-2?project=project-1",
    );
    expect(within(panel).getByText("2 of 2 on this page")).toBeTruthy();
    expect(next.disabled).toBe(true);
    expect(previous.disabled).toBe(false);
    expect(within(panel).queryByRole("button", { name: "Cancel" })).toBeNull();

    fireEvent.click(previous);
    expect(within(panel).getByRole("heading", { name: "Running Execution" })).toBeTruthy();
  });

  it("moves focus into the panel and returns it to the last viewed execution on close", async () => {
    await render(<ExecutionPageContent />);
    const firstCard = screen.getByRole("button", {
      name: "View Running Execution execution details",
    });
    firstCard.focus();
    fireEvent.keyDown(firstCard, { key: "Enter" });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Close execution details" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Next execution" }));
    fireEvent.keyDown(document, { key: "Escape" });
    const lastCard = screen.getByRole("button", {
      name: "View Completed Execution execution details",
    });
    expect(document.activeElement).toBe(lastCard);
    expect(lastCard.getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById("execution-details-panel")?.hasAttribute("inert")).toBe(true);
  });

  it.each(["Change chip", "Next"])(
    "restores focus after %s replaces the execution list",
    async (name) => {
      await render(<ExecutionPageContent />);
      fireEvent.click(screen.getByText("Running Execution"));
      const panel = screen.getByRole("complementary", { name: "Execution details" });
      panel.scrollTop = 300;
      fireEvent.click(screen.getByRole("button", { name }));
      await waitFor(() =>
        expect(document.activeElement).toBe(
          screen.getByRole("button", { name: "View Other Execution execution details" }),
        ),
      );
      expect(panel.scrollTop).toBe(0);
      expect(panel.getAttribute("aria-hidden")).toBe("true");
    },
  );

  it("waits for the new page to load before restoring focus", async () => {
    loadingNextPage = true;
    const { rerender } = await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Skeleton")).toBeTruthy();
    loadingNextPage = false;
    rerender(<ExecutionPageContent />);
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "View Other Execution execution details" }),
    );
  });

  it("focuses the list heading when changing the date leaves no results", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    fireEvent.click(screen.getByRole("button", { name: "Change date" }));
    expect(await screen.findByText("No executions found")).toBeTruthy();
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("heading", { name: "Recent executions" }),
      ),
    );
  });

  it("returns focus to the last viewed card after navigating forward then backward", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    fireEvent.click(screen.getByRole("button", { name: "Next execution" }));
    fireEvent.click(screen.getByRole("button", { name: "Previous execution" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "View Running Execution execution details" }),
    );
  });

  it("does not close the panel for Escape handled by another dialog or during composition", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    fireEvent.keyDown(document, { key: "Escape", isComposing: true });
    expect(panel.getAttribute("aria-hidden")).toBe("false");
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.appendChild(dialog);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(panel.getAttribute("aria-hidden")).toBe("false");
    dialog.remove();
  });

  it("cancels the execution with its flow_run_id after confirming in the dialog", async () => {
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    // Confirm inside the modal.
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockCancelMutate).toHaveBeenCalledTimes(1);
    expect(mockCancelMutate.mock.calls[0][0]).toEqual({ flowRunId: "flow-123" });
  });

  it("closes the dialog without cancelling when Close is clicked", async () => {
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(
      screen.queryByText(
        "Are you sure you want to cancel this execution? This action cannot be undone.",
      ),
    ).toBeNull();
    expect(mockCancelMutate).not.toHaveBeenCalled();
  });

  it("shows a success toast when the cancellation request succeeds", async () => {
    mockCancelMutate.mockImplementation((_vars, { onSuccess }) => onSuccess());
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockToastSuccess).toHaveBeenCalledWith("Cancellation requested successfully");
    expect(mockToastError).not.toHaveBeenCalled();
  });

  it("invalidates the execution list and detail queries after a successful cancellation", async () => {
    setActiveProjectId("project-1");
    mockCancelMutate.mockImplementation((_vars, { onSuccess }) => onSuccess());
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockInvalidateQueries).toHaveBeenCalledTimes(1);
    const [{ predicate }] = mockInvalidateQueries.mock.calls[0];
    const invalidates = (...queryKey: string[]) => predicate({ queryKey });
    for (const path of ["/executions", "/executions/groups", "/executions/exec-1"]) {
      expect(invalidates(path)).toBe(true);
      expect(invalidates("browse", "project-1", path)).toBe(true);
      expect(invalidates("browse", "project-2", path)).toBe(false);
    }
    expect(invalidates("/executions/exec-2")).toBe(false);
    setActiveProjectId(null);
  });

  it("does not invalidate any query when the cancellation request fails", async () => {
    mockCancelMutate.mockImplementation((_vars, { onError }) => onError({}));
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockInvalidateQueries).not.toHaveBeenCalled();
  });

  it("shows an error toast with the server detail when cancellation fails", async () => {
    mockCancelMutate.mockImplementation((_vars, { onError }) =>
      onError({ response: { data: { detail: "Execution already finished" } } }),
    );
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockToastError).toHaveBeenCalledWith("Execution already finished");
    expect(mockToastSuccess).not.toHaveBeenCalled();
  });

  it("shows a fallback error toast when the server provides no detail", async () => {
    mockCancelMutate.mockImplementation((_vars, { onError }) => onError({}));
    await render(<ExecutionPageContent />);

    openSidebarAndClickCancel();
    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));

    expect(mockToastError).toHaveBeenCalledWith("Failed to cancel execution");
  });
});

describe("ExecutionPageContent failure investigation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
  });

  afterEach(() => {
    cleanup();
    executionDetail = DEFAULT_DETAIL;
  });

  it("opens the investigation in the floating chat, not a second sidebar", async () => {
    const log = `Traceback (most recent call last):\n${"/app/qdash/workflow/calibtasks/qubex/".repeat(20)}base.py`;
    executionDetail = { status: "failed", chip_id: "chip-1", message: log, task: [] };
    await render(<ExecutionPageContent />);

    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    // The log sits in a scrolling block beside the action, not in a squeezed alert.
    const body = within(panel).getByText((_, element) => element?.textContent === log);
    expect(body.tagName).toBe("PRE");
    expect(body.className).toContain("overflow-auto");
    expect(within(panel).getByText("Error Log").parentElement).toContainElement(
      within(panel).getByRole("button", { name: "Investigate with AI" }),
    );

    fireEvent.click(within(panel).getByRole("button", { name: "Investigate with AI" }));

    expect(mockInvestigate).toHaveBeenCalledWith(
      { executionId: "exec-1", chipId: "chip-1" },
      "mini",
    );
    // The details panel stays open underneath the floating window.
    expect(panel.getAttribute("aria-hidden")).toBe("false");
  });

  it("still offers an investigation when the failure recorded no message", async () => {
    executionDetail = { status: "failed", chip_id: "chip-1", message: "", task: [] };
    await render(<ExecutionPageContent />);

    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    expect(within(panel).getByText("No error message recorded.")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Investigate with AI" }));

    expect(mockInvestigate).toHaveBeenCalledWith(
      { executionId: "exec-1", chipId: "chip-1" },
      "mini",
    );
  });
});

describe("ExecutionPageContent status presentation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
  });

  afterEach(() => {
    cleanup();
    executionDetail = DEFAULT_DETAIL;
  });

  it("labels list statuses with text and a static icon instead of a pulse", async () => {
    await render(<ExecutionPageContent />);

    const runningCard = screen.getByRole("button", {
      name: "View Running Execution execution details",
    });
    const badge = within(runningCard).getByText("Running");
    expect(badge.className).toContain("badge-info");
    expect(badge.className).not.toContain("status-pulse");
    expect(badge.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    expect(document.querySelector(".status-pulse")).toBeNull();
  });
});

describe("ExecutionPageContent task calls", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = { ...DEFAULT_DETAIL, status: "running" };
    executionTasks = [
      { task_id: "rabi-0", task_name: "CheckRabi", qid: "0", status: "completed" },
      { task_id: "t1-0", task_name: "CheckT1", qid: "0", status: "running" },
    ];
  });

  afterEach(() => {
    cleanup();
    executionDetail = DEFAULT_DETAIL;
    executionTasks = [];
    isDetailPending = false;
    isGraphError = false;
    hasGraph = true;
  });

  const openPanel = () => {
    fireEvent.click(screen.getByText("Running Execution"));
    return screen.getByRole("complementary", { name: "Execution details" });
  };

  it("reads the execution without its tasks and summarizes the run from the graph", async () => {
    await render(<ExecutionPageContent />);
    expect(mockGetExecution).not.toHaveBeenCalled();
    expect(mockGetGraph).not.toHaveBeenCalled();
    const panel = openPanel();

    expect(mockGetExecution).toHaveBeenCalledWith("exec-1", {
      include_tasks: false,
      include_run_progress: false,
    });
    expect(mockGetGraph).toHaveBeenCalledWith("exec-1", { include_qids: false }, 5000);
    expect(within(panel).getByText("· 1 task done", { selector: ".sr-only" })).toBeTruthy();
    expect(within(panel).getByText(/now CheckT1/)).toBeTruthy();
    expect(
      within(within(panel).getByRole("list", { name: "Task calls" })).getAllByRole("listitem"),
    ).toHaveLength(2);
    expect(mockListTasks).not.toHaveBeenCalled();
    expect(mockGetTask).not.toHaveBeenCalled();
    await expectNoA11yViolations(panel);
  });

  it("reads tasks and a result on demand, and closes them for another execution", async () => {
    await render(<ExecutionPageContent />);
    const panel = openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: /^CheckRabi/ }));
    expect(mockListTasks).toHaveBeenCalledWith(
      expect.objectContaining({ execution_id: "exec-1", skip: 0, limit: 50 }),
    );
    expect(mockGetTask).not.toHaveBeenCalled();
    fireEvent.click(within(panel).getByRole("button", { name: "Details of 0-CheckRabi" }));
    expect(mockGetTask).toHaveBeenCalledWith("rabi-0");
    expect(within(panel).getByText("TaskFigure")).toBeTruthy();

    mockListTasks.mockClear();
    fireEvent.click(within(panel).getByRole("button", { name: "Next execution" }));
    expect(within(panel).queryByText("TaskFigure")).toBeNull();
    expect(
      within(panel)
        .getByRole("button", { name: /^CheckRabi/ })
        .getAttribute("aria-expanded"),
    ).toBe("false");
    expect(mockListTasks).not.toHaveBeenCalled();

    // Closing and opening the panel starts over too.
    fireEvent.click(within(panel).getByRole("button", { name: /^CheckRabi/ }));
    fireEvent.keyDown(document, { key: "Escape" });
    openPanel();
    expect(within(panel).queryByRole("list", { name: "CheckRabi tasks" })).toBeNull();
  });

  it("reloads the graph and the tasks once the open execution ends", async () => {
    const { rerender } = await render(<ExecutionPageContent />);
    openPanel();
    expect(mockInvalidateQueries).not.toHaveBeenCalled();

    executionDetail = { ...DEFAULT_DETAIL, status: "completed" };
    rerender(<ExecutionPageContent />);
    const invalidated = (path: string) =>
      mockInvalidateQueries.mock.calls.some(([{ predicate }]) =>
        predicate({ queryKey: ["browse", "project-1", path] }),
      );
    expect(invalidated("/executions/exec-1/graph")).toBe(true);
    expect(invalidated("/task-results")).toBe(true);
    expect(mockGetGraph).toHaveBeenLastCalledWith("exec-1", { include_qids: false }, false);
  });

  it.each([true, false])(
    "offers a retry when the graph cannot be read (earlier graph kept: %s)",
    async (kept) => {
      const { rerender } = await render(<ExecutionPageContent />);
      const panel = openPanel();
      expect(within(panel).queryByRole("alert")).toBeNull();

      // The reload at the end of the run fails, and nothing polls any more.
      executionDetail = { ...DEFAULT_DETAIL, status: "completed" };
      isGraphError = true;
      hasGraph = kept;
      rerender(<ExecutionPageContent />);
      expect(within(panel).getByRole("alert").textContent).toContain(
        kept ? "They may be out of date" : "Could not load the tasks",
      );
      expect(within(panel).queryByRole("list", { name: "Task calls" }) !== null).toBe(kept);
      await expectNoA11yViolations(panel);

      fireEvent.click(within(panel).getByRole("button", { name: "Retry" }));
      expect(mockRefetchGraph).toHaveBeenCalledTimes(1);

      isGraphError = false;
      hasGraph = true;
      rerender(<ExecutionPageContent />);
      expect(within(panel).queryByRole("alert")).toBeNull();
    },
  );

  it("asks for no graph of a transform step, even before its metadata arrives", async () => {
    executionDetail = { status: "completed", note: { step_kind: "transform" }, task: [] };
    executionTasks = [];
    isDetailPending = true;
    const { rerender } = await render(<ExecutionPageContent />);
    const panel = openPanel();
    expect(within(panel).getByText("Loading details...")).toBeTruthy();
    expect(mockGetGraph).not.toHaveBeenCalled();
    expect(within(panel).queryByText("No tasks were recorded")).toBeNull();

    isDetailPending = false;
    rerender(<ExecutionPageContent />);
    expect(within(panel).queryByText("Loading details...")).toBeNull();
    expect(mockGetGraph).not.toHaveBeenCalled();
    expect(within(panel).queryByText("No tasks were recorded")).toBeNull();
  });
});

type ListOptions = {
  query: { enabled?: boolean; queryKey?: unknown[] };
  request?: { headers: Record<string, string> };
};

function latestCall(mock: { mock: { calls: unknown[][] } }) {
  const calls = mock.mock.calls;
  return calls[calls.length - 1] as [ListArgs, ListOptions] | undefined;
}

const SESSION_ROW = {
  kind: "agent_session",
  sort_at: "2026-06-03T00:00:00Z",
  agent_session: {
    session_id: "session-1",
    project_id: "project-1",
    chip_id: "chip-1",
    created_by: "alice",
    created_at: "2026-06-02T00:00:00Z",
    updated_at: "2026-06-03T00:00:00Z",
    expires_at: "2026-06-04T00:00:00Z",
    status: "waiting_for_human",
    stored_status: "waiting_for_human",
    active_intervention_id: "int-1",
    qids: ["Q00"],
    allowed_tasks: ["CheckRabi"],
    autonomy: "auto",
    skill_name: "qdash-one-qubit-calibration",
    model_name: "",
    counts: {
      actions: 4,
      max_actions: 20,
      measurements: 2,
      pending_dispatch: 0,
      dispatch_failed: 0,
      in_flight: 0,
      rejected_proposals: 1,
      open_interventions: 1,
      decisions: 1,
    },
    latest_activity_at: "2026-06-03T00:00:00Z",
    missing: [],
  },
  children: [
    {
      action_id: "act-1",
      sequence: 1,
      attempt: 1,
      task_name: "CheckRabi",
      qid: "Q00",
      in_filter: true,
      execution: {
        execution_id: "agent-exec-1",
        name: "agent:CheckRabi-agent-exec-1",
        status: "completed",
        start_at: "2026-06-02T01:00:00Z",
        tags: [],
        note: {},
      },
    },
    {
      action_id: "act-2",
      sequence: 2,
      attempt: 2,
      task_name: "CheckRabi",
      qid: "Q00",
      in_filter: true,
      execution: {
        execution_id: "agent-exec-2",
        name: "agent:CheckRabi-agent-exec-2",
        status: "failed",
        start_at: "2026-06-03T00:00:00Z",
        tags: [],
        note: {},
      },
    },
  ],
  children_total: 2,
  children_in_filter: 2,
  children_omitted: 0,
};

const MANUAL_ROW = {
  kind: "execution",
  execution: {
    execution_id: "exec-1",
    name: "Running Execution",
    status: "running",
    start_at: "2026-06-01T00:00:00Z",
    tags: [],
    note: {},
  },
  children: [],
};

const CALIBRATION_ROW = {
  kind: "calibration_session",
  sort_at: "2026-06-05T00:00:00Z",
  calibration_session: {
    calibration_session_id: "cs-1",
    project_id: "project-1",
    chip_id: "chip-1",
    objective: "Shorten the 0-1 ZX90",
    status: "closed",
    created_by: "alice",
    created_at: "2026-06-04T00:00:00Z",
    closed_at: "2026-06-05T02:00:00Z",
    targets: ["0", "1", "0-1"],
    counts: {
      runs: 2,
      agent_sessions: 1,
      executions: 3,
      executions_in_filter: 3,
      running: 0,
      failed: 1,
      unknown_dispatch: 0,
      decisions: 5,
    },
    first_activity_at: "2026-06-04T00:00:00Z",
    latest_activity_at: "2026-06-05T00:00:00Z",
    recommendation: null,
  },
  runs: [
    {
      run_id: "cpr-1",
      run_name: "zx90_q0_q1_c03",
      dispatch_status: "dispatched",
      requested_by: "alice",
      requested_at: "2026-06-04T01:00:00Z",
      decision_id: "cd-12345678",
      targets: ["0", "1"],
      executions: [
        {
          execution_id: "pipe-exec-1",
          name: "zx90_q0_q1_c03_step1",
          status: "failed",
          start_at: "2026-06-04T01:00:00Z",
          tags: [],
          note: {},
        },
      ],
      executions_total: 1,
      executions_in_filter: 1,
    },
    {
      run_id: "cpr-2",
      run_name: "zx90_q0_q1_c04",
      dispatch_status: "rejected",
      requested_by: "alice",
      requested_at: "2026-06-04T02:00:00Z",
      decision_id: null,
      targets: [],
      executions: [],
      executions_total: 0,
      executions_in_filter: 0,
    },
  ],
  runs_omitted: 0,
  nested_agent_sessions: [
    {
      agent_session: SESSION_ROW.agent_session,
      children: SESSION_ROW.children,
      children_total: 2,
      children_in_filter: 2,
      children_omitted: 0,
    },
  ],
  nested_agent_sessions_omitted: 0,
  children: [],
};

describe("ExecutionPageContent calibration session groups", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = DEFAULT_DETAIL;
    currentProjectId = "project-1";
    groupedError = false;
    groupedItems = [CALIBRATION_ROW, MANUAL_ROW];
    groupedSummary = {
      total: 2,
      total_executions: 4,
      grouped_executions: 3,
      agent_sessions: 0,
      calibration_sessions: 1,
    };
  });

  afterEach(() => {
    cleanup();
    groupedItems = null;
  });

  it("shows the objective, its records' counts, and links in the open project", async () => {
    await render(<ExecutionPageContent />);
    expect(screen.getByText("Shorten the 0-1 ZX90")).toBeTruthy();
    expect(
      screen.getByText("4 executions, 3 of them in 1 calibration session; 2 rows"),
    ).toBeTruthy();
    expect(
      screen.getByText(/2 runs · 1 agent session · 3 executions · 1 failed · 5 decisions/),
    ).toBeTruthy();
    // Each recorded target is a qubit tile, as everywhere a qubit or coupling is named.
    const targets = screen.getByTestId("calibration-session-targets");
    expect(within(targets).getByText("Targets")).toBeTruthy();
    expect(["0", "1", "0-1"].every((qid) => within(targets).getByText(qid))).toBe(true);
    // Closed says nothing about the objective; no recommendation was recorded, so none is shown.
    expect(screen.getByText("Closed")).toBeTruthy();
    expect(screen.queryByText(/Recommends/)).toBeNull();
    expect(
      screen.getByRole("link", { name: "Open calibration session" }).getAttribute("href"),
    ).toBe("/calibration-sessions/cs-1?project=project-1&from=executions&chip=chip-1");
    expect(screen.queryByText("zx90_q0_q1_c03_step1")).toBeNull();
  });

  it("expands to every run with its step executions and the nested agent session", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByRole("button", { expanded: false, name: /Shorten the 0-1 ZX90/ }));
    expect(screen.getByText("zx90_q0_q1_c03_step1")).toBeTruthy();
    expect(screen.getByText(/Carries out decision cd-12345/)).toBeTruthy();
    expect(screen.getByText("Refused before it started; nothing ran.")).toBeTruthy();
    // The nested agent session keeps its own row and does not repeat the parent link.
    expect(screen.getByText("qdash-one-qubit-calibration")).toBeTruthy();
    expect(screen.queryAllByRole("link", { name: /Calibration session:/ })).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { expanded: false, name: /qdash-one-qubit/ }));
    fireEvent.click(screen.getByText("zx90_q0_q1_c03_step1"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    // Browsing covers the run's step, the agent session's two children, and the manual run.
    expect(within(panel).getByText("1 of 4 on this page")).toBeTruthy();
  });
});

const AUTOMATIC_ROW = {
  kind: "calibration_session",
  sort_at: "2026-06-06T00:00:00Z",
  calibration_session: {
    ...CALIBRATION_ROW.calibration_session,
    calibration_session_id: "cs-auto-1",
    objective: "Workflow nightly_1q",
    status: "open",
    origin: "automatic",
    closed_at: null,
    targets: [],
    counts: {
      runs: 1,
      agent_sessions: 0,
      executions: 2,
      executions_in_filter: 2,
      running: 0,
      failed: 0,
      unknown_dispatch: 0,
      decisions: 0,
    },
  },
  runs: [
    {
      run_id: "cpr-flow-1",
      run_kind: "workflow",
      run_name: "nightly_1q",
      trigger: "schedule",
      dispatch_status: "dispatched",
      requested_by: "alice",
      requested_at: "2026-06-06T00:00:00Z",
      decision_id: null,
      targets: [],
      executions: [
        {
          execution_id: "flow-step-1",
          name: "nightly_1q_bringup",
          status: "completed",
          start_at: "2026-06-06T00:00:00Z",
          tags: [],
          note: {},
        },
        {
          execution_id: "flow-step-2",
          name: "nightly_1q_rabi",
          status: "completed",
          start_at: "2026-06-06T00:05:00Z",
          tags: [],
          note: {},
        },
      ],
      executions_total: 2,
      executions_in_filter: 2,
    },
  ],
  runs_omitted: 0,
  nested_agent_sessions: [],
  nested_agent_sessions_omitted: 0,
  children: [],
};

describe("ExecutionPageContent automatic calibration sessions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = DEFAULT_DETAIL;
    currentProjectId = "project-1";
    groupedError = false;
    groupedItems = [AUTOMATIC_ROW, MANUAL_ROW];
    groupedSummary = {
      total: 2,
      total_executions: 3,
      grouped_executions: 2,
      agent_sessions: 0,
      calibration_sessions: 1,
    };
  });

  afterEach(() => {
    cleanup();
    groupedItems = null;
  });

  it("shows a scheduled workflow run as one row with every step execution", async () => {
    await render(<ExecutionPageContent />);
    expect(screen.getByText("Automatic")).toBeTruthy();
    expect(screen.getByText(/1 run · 2 executions/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { expanded: false, name: /Workflow nightly_1q/ }));
    const runs = screen.getByRole("list", { name: "Runs" });
    expect(within(runs).getByText("nightly_1q")).toBeTruthy();
    expect(within(runs).getByText("Workflow")).toBeTruthy();
    expect(within(runs).getByText("Scheduled")).toBeTruthy();
    expect(within(runs).getByText("nightly_1q_bringup")).toBeTruthy();
    expect(within(runs).getByText("nightly_1q_rabi")).toBeTruthy();
  });
});

describe("ExecutionPageContent agent session groups", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = DEFAULT_DETAIL;
    currentProjectId = "project-1";
    groupedError = false;
    groupedItems = [SESSION_ROW, MANUAL_ROW];
    groupedSummary = { total: 2, total_executions: 3, grouped_executions: 2, agent_sessions: 1 };
  });

  afterEach(() => {
    cleanup();
    groupedItems = null;
    executionDetail = DEFAULT_DETAIL;
  });

  it("shows a session as one row with its own status and explains the counts", async () => {
    await render(<ExecutionPageContent />);

    expect(screen.getByText("qdash-one-qubit-calibration")).toBeTruthy();
    // The group status is the session's, not a failure of its last execution.
    expect(screen.getByText("Paused for an expert")).toBeTruthy();
    expect(screen.getByText(/Waiting for an expert/)).toBeTruthy();
    expect(screen.getByText("3 executions, 2 of them in 1 agent session; 2 rows")).toBeTruthy();
    expect(screen.getByText(/1 rejected proposal/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open session graph" }).getAttribute("href")).toBe(
      "/execution/chip-1/sessions/session-1?project=project-1",
    );
    // Children stay folded until the row is expanded.
    expect(screen.queryByText("agent:CheckRabi-agent-exec-1")).toBeNull();
    const lastCall = latestCall(mockListGroups);
    expect(lastCall?.[1].query.enabled).toBe(true);
    expect(latestCall(mockListExecutions)?.[1].query.enabled).toBe(false);
  });

  it("expands a session and opens a child in the existing details panel", async () => {
    await render(<ExecutionPageContent />);
    const toggle = screen.getByRole("button", { expanded: false, name: /qdash-one-qubit/ });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("agent:CheckRabi-agent-exec-1")).toBeTruthy();
    expect(screen.getByText("#2 · try 2")).toBeTruthy();

    fireEvent.click(screen.getByText("agent:CheckRabi-agent-exec-2"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    expect(panel.getAttribute("aria-hidden")).toBe("false");
    // Browsing covers the visible executions: both children and the manual run.
    expect(within(panel).getByText("2 of 3 on this page")).toBeTruthy();

    fireEvent.click(toggle);
    expect(screen.queryByText("agent:CheckRabi-agent-exec-1")).toBeNull();
  });

  it("links the details panel to the execution's agent session", async () => {
    executionDetail = {
      ...DEFAULT_DETAIL,
      chip_id: "chip-1",
      agent_session: {
        session_id: "session-1",
        linked: true,
        action_id: "act-1",
        status: "active",
      },
    };
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByText("Running Execution"));
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    expect(within(panel).getByText(/One measurement of agent session/)).toBeTruthy();
    expect(
      within(panel).getByRole("link", { name: "Open session graph" }).getAttribute("href"),
    ).toBe("/execution/chip-1/sessions/session-1");
  });

  it("switches to the calibration session view on the same chip, in this project", async () => {
    await render(<ExecutionPageContent />);
    const views = screen.getByRole("navigation", { name: "Execution views" });
    const executions = within(views).getByRole("link", { name: "Executions" });
    const sessions = within(views).getByRole("link", { name: "Calibration sessions" });

    expect(executions.getAttribute("aria-current")).toBe("page");
    expect(sessions.getAttribute("aria-current")).toBeNull();
    expect(sessions.getAttribute("href")).toBe(
      "/calibration-sessions?chip=chip-1&project=project-1",
    );
    // Grouping stays the default view of this list.
    expect(
      (screen.getByRole("checkbox", { name: "Group sessions" }) as HTMLInputElement).checked,
    ).toBe(true);
  });

  it("switches to the flat list without grouping", async () => {
    await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Group sessions" }));

    await waitFor(() => expect(latestCall(mockListExecutions)?.[1].query.enabled).toBe(true));
    expect(latestCall(mockListGroups)?.[1].query.enabled).toBe(false);
    expect(screen.queryByText("qdash-one-qubit-calibration")).toBeNull();
    expect(screen.getByText("40 executions")).toBeTruthy();
    expect(screen.getByText("Completed Execution")).toBeTruthy();
  });

  it("resets expanded groups and the panel when the project changes", async () => {
    const { rerender } = await render(<ExecutionPageContent />);
    fireEvent.click(screen.getByRole("button", { expanded: false, name: /qdash-one-qubit/ }));
    fireEvent.click(screen.getByText("agent:CheckRabi-agent-exec-1"));
    expect(
      screen.getByRole("complementary", { name: "Execution details" }).getAttribute("aria-hidden"),
    ).toBe("false");

    currentProjectId = "project-2";
    rerender(<ExecutionPageContent />);

    expect(document.getElementById("execution-details-panel")?.getAttribute("aria-hidden")).toBe(
      "true",
    );
    expect(screen.queryByText("agent:CheckRabi-agent-exec-1")).toBeNull();
    // The grouped request is pinned to the new project.
    const options = latestCall(mockListGroups)?.[1];
    expect(options?.query.queryKey).toContain("project-2");
    expect(options?.request?.headers["X-Project-Id"]).toBe("project-2");
  });

  it("gives a session card the accent of an execution card in the same state", async () => {
    const sessionCard = async (status: string) => {
      groupedItems = [
        { ...SESSION_ROW, agent_session: { ...SESSION_ROW.agent_session, status } },
        MANUAL_ROW,
      ];
      const view = await render(<ExecutionPageContent />);
      const card = screen.getByTestId("agent-session-card");
      const className = card.className;
      view.unmount();
      return className;
    };

    // The manual row is a running execution card.
    await render(<ExecutionPageContent />);
    const runningCard = screen.getByRole("button", {
      name: "View Running Execution execution details",
    });
    expect(runningCard.className).toContain("border-l-info");
    cleanup();

    const active = await sessionCard("active");
    expect(active).toContain("border-l-4");
    expect(active).toContain("border-l-info");
    expect(await sessionCard("completed")).toContain("border-l-success");
    expect(await sessionCard("cancelled")).toContain("border-l-neutral");
    expect(await sessionCard("waiting_for_human")).toContain("border-l-warning");
    const expired = await sessionCard("expired");
    expect(expired).toContain("border-l-base-300");
    expect(expired).not.toMatch(/border-l-(info|success|warning|error|neutral)/);
  });

  it("reports a grouped list that cannot be loaded", async () => {
    groupedError = true;
    await render(<ExecutionPageContent />);
    expect(screen.getByRole("alert").textContent).toContain(
      "Execution history could not be loaded",
    );
  });
});

describe("ExecutionPageContent view kept in the URL", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadingNextPage = false;
    executionDetail = DEFAULT_DETAIL;
    groupedItems = null;
    groupedError = false;
    currentProjectId = "project-1";
    chipList = DEFAULT_CHIPS;
  });

  afterEach(() => {
    cleanup();
  });

  const viewDetailsHref = () => {
    const panel = screen.getByRole("complementary", { name: "Execution details" });
    return within(panel).getByRole("link", { name: "View Details" }).getAttribute("href") ?? "";
  };

  it("opens an old bookmark as the grouped latest runs on the first page", async () => {
    await render(<ExecutionPageContent />, "?chip=chip-1");

    const [args, options] = latestCall(mockListGroups) ?? [];
    expect(options?.query.enabled).toBe(true);
    expect(args).toMatchObject({ chip_id: "chip-1", skip: 0 });
    expect(args?.date).toBeUndefined();
    expect(latestCall(mockListExecutions)?.[1].query.enabled).toBe(false);
    expect(
      (screen.getByRole("checkbox", { name: "Group sessions" }) as HTMLInputElement).checked,
    ).toBe(true);
    expect(screen.getByText("selected:latest")).toBeTruthy();
  });

  it("reads invalid values as the defaults, before the first request", async () => {
    await render(<ExecutionPageContent />, "?chip=chip-1&date=20261345&flat=maybe&page=-4");

    // No request ever carries the invalid day or page.
    for (const [args] of [...mockListGroups.mock.calls, ...mockListExecutions.mock.calls]) {
      expect((args as ListArgs).date).toBeUndefined();
      expect((args as ListArgs).skip).toBe(0);
    }
    expect(latestCall(mockListGroups)?.[1].query.enabled).toBe(true);
    expect(screen.getByText("selected:latest")).toBeTruthy();
  });

  it("restores a day, the flat list and page 2, and links the execution page back to them", async () => {
    await render(<ExecutionPageContent />, `?chip=chip-1&date=${BUSY_DAY}&flat=true&page=2`);

    // The very first flat request already asks for that day and page.
    const [first] = mockListExecutions.mock.calls[0] as [ListArgs];
    expect(first).toMatchObject({ chip_id: "chip-1", date: BUSY_DAY, skip: 20 });
    expect(latestCall(mockListExecutions)?.[1].query.enabled).toBe(true);
    // The flat list belongs to the project it shows, like the grouped one; the options that build
    // this key also pin the request (see `browseScope.test.ts`).
    expect(latestCall(mockListExecutions)?.[1].query.queryKey?.slice(0, 2)).toEqual([
      "browse",
      "project-1",
    ]);
    expect(latestCall(mockListGroups)?.[1].query.enabled).toBe(false);
    expect(screen.getByText("Page 2 of 2")).toBeTruthy();
    expect(screen.getByText(`selected:${BUSY_DAY}`)).toBeTruthy();

    fireEvent.click(screen.getByText("Other Execution"));
    const href = viewDetailsHref();
    expect(href).toBe(
      `/execution/chip-1/exec-3?project=project-1&date=${BUSY_DAY}&flat=true&page=2`,
    );
  });

  it("moves a page past the end to the last page without a history entry", async () => {
    await render(<ExecutionPageContent />, "?chip=chip-1&page=9");

    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?chip=chip-1&page=2", history: "replace" }),
    );
  });

  it("adds a history entry for each change, so Back returns to the previous view", async () => {
    const { back } = await render(<ExecutionPageContent />, "?chip=chip-1");

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(lastQuery()).toBe("?chip=chip-1&page=2"));
    expect(lastUpdate()?.history).toBe("push");

    fireEvent.click(screen.getByRole("checkbox", { name: "Group sessions" }));
    await waitFor(() => expect(lastQuery()).toBe("?chip=chip-1&flat=true"));
    expect(lastUpdate()?.history).toBe("push");

    fireEvent.click(screen.getByText("pick-day"));
    await waitFor(() => expect(lastQuery()).toBe("?chip=chip-1&flat=true&date=20260101"));

    // Back to the earlier entries renders their views again.
    await back();
    expect(latestCall(mockListExecutions)?.[0]).toMatchObject({ skip: 0 });
    expect(latestCall(mockListExecutions)?.[0].date).toBeUndefined();
    await back();
    expect(latestCall(mockListGroups)?.[0]).toMatchObject({ skip: 20 });
    expect(latestCall(mockListGroups)?.[1].query.enabled).toBe(true);
  });

  it("resets the day and page when another chip is picked", async () => {
    await render(<ExecutionPageContent />, `?chip=chip-1&date=${BUSY_DAY}&flat=true&page=2`);

    fireEvent.click(screen.getByRole("button", { name: "Change chip" }));

    // The flat list stays; the old chip's day and page do not.
    await waitFor(() => expect(lastQuery()).toBe("?chip=chip-2&flat=true"));
    expect(lastUpdate()?.history).toBe("push");
    expect(latestCall(mockListExecutions)?.[0]).toMatchObject({ chip_id: "chip-2", skip: 0 });
    expect(latestCall(mockListExecutions)?.[0].date).toBeUndefined();
  });

  it("drops the day and page when the project is switched", async () => {
    const { rerender, goTo } = await render(
      <ExecutionPageContent />,
      `?chip=chip-1&date=${BUSY_DAY}&page=2`,
    );
    // The switch adds an entry without the chip, and the new project's chips are loading.
    chipList = null;
    await goTo(`/execution?date=${BUSY_DAY}&page=2&project=project-2`);
    currentProjectId = "project-2";
    rerender(<ExecutionPageContent />);
    expect(urlUpdates).toHaveLength(1);

    // Its default chip is picked with the old day and page dropped, in one update.
    chipList = DEFAULT_CHIPS;
    rerender(<ExecutionPageContent />);
    await waitFor(() =>
      expect(lastUpdate()).toEqual({
        searchStr: "?project=project-2&chip=chip-1",
        history: "replace",
      }),
    );
    expect(urlUpdates).toHaveLength(2);
    expect(latestCall(mockListGroups)?.[0]).toMatchObject({ chip_id: "chip-1", skip: 0 });
    expect(latestCall(mockListGroups)?.[0].date).toBeUndefined();
  });

  it("asks for no list while the chip is not one of the open project's", async () => {
    // Back to another project's entry: its chip shows before that project's chips load.
    chipList = null;
    const { rerender } = await render(
      <ExecutionPageContent />,
      `?chip=chip-9&date=${BUSY_DAY}&page=2`,
    );
    expect(screen.getByText("Skeleton")).toBeTruthy();
    for (const [, options] of [...mockListGroups.mock.calls, ...mockListExecutions.mock.calls]) {
      expect((options as ListOptions).query.enabled).toBe(false);
    }

    // The project's chips do not include it: still nothing is asked for that chip.
    chipList = DEFAULT_CHIPS;
    rerender(<ExecutionPageContent />);
    expect(latestCall(mockListGroups)?.[1].query.enabled).toBe(false);
    expect(latestCall(mockListExecutions)?.[1].query.enabled).toBe(false);
  });

  it("keeps the view when Back returns to an entry of another project", async () => {
    const { rerender, goTo, back } = await render(
      <ExecutionPageContent />,
      `?chip=chip-1&date=${BUSY_DAY}&page=2&project=project-1`,
    );
    // Switching to project-2 adds an entry without the chip; once that project's chips load,
    // its default chip is picked.
    chipList = null;
    await goTo(`/execution?date=${BUSY_DAY}&page=2&project=project-2`);
    currentProjectId = "project-2";
    rerender(<ExecutionPageContent />);
    chipList = DEFAULT_CHIPS;
    rerender(<ExecutionPageContent />);
    await waitFor(() => expect(lastQuery()).toBe("?project=project-2&chip=chip-1"));
    const updatesBeforeBack = urlUpdates.length;

    // Back restores the earlier entry, which names its own chip with its project.
    await back();
    currentProjectId = "project-1";
    rerender(<ExecutionPageContent />);

    expect(urlUpdates).toHaveLength(updatesBeforeBack);
    expect(latestCall(mockListGroups)?.[0]).toMatchObject({ date: BUSY_DAY, skip: 20 });
    expect(latestCall(mockListGroups)?.[1].query.queryKey).toContain("project-1");
  });
});
