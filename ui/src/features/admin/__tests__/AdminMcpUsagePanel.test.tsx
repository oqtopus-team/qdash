import { QueryClient, QueryClientProvider, hashKey } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { getGetAdminMcpUsageSummaryQueryKey } from "@/client/admin/admin";
import { AdminMcpUsagePanel } from "@/features/admin/AdminMcpUsagePanel";
import type {
  GetAdminMcpUsageSummaryParams,
  GetAdminMcpUsageTimeseriesParams,
  McpUsageItem,
  McpUsageSummaryResponse,
  McpUsageTimeseriesPoint,
  McpUsageTimeseriesResponse,
  McpUsageTotals,
  ProjectListItem,
} from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { stubCanvas2d } from "@/test/canvas2d";

import { renderAdmin } from "./renderAdmin";

interface QueryState<T> {
  data?: { data: T };
  error?: unknown;
  isError: boolean;
  isFetching: boolean;
  isPlaceholderData: boolean;
}

type PlaceholderData = (
  previousData: unknown,
  previousQuery: { queryHash: string } | undefined,
) => unknown;

const mocks = vi.hoisted(() => ({
  summary: {} as QueryState<McpUsageSummaryResponse>,
  timeseries: {} as QueryState<McpUsageTimeseriesResponse>,
  summaryParams: vi.fn(),
  timeseriesParams: vi.fn(),
  refetchSummary: vi.fn(),
  refetchTimeseries: vi.fn(),
  listAllProjects: vi.fn(),
  placeholderData: undefined as PlaceholderData | undefined,
}));

vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => false }));
vi.mock("@/client/admin/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/admin/admin")>()),
  listAllProjects: mocks.listAllProjects,
  useGetAdminMcpUsageSummary: (
    params: GetAdminMcpUsageSummaryParams,
    options: { query: { placeholderData: PlaceholderData } },
  ) => {
    mocks.summaryParams(params);
    mocks.placeholderData = options.query.placeholderData;
    return { ...mocks.summary, refetch: mocks.refetchSummary };
  },
  useGetAdminMcpUsageTimeseries: (params: GetAdminMcpUsageTimeseriesParams) => {
    mocks.timeseriesParams(params);
    return { ...mocks.timeseries, refetch: mocks.refetchTimeseries };
  },
}));

const NOW = Date.parse("2026-12-29T12:34:56Z");
const PROJECTS: ProjectListItem[] = [
  { project_id: "p1", name: "First", owner_user_id: "u1", owner_username: "alice" },
  { project_id: "p2", name: "Second", owner_user_id: "u2", owner_username: "bob" },
];

const TOTALS: McpUsageTotals = {
  call_count: 1200,
  error_count: 30,
  error_counts: { timeout: 20, not_found: 10 },
  truncated_count: 5,
  truncation_known_count: 50,
  oversized_count: 12,
  retry_count: 6,
  avg_duration_ms: 250,
  max_duration_ms: 4000,
  avg_response_bytes: 2048,
  max_response_bytes: 1_572_864,
};
const CHIPS: McpUsageItem = {
  ...TOTALS,
  tool: "qdash_list_chips",
  source: "mcp",
  mcp_version: "1.13.0",
  client_names: ["claude-code", "codex"],
};
const FLOW: McpUsageItem = {
  ...CHIPS,
  tool: "qdash_get_flow",
  source: "code_mode",
  error_count: 0,
  error_counts: {},
  truncated_count: 0,
  truncation_known_count: 0,
  client_names: [],
};
const POINT: McpUsageTimeseriesPoint = {
  bucket_start: "2026-12-28T00:00:00Z",
  calls: 10,
  errors: 1,
  truncated: 1,
  truncation_checked: 5,
  oversized: 0,
  retry_count: 0,
  mean_duration_ms: 120,
  max_response_bytes: 100,
};

const loaded = <T,>(data: T): QueryState<T> => ({
  data: { data },
  isError: false,
  isFetching: false,
  isPlaceholderData: false,
});
const failed = <T,>(): QueryState<T> => ({
  error: { response: { status: 400, data: { detail: "since must be before until" } } },
  isError: true,
  isFetching: false,
  isPlaceholderData: false,
});
const summaryOf = (
  totals: Partial<McpUsageTotals> = {},
  items = [CHIPS, FLOW],
): McpUsageSummaryResponse => ({
  window_start: "2026-12-22T12:00:00Z",
  window_end: "2026-12-29T12:34:56Z",
  oversized_threshold_bytes: 65_536,
  totals: { ...TOTALS, ...totals },
  items,
  total_items: items.length,
  has_more: false,
});
const timeseriesOf = (points: McpUsageTimeseriesPoint[]): McpUsageTimeseriesResponse => ({
  window: { start: "2026-12-22T12:00:00Z", end: "2026-12-29T12:34:56Z" },
  granularity: "day",
  points,
});

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(Date, "now").mockReturnValue(NOW);
  mocks.summary = loaded(summaryOf());
  mocks.timeseries = loaded(
    timeseriesOf([POINT, { ...POINT, bucket_start: "2026-12-29T00:00:00Z", calls: 20 }]),
  );
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

let client: QueryClient;
const panelOf = (totalProjects = PROJECTS.length) => (
  <QueryClientProvider client={client}>
    <AdminMcpUsagePanel projects={PROJECTS} totalProjects={totalProjects} />
  </QueryClientProvider>
);
const renderPanel = (totalProjects?: number) =>
  renderAdmin(panelOf(totalProjects), "/admin?tab=mcp-usage");
const kpi = (title: string) => {
  const list = screen.getByRole("list", { name: "MCP usage totals" });
  const item = within(list)
    .getAllByRole("listitem")
    .find((element) => within(element).queryByText(title));
  return item?.textContent?.replace(title, "");
};
const rowOf = (tool: string) => {
  const row = screen.getByRole("button", { name: tool }).closest("tr");
  if (!row) throw new Error(`No row for ${tool}`);
  return within(row)
    .getAllByRole("cell")
    .map(({ textContent }) => textContent);
};

async function clickToolButton(name: string) {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
  });
}

// The chart legends have buttons with the same names.
const sortTableBy = (label: string) =>
  fireEvent.click(within(screen.getByRole("table")).getByRole("button", { name: label }));

// Base UI commits a mouse click on an item only after a pointerdown on that item.
async function pickOption(name: string) {
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  await act(async () => {
    fireEvent.click(option);
  });
}

const openProjects = () => fireEvent.click(screen.getByRole("button", { name: "Show options" }));
const pickRange = (name: string) => {
  fireEvent.click(screen.getByRole("combobox", { name: "Time range" }));
  return pickOption(name);
};
const pickSource = (name: string) => {
  fireEvent.click(screen.getByRole("combobox", { name: "Source" }));
  return pickOption(name);
};

describe("AdminMcpUsagePanel", () => {
  it("restores the usage scope, chart filter and ranking from a shared link", async () => {
    const { router, back } = await renderAdmin(
      panelOf(),
      "/admin?project=p1&tab=mcp-usage&projectId=p2&range=24h&source=mcp&sortBy=calls&tool=qdash_get_flow#charts",
    );
    const scope = { project_id: "p2", source: "mcp", since: "2026-12-28T12:00:00.000Z" };
    expect(mocks.summaryParams).toHaveBeenLastCalledWith(
      expect.objectContaining({ ...scope, sort_by: "calls" }),
    );
    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith({ ...scope, tool: "qdash_get_flow" });
    await clickToolButton("Clear tool filter qdash_get_flow");
    expect(router.state.location.search).not.toHaveProperty("tool");
    expect(router.state.location.search).toMatchObject({ project: "p1", projectId: "p2" });
    expect(router.state.location.hash).toBe("charts");
    await back();
    expect(screen.getByRole("button", { name: "Clear tool filter qdash_get_flow" })).toBeDefined();
  });

  it("asks for the past week of every project, from the same hour for totals and charts", async () => {
    await renderPanel();

    const since = "2026-12-22T12:00:00.000Z";
    expect(mocks.summaryParams).toHaveBeenLastCalledWith({
      since,
      source: "all",
      sort_by: "errors",
      limit: 100,
    });
    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith({ since });
  });

  it("shows each rate with the counts it comes from", async () => {
    await renderPanel();

    expect(kpi("Total calls")).toBe("1,200Mean duration 250 ms");
    expect(kpi("Error rate")).toBe("2.5%30 of 1,200 calls");
    expect(kpi("Truncation rate")).toBe("10%5 of 50 checked calls");
    expect(kpi("Oversized responses")).toBe("121% of calls, 64 KiB or more");
    expect(kpi("Retries")).toBe("60.5% of calls");
    expect(kpi("Max response size")).toBe("1.5 MiBMean 2 KiB");
  });

  it("shows no truncation rate when no call was checked", async () => {
    mocks.summary = loaded(summaryOf({ truncated_count: 0, truncation_known_count: 0 }));
    await renderPanel();

    expect(kpi("Truncation rate")).toBe("—No calls checked");
  });

  it("draws both charts from the time series", async () => {
    await renderPanel();

    expect(
      screen.getByRole("img", { name: /^Calls per UTC day, all tools\. 4 of 4 series shown/ }),
    ).toBeDefined();
    expect(
      screen.getByRole("img", {
        name: /^Rates and mean duration per UTC day, all tools\. 3 of 3 series shown/,
      }),
    ).toBeDefined();
  });

  it("keeps the canvases, and so their zoom, when only the table changes", async () => {
    stubCanvas2d(600);
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const { container } = await renderPanel();
    const before = [...container.querySelectorAll("canvas")];
    expect(before).toHaveLength(2);

    await act(async () => {
      sortTableBy("Calls");
    });

    expect([...container.querySelectorAll("canvas")]).toEqual(before);
    expect(before.every((canvas) => canvas.isConnected)).toBe(true);
  });

  it("breaks the usage down by tool", async () => {
    await renderPanel();

    expect(rowOf("qdash_list_chips")).toEqual([
      "qdash_list_chipsmcp",
      "1,200",
      "30 (2.5%)timeout ×20",
      "5 / 50",
      "12",
      "6",
      "250 ms / 4 s",
      "1.5 MiB",
      "1.13.0claude-code, codex",
    ]);
    const flow = rowOf("qdash_get_flow");
    expect(flow[2]).toBe("0 (0%)");
    expect(flow[3]).toBe("—");
    expect(flow[8]).toBe("1.13.0Unknown client");
  });

  it("says when the table leaves rows out", async () => {
    mocks.summary = loaded({ ...summaryOf(), total_items: 120, has_more: true });
    await renderPanel();

    expect(screen.getByText(/Showing the first 2 of 120 rows/)).toBeDefined();
  });

  it("limits the charts to the selected tool until the filter is cleared", async () => {
    await renderPanel();
    await clickToolButton("qdash_get_flow");

    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith(
      expect.objectContaining({ tool: "qdash_get_flow" }),
    );
    expect(mocks.summaryParams.mock.lastCall?.[0]).not.toHaveProperty("tool");
    expect(screen.getByRole("img", { name: /^Calls per UTC day, qdash_get_flow/ })).toBeDefined();
    const tool = screen.getByRole("button", { name: "qdash_get_flow" });
    expect(tool.getAttribute("aria-pressed")).toBe("true");

    await clickToolButton("Clear tool filter qdash_get_flow");

    expect(mocks.timeseriesParams.mock.lastCall?.[0]).not.toHaveProperty("tool");
    expect(screen.queryByText("Charts show only")).toBeNull();
  });

  it("applies the project to both requests", async () => {
    await renderPanel();
    openProjects();
    await pickOption("Second (bob)");

    const expected = expect.objectContaining({ project_id: "p2" });
    expect(mocks.summaryParams).toHaveBeenLastCalledWith(expected);
    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith(expected);

    openProjects();
    await pickOption("All projects");

    expect(mocks.summaryParams.mock.lastCall?.[0]).not.toHaveProperty("project_id");
    expect(mocks.timeseriesParams.mock.lastCall?.[0]).not.toHaveProperty("project_id");
  });

  it("keeps the selected tool when the project, time range, or source changes", async () => {
    await renderPanel();
    await clickToolButton("qdash_get_flow");

    openProjects();
    await pickOption("Second (bob)");
    await pickRange("Last 24 hours");
    await pickSource("code_mode");

    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith({
      since: "2026-12-28T12:00:00.000Z",
      project_id: "p2",
      source: "code_mode",
      tool: "qdash_get_flow",
    });
    expect(screen.getByRole("button", { name: "Clear tool filter qdash_get_flow" })).toBeDefined();
  });

  it("requests no more projects when the first page has them all", async () => {
    await renderPanel();
    openProjects();

    expect(screen.getAllByRole("option")).toHaveLength(3);
    expect(mocks.listAllProjects).not.toHaveBeenCalled();
  });

  it("loads the projects beyond the first page so each one can be selected", async () => {
    const all = Array.from({ length: 105 }, (_, index) => ({
      ...PROJECTS[0],
      project_id: `p${index + 1}`,
      name: `Project ${index + 1}`,
    }));
    mocks.listAllProjects.mockImplementation(({ skip, limit }: { skip: number; limit: number }) =>
      Promise.resolve({ data: { projects: all.slice(skip, skip + limit), total: all.length } }),
    );
    await renderPanel(all.length);
    await waitFor(() => expect(mocks.listAllProjects).toHaveBeenCalledTimes(2));
    expect(mocks.listAllProjects.mock.calls.map(([params]) => params)).toEqual([
      { skip: 2, limit: 100 },
      { skip: 102, limit: 100 },
    ]);

    openProjects();
    expect(await screen.findByRole("option", { name: "Project 3 (alice)" })).toBeDefined();
    await pickOption("Project 105 (alice)");

    expect(mocks.summaryParams).toHaveBeenLastCalledWith(
      expect.objectContaining({ project_id: "p105" }),
    );
  });

  it("says that the project list is incomplete when the other pages fail", async () => {
    mocks.listAllProjects.mockRejectedValueOnce(new Error("offline"));
    await renderPanel(3);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The project list is incomplete");

    mocks.listAllProjects.mockResolvedValueOnce({
      data: { projects: [{ ...PROJECTS[0], project_id: "p3", name: "Third" }], total: 3 },
    });
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    openProjects();
    expect(screen.getByRole("option", { name: "Third (alice)" })).toBeDefined();
  });

  it("drops a project from beyond the first page once the first page has them all", async () => {
    const third = { ...PROJECTS[0], project_id: "p3", name: "Third" };
    mocks.listAllProjects.mockResolvedValue({ data: { projects: [third], total: 3 } });
    const { rerender } = await renderPanel(3);
    openProjects();
    expect(await screen.findByRole("option", { name: "Third (alice)" })).toBeDefined();

    rerender(panelOf(2));

    expect(screen.queryByRole("option", { name: "Third (alice)" })).toBeNull();
    expect(screen.getAllByRole("option")).toHaveLength(3);
    expect(client.getQueryData(["/admin/projects", "remaining", 2])).toEqual([third]);
  });

  it("drops the warning about missing projects once the first page has them all", async () => {
    mocks.listAllProjects.mockRejectedValue(new Error("offline"));
    const { rerender } = await renderPanel(3);
    expect(await screen.findByRole("alert")).toBeDefined();

    rerender(panelOf(2));

    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("marks a pending sort without fading the numbers", async () => {
    const { rerender } = await renderPanel();
    expect(screen.queryByRole("status")).toBeNull();

    mocks.summary = { ...mocks.summary, isPlaceholderData: true };
    rerender(panelOf());

    expect(screen.getByRole("status").textContent).toBe("Sorting tools");
    const busy = screen.getByRole("table").closest("[aria-busy]");
    expect(busy?.getAttribute("aria-busy")).toBe("true");
    expect(document.querySelector("[class*='opacity-60']")).toBeNull();
    expect(kpi("Total calls")).toContain("1,200");
  });

  it("keeps the previous numbers on screen only while the order changes", async () => {
    await renderPanel();
    const params: GetAdminMcpUsageSummaryParams = mocks.summaryParams.mock.lastCall?.[0];
    const keptFrom = (previous: GetAdminMcpUsageSummaryParams) =>
      mocks.placeholderData?.("previous", {
        queryHash: hashKey(getGetAdminMcpUsageSummaryQueryKey(previous)),
      });

    expect(keptFrom({ ...params, sort_by: "calls" })).toBe("previous");
    expect(keptFrom({ ...params, project_id: "p2" })).toBeUndefined();
    expect(keptFrom({ ...params, source: "mcp" })).toBeUndefined();
    expect(keptFrom({ ...params, since: "2026-12-28T12:00:00.000Z" })).toBeUndefined();
    expect(mocks.placeholderData?.(undefined, undefined)).toBeUndefined();
  });

  it("applies the time range and the source to both requests", async () => {
    await renderPanel();
    await pickRange("Last 24 hours");
    await pickSource("code_mode");

    const expected = expect.objectContaining({
      since: "2026-12-28T12:00:00.000Z",
      source: "code_mode",
    });
    expect(mocks.summaryParams).toHaveBeenLastCalledWith(expected);
    expect(mocks.timeseriesParams).toHaveBeenLastCalledWith(expected);
  });

  it.each([
    ["Calls", "calls"],
    ["Truncated", "truncation"],
    ["Oversized", "oversized"],
    ["Max size", "max_response_bytes"],
  ])("ranks the table by %s", async (label, sortBy) => {
    await renderPanel();
    expect(screen.getByRole("columnheader", { name: "Errors" }).getAttribute("aria-sort")).toBe(
      "descending",
    );

    await act(async () => {
      sortTableBy(label);
    });

    expect(mocks.summaryParams).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort_by: sortBy }),
    );
    expect(screen.getByRole("columnheader", { name: label }).getAttribute("aria-sort")).toBe(
      "descending",
    );
    expect(
      screen.getByRole("columnheader", { name: "Errors" }).getAttribute("aria-sort"),
    ).toBeNull();
  });

  it("links to the Forum", async () => {
    await renderPanel();

    const link = screen.getByRole("link", { name: "Agent Feedback in Forum" });
    expect(link.getAttribute("href")).toBe("/forum");
  });

  it("shows an empty state instead of empty axes without calls", async () => {
    mocks.summary = loaded(summaryOf({ call_count: 0 }, []));
    mocks.timeseries = loaded(timeseriesOf([{ ...POINT, calls: 0 }]));
    await renderPanel();

    expect(screen.getByText("No MCP tool calls")).toBeDefined();
    expect(screen.queryByRole("img", { name: /per UTC day/ })).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("says so when the selected tool has no calls in the window", async () => {
    await renderPanel();
    mocks.timeseries = loaded(timeseriesOf([{ ...POINT, calls: 0 }]));
    await clickToolButton("qdash_get_flow");

    expect(screen.getAllByText("No calls of qdash_get_flow in this window")).toHaveLength(2);
  });

  it("shows that it is loading", async () => {
    mocks.summary = { isError: false, isFetching: true, isPlaceholderData: false };
    await renderPanel();

    expect(screen.getByRole("status").textContent).toBe("Loading MCP usage");
  });

  it("reports a failed summary and retries it", async () => {
    mocks.summary = failed();
    await renderPanel();

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("Failed to load MCP usage");
    expect(alert.textContent).toContain("since must be before until");
    fireEvent.click(within(alert).getByRole("button", { name: "Try Again" }));
    expect(mocks.refetchSummary).toHaveBeenCalledOnce();
  });

  it("keeps the totals and the table when only the time series fails", async () => {
    mocks.timeseries = failed();
    await renderPanel();

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("Failed to load usage over time");
    expect(screen.getByRole("table")).toBeDefined();
    fireEvent.click(within(alert).getByRole("button", { name: "Try Again" }));
    expect(mocks.refetchTimeseries).toHaveBeenCalledOnce();
  });

  it("warns above the charts when their refresh fails and they show older data", async () => {
    mocks.timeseries = { ...mocks.timeseries, isError: true };
    await renderPanel();

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("The charts may be out of date");
    expect(screen.getAllByRole("img", { name: /per UTC day/ })).toHaveLength(2);
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(mocks.refetchTimeseries).toHaveBeenCalledOnce();
    expect(mocks.refetchSummary).not.toHaveBeenCalled();
  });

  it("keeps the last numbers when a refresh fails", async () => {
    mocks.summary = { ...loaded(summaryOf()), isError: true };
    await renderPanel();

    expect(screen.getByRole("alert").textContent).toContain("may be out of date");
    expect(kpi("Total calls")).toContain("1,200");
  });

  it("is accessible with a tool selected", async () => {
    await renderPanel();
    await clickToolButton("qdash_get_flow");

    await expectNoA11yViolations();
  });
});
