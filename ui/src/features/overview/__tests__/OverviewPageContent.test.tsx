import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { OverviewPageContent } from "@/features/overview/OverviewPageContent";
import { toIsoSeconds } from "@/lib/utils/datetime";

const mockSetSelectedChip = vi.fn();
const mockSetSelectionMode = vi.fn();
const mockSetStartDate = vi.fn();
const mockSetEndDate = vi.fn();
const mockSetQuickRange = vi.fn();
const mockHasUrlRange = vi.hoisted(() => vi.fn<() => boolean>(() => false));
const mockForumPosts = vi.hoisted(() => vi.fn<() => unknown[]>(() => []));
const mockCurrentCooldownId = vi.hoisted(() => vi.fn<() => string | null>(() => null));
const mockCooldowns = vi.hoisted(() => vi.fn<() => unknown[]>(() => []));
const mockListForumPosts = vi.hoisted(() => vi.fn());
type MockMetricValue = { value: number | null; stddev: number | null };
const mockQubitMetricValues = vi.hoisted(() =>
  vi.fn<() => Record<string, Record<string, MockMetricValue>>>(() => ({
    t1: { Q0: { value: null, stddev: null } },
  })),
);
const mockQubitMetricsConfig = vi.hoisted(() =>
  vi.fn<() => { key: string; title: string; unit: string; scale: number }[]>(() => [
    { key: "t1", title: "T1", unit: "us", scale: 1 },
  ]),
);

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: {
      data: {
        chips: [{ chip_id: "chip-1", installed_at: "2026-06-01T00:00:00Z" }],
      },
    },
    isLoading: false,
  }),
  useGetChip: () => ({
    data: {
      data: {
        chip_id: "chip-1",
        size: 1,
        topology_id: "test-topology",
        current_cooldown_id: mockCurrentCooldownId(),
      },
    },
  }),
}));

vi.mock("@/client/cooldown/cooldown", () => ({
  useListCooldowns: () => ({
    data: { data: { cooldowns: mockCooldowns() } },
  }),
}));

vi.mock("@/client/forum/forum", () => ({
  getListForumLabelsQueryKey: () => ["/forum/labels"],
  useListForumPosts: (params: unknown, options: unknown) => {
    mockListForumPosts(params, options);
    return {
      data: { data: { posts: mockForumPosts(), total: 0, skip: 0, limit: 200 } },
    };
  },
  useListForumLabels: () => ({
    data: { data: { labels: [] } },
    isLoading: false,
    isError: false,
  }),
}));

vi.mock("@/client/metrics/metrics", () => ({
  useGetChipMetrics: () => ({
    data: {
      data: {
        qubit_metrics: mockQubitMetricValues(),
        coupling_metrics: {
          zx90_gate_fidelity: {
            "0-1": { value: null, stddev: null },
          },
        },
      },
    },
    isLoading: false,
    isError: false,
  }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    projectId: "project-1",
  }),
}));

vi.mock("@/hooks/useMetricsConfig", () => ({
  useMetricsConfig: () => ({
    qubitMetrics: mockQubitMetricsConfig(),
    couplingMetrics: [
      { key: "zx90_gate_fidelity", title: "ZX90 Gate Fidelity", unit: "", scale: 1 },
    ],
    colorScale: { colors: ["#111111", "#222222"] },
    isLoading: false,
    isError: false,
  }),
}));

vi.mock("@/hooks/useMetricsQueryParams", () => ({
  useMetricsQueryParams: () => ({
    queryParams: {
      selection_mode: "latest",
      start_at: "2026-06-01T00:00:00Z",
      end_at: "2026-06-08T00:00:00Z",
    },
    canFetch: true,
  }),
}));

vi.mock("@/hooks/url-state", () => ({
  useOverviewUrlState: () => ({
    selectedChip: "chip-1",
    selectionMode: "latest",
    setSelectedChip: mockSetSelectedChip,
    setSelectionMode: mockSetSelectionMode,
    startDate: "2026-06-01T00:00",
    endDate: "2026-06-08T00:00",
    setStartDate: mockSetStartDate,
    setEndDate: mockSetEndDate,
    setQuickRange: mockSetQuickRange,
    hasUrlRange: mockHasUrlRange(),
  }),
}));

vi.mock("@/components/selectors/ChipSelector", () => ({
  ChipSelector: () => <div>ChipSelector</div>,
}));

vi.mock("@/components/selectors/CooldownSelector", () => ({
  CooldownSelector: ({
    autoPickActive,
    selectedCooldownId,
  }: {
    autoPickActive?: boolean;
    selectedCooldownId?: string | null;
  }) => (
    <div
      data-auto-pick-active={String(autoPickActive)}
      data-selected-cooldown-id={String(selectedCooldownId)}
    >
      CooldownSelector
    </div>
  ),
}));

vi.mock("@/components/ui/Card", () => ({
  Card: ({ children, title }: { children: React.ReactNode; title?: string }) => (
    <section>
      {title && <h2>{title}</h2>}
      {children}
    </section>
  ),
}));

vi.mock("@/components/ui/EmptyState", () => ({
  EmptyState: ({ title }: { title: string }) => <div>{title}</div>,
}));

vi.mock("@/components/ui/LinearGauge", () => ({
  LinearGauge: () => <div>LinearGauge</div>,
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

vi.mock("@/components/ui/QuantumLoader", () => ({
  QuantumLoader: () => <div>Loading...</div>,
}));

vi.mock("@/components/ui/TimeRangeSelector", () => ({
  TimeRangeSelector: () => <div>TimeRangeSelector</div>,
}));

vi.mock("@/components/ui/Skeleton/PageSkeletons", () => ({
  MetricsPageSkeleton: () => <div>Skeleton</div>,
}));

vi.mock("@/features/overview/OverviewCdfChart", () => ({
  OverviewCdfChart: () => <div>CdfChart</div>,
}));

vi.mock("@/features/overview/OverviewSummaryTable", () => ({
  OverviewSummaryTable: () => <div>SummaryTable</div>,
}));

vi.mock("@/features/overview/OverviewTargetForumDialog", () => ({
  OverviewTargetForumDialog: ({
    targetId,
    cooldownId,
  }: {
    targetId: string;
    cooldownId?: string | null;
  }) => (
    <div data-testid="target-forum-dialog" data-cooldown-id={String(cooldownId)}>
      {targetId}
    </div>
  ),
}));

vi.mock("@/features/overview/OverviewMetricModal", () => ({
  OverviewMetricModal: ({
    targetId,
    metricKey,
    cooldownId,
  }: {
    targetId: string;
    metricKey: string;
    cooldownId?: string | null;
  }) => (
    <div
      data-testid="metric-modal"
      data-cooldown-id={String(cooldownId)}
    >{`${targetId}:${metricKey}`}</div>
  ),
}));

vi.mock("@/features/overview/QubitMetricGrid", () => ({
  QubitMetricGrid: ({
    forumLinkedQids,
    metricData,
    unit,
    onQubitClick,
  }: {
    forumLinkedQids?: Record<string, string | null>;
    metricData?: Record<string, { value: number | null }> | null;
    unit?: string;
    onQubitClick?: (qid: string) => void;
  }) => (
    <div>
      <span data-testid="qubit-forum-label">{String(forumLinkedQids?.["0"])}</span>
      <span data-testid="qubit-grid-value">{`${String(metricData?.["0"]?.value)} ${unit}`}</span>
      <button type="button" onClick={() => onQubitClick?.("0")}>
        Open qubit
      </button>
    </div>
  ),
}));

vi.mock("@/features/overview/CouplingMetricGrid", () => ({
  CouplingMetricGrid: ({
    forumLinkedTargets,
    onCouplingClick,
  }: {
    forumLinkedTargets?: Record<string, string | null>;
    onCouplingClick?: (couplingId: string) => void;
  }) => (
    <div>
      <span data-testid="coupling-forum-label">{String(forumLinkedTargets?.["0-1"])}</span>
      <button type="button" onClick={() => onCouplingClick?.("0-1")}>
        Open coupling
      </button>
    </div>
  ),
}));

// Canvas stand-ins: they report which presentation the page chose and forward clicks.
vi.mock("@/features/overview/OverviewQubitCanvas", () => ({
  OverviewQubitCanvas: ({
    presentation,
    onQubitClick,
  }: {
    presentation?: string;
    onQubitClick?: (qid: string) => void;
  }) => (
    <button type="button" onClick={() => onQubitClick?.("0")}>
      {`Canvas qubit ${presentation ?? "metric"}`}
    </button>
  ),
}));

vi.mock("@/features/overview/OverviewCouplingCanvas", () => ({
  OverviewCouplingCanvas: ({
    presentation,
    onCouplingClick,
  }: {
    presentation?: string;
    onCouplingClick?: (couplingId: string) => void;
  }) => (
    <button type="button" onClick={() => onCouplingClick?.("0-1")}>
      {`Canvas coupling ${presentation ?? "metric"}`}
    </button>
  ),
}));

describe("OverviewPageContent", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Most tests read the DOM grids; "chip renderer" covers the default canvases.
    localStorage.setItem("qdash:chip-grid:renderer", "grid");
    mockForumPosts.mockReturnValue([]);
    mockCurrentCooldownId.mockReturnValue(null);
    mockCooldowns.mockReturnValue([]);
    mockHasUrlRange.mockReturnValue(false);
    mockQubitMetricValues.mockReturnValue({ t1: { Q0: { value: null, stddev: null } } });
    mockQubitMetricsConfig.mockReturnValue([{ key: "t1", title: "T1", unit: "us", scale: 1 }]);
  });

  afterEach(() => {
    cleanup();
    localStorage.clear();
  });

  it("filters overview forum markers by the active cool-down", async () => {
    mockCurrentCooldownId.mockReturnValue("cd-active");
    mockCooldowns.mockReturnValue([
      {
        cooldown_id: "cd-active",
        started_at: "2026-06-01T00:00:00Z",
        ended_at: null,
      },
    ]);

    render(<OverviewPageContent />);

    await waitFor(() => {
      expect(mockListForumPosts).toHaveBeenLastCalledWith(
        expect.objectContaining({
          chip_id: "chip-1",
          cooldown_id: "cd-active",
          status: "all",
          limit: 200,
        }),
        expect.anything(),
      );
    });
  });

  it("keeps a URL-provided time range instead of the active cooldown's range", async () => {
    mockHasUrlRange.mockReturnValue(true);
    mockCurrentCooldownId.mockReturnValue("cd-active");
    mockCooldowns.mockReturnValue([
      {
        cooldown_id: "cd-active",
        started_at: "2026-06-01T00:00:00Z",
        ended_at: null,
      },
    ]);

    render(<OverviewPageContent />);

    await waitFor(() => {
      expect(mockListForumPosts).toHaveBeenCalled();
    });

    expect(mockSetStartDate).not.toHaveBeenCalled();
    expect(mockSetEndDate).not.toHaveBeenCalled();
    expect(screen.getByText("CooldownSelector").getAttribute("data-auto-pick-active")).toBe(
      "false",
    );
    expect(screen.getByText("CooldownSelector").getAttribute("data-selected-cooldown-id")).toBe(
      "null",
    );
  });

  it("selects the active cooldown when the URL range starts at its start", async () => {
    mockHasUrlRange.mockReturnValue(true);
    mockCurrentCooldownId.mockReturnValue("cd-active");
    mockCooldowns.mockReturnValue([
      {
        cooldown_id: "cd-active",
        started_at: toIsoSeconds("2026-06-01T00:00"),
        ended_at: null,
      },
    ]);

    render(<OverviewPageContent />);

    await waitFor(() => {
      expect(screen.getByText("CooldownSelector").getAttribute("data-selected-cooldown-id")).toBe(
        "cd-active",
      );
    });
    expect(mockSetStartDate).not.toHaveBeenCalled();
    expect(mockSetEndDate).not.toHaveBeenCalled();
  });

  it("does not select an ended cooldown when the URL start matches but the end does not", async () => {
    mockHasUrlRange.mockReturnValue(true);
    mockCurrentCooldownId.mockReturnValue("cd-ended");
    mockCooldowns.mockReturnValue([
      {
        cooldown_id: "cd-ended",
        started_at: toIsoSeconds("2026-06-01T00:00"),
        ended_at: toIsoSeconds("2026-06-05T00:00"),
      },
    ]);

    render(<OverviewPageContent />);

    await waitFor(() => {
      expect(mockListForumPosts).toHaveBeenCalled();
    });

    expect(screen.getByText("CooldownSelector").getAttribute("data-selected-cooldown-id")).toBe(
      "null",
    );
    expect(mockSetStartDate).not.toHaveBeenCalled();
    expect(mockSetEndDate).not.toHaveBeenCalled();
  });

  it("gives the dialogs the active cool-down of the markers when the URL sets another range", () => {
    mockHasUrlRange.mockReturnValue(true);
    mockCurrentCooldownId.mockReturnValue("cd-active");
    mockCooldowns.mockReturnValue([
      { cooldown_id: "cd-active", started_at: "2026-05-01T00:00:00Z", ended_at: null },
    ]);

    render(<OverviewPageContent />);
    expect(screen.getByText("CooldownSelector").getAttribute("data-selected-cooldown-id")).toBe(
      "null",
    );
    expect(mockListForumPosts).toHaveBeenLastCalledWith(
      expect.objectContaining({ cooldown_id: "cd-active" }),
      expect.anything(),
    );

    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Open qubit" })[0]);
    expect(screen.getByTestId("target-forum-dialog").dataset.cooldownId).toBe("cd-active");

    fireEvent.click(screen.getByRole("button", { name: /1 qubit metric without data/ }));
    const qubitButtons = screen.getAllByRole("button", { name: "Open qubit" });
    fireEvent.click(qubitButtons[qubitButtons.length - 1]);
    expect(screen.getByTestId("metric-modal").dataset.cooldownId).toBe("cd-active");
  });

  it("marks targets whose topics are no longer open", () => {
    mockForumPosts.mockReturnValue([
      { id: "f-0", target_type: "qubit", target_id: "0", labels: ["review"], status: "resolved" },
    ]);

    render(<OverviewPageContent />);
    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));

    expect(mockListForumPosts).toHaveBeenLastCalledWith(
      expect.objectContaining({ status: "all" }),
      expect.anything(),
    );
    expect(screen.getAllByTestId("qubit-forum-label")[0].textContent).toBe("review");
  });

  it("maps forum labels to overview marker labels", () => {
    mockForumPosts.mockReturnValue([
      {
        id: "forum-0",
        target_type: "qubit",
        target_id: "0",
        labels: ["anomaly"],
      },
      {
        id: "forum-1",
        target_type: "qubit",
        target_id: "0",
        labels: ["review"],
      },
      {
        id: "forum-2",
        target_type: "coupling",
        target_id: "0-1",
        labels: ["anomaly"],
      },
    ]);

    render(<OverviewPageContent />);
    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));

    expect(screen.getAllByTestId("qubit-forum-label").map((item) => item.textContent)).toContain(
      "anomaly",
    );
    expect(screen.getAllByTestId("coupling-forum-label").map((item) => item.textContent)).toContain(
      "anomaly",
    );
  });

  it("uses a later post's label when earlier posts for the target have none", () => {
    mockForumPosts.mockReturnValue([
      { id: "forum-0", target_type: "qubit", target_id: "0", labels: [] },
      { id: "forum-1", target_type: "qubit", target_id: "0", labels: ["review"] },
    ]);

    render(<OverviewPageContent />);
    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));

    expect(screen.getAllByTestId("qubit-forum-label").map((item) => item.textContent)).toContain(
      "review",
    );
  });

  it("keeps a label-less marker for targets whose posts have no labels", () => {
    mockForumPosts.mockReturnValue([
      { id: "forum-0", target_type: "qubit", target_id: "0", labels: [] },
      { id: "forum-1", target_type: "coupling", target_id: "0-1" },
    ]);

    render(<OverviewPageContent />);
    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));

    expect(screen.getAllByTestId("qubit-forum-label").map((item) => item.textContent)).toContain(
      "null",
    );
    expect(screen.getAllByTestId("coupling-forum-label").map((item) => item.textContent)).toContain(
      "null",
    );
  });

  it("opens the forum topics dialog from the empty qubit topology", () => {
    render(<OverviewPageContent />);

    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Open qubit" })[0]);

    expect(screen.getByTestId("target-forum-dialog").textContent).toContain("0");
    expect(screen.queryByTestId("metric-modal")).toBeNull();
  });

  it("opens the forum topics dialog from the empty coupling topology", () => {
    render(<OverviewPageContent />);

    fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Open coupling" })[0]);

    expect(screen.getByTestId("target-forum-dialog").textContent).toContain("0-1");
    expect(screen.queryByTestId("metric-modal")).toBeNull();
  });

  it("opens the metric history modal for a qubit metric even when the metric value is missing", () => {
    render(<OverviewPageContent />);

    fireEvent.click(screen.getByRole("button", { name: /1 qubit metric without data/ }));
    fireEvent.click(screen.getAllByText("Show topology")[0]);
    fireEvent.click(screen.getByRole("button", { name: "Open qubit" }));

    expect(screen.getByTestId("metric-modal").textContent).toContain("0:t1");
    expect(screen.queryByTestId("target-forum-dialog")).toBeNull();
  });

  it("opens the metric history modal for a coupling metric even when the metric value is missing", () => {
    render(<OverviewPageContent />);

    fireEvent.click(screen.getByRole("button", { name: /1 coupling metric without data/ }));
    fireEvent.click(screen.getByText("Show topology"));
    const couplingButtons = screen.getAllByRole("button", { name: "Open coupling" });
    fireEvent.click(couplingButtons[couplingButtons.length - 1]);

    expect(screen.getByTestId("metric-modal").textContent).toContain("0-1:zx90_gate_fidelity");
    expect(screen.queryByTestId("target-forum-dialog")).toBeNull();
  });

  it("summarizes metric availability before expanding the full table", () => {
    render(<OverviewPageContent />);

    expect(screen.getByText("0 with data")).toBeTruthy();
    expect(screen.getByText("2 empty")).toBeTruthy();

    const summary = screen.getByText("All Metrics Summary").closest("summary");
    expect(summary).not.toBeNull();
    fireEvent.click(summary!);
    expect(summary?.parentElement?.hasAttribute("open")).toBe(true);
  });

  it("keeps empty metrics grouped until requested", () => {
    render(<OverviewPageContent />);

    expect(screen.queryByText("No values in the selected range")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /1 qubit metric without data/ }));

    expect(screen.getByText("No values in the selected range")).toBeTruthy();
  });

  it("shows a stored zero readout amplitude as data and opens its history from the grid", () => {
    mockQubitMetricsConfig.mockReturnValue([
      { key: "t1", title: "T1", unit: "us", scale: 1 },
      { key: "readout_amplitude", title: "Readout Amplitude", unit: "a.u.", scale: 1 },
    ]);
    mockQubitMetricValues.mockReturnValue({
      t1: { Q0: { value: null, stddev: null } },
      readout_amplitude: { Q0: { value: 0, stddev: null } },
    });

    const { container } = render(<OverviewPageContent />);

    // Zero is a stored value, so only T1 and the coupling metric count as empty.
    expect(screen.getByText("1 with data")).toBeTruthy();
    expect(screen.getByText("2 empty")).toBeTruthy();
    expect(screen.getByRole("button", { name: /1 qubit metric without data/ })).toBeTruthy();

    const section = container.querySelector<HTMLElement>(
      "#overview-qubit-metric-readout_amplitude",
    );
    expect(section).not.toBeNull();
    const metric = within(section!);
    expect(metric.getByText("Readout Amplitude")).toBeTruthy();
    expect(metric.getByTestId("qubit-grid-value").textContent).toBe("0 a.u.");
    expect(container.querySelector("#overview-qubit-metric-t1")).toBeNull();

    fireEvent.click(metric.getByRole("button", { name: "Open qubit" }));
    expect(screen.getByTestId("metric-modal").textContent).toBe("0:readout_amplitude");
  });

  describe("chip renderer", () => {
    const rendererTab = (name: string) =>
      within(screen.getByRole("tablist", { name: "Overview chip renderer" })).getByRole("tab", {
        name,
      });

    it("switches the summary and metric topologies to Canvas and keeps their clicks", async () => {
      render(<OverviewPageContent />);
      fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));
      expect(rendererTab("Grid").getAttribute("aria-selected")).toBe("true");
      await expectNoA11yViolations();
      expect(screen.getAllByRole("button", { name: "Open qubit" }).length).toBeGreaterThan(0);

      fireEvent.click(rendererTab("Canvas"));

      expect(localStorage.getItem("qdash:chip-grid:renderer")).toBe("canvas");
      expect(screen.queryByRole("button", { name: "Open qubit" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Open coupling" })).toBeNull();
      expect(screen.getByRole("button", { name: "Canvas coupling summary" })).toBeTruthy();
      await expectNoA11yViolations();

      fireEvent.click(screen.getByRole("button", { name: "Canvas qubit summary" }));
      expect(screen.getByTestId("target-forum-dialog").textContent).toContain("0");

      fireEvent.click(screen.getByRole("button", { name: /1 qubit metric without data/ }));
      fireEvent.click(screen.getAllByText("Show topology")[0]);
      fireEvent.click(screen.getByRole("button", { name: "Canvas qubit metric" }));
      expect(screen.getByTestId("metric-modal").textContent).toContain("0:t1");
    });

    it("starts with Canvas when nothing is stored and switches to the grids", () => {
      localStorage.clear();
      render(<OverviewPageContent />);
      fireEvent.click(screen.getByRole("button", { name: /Forum Topics by Target/ }));
      expect(rendererTab("Canvas").getAttribute("aria-selected")).toBe("true");
      expect(screen.getByRole("button", { name: "Canvas qubit summary" })).toBeTruthy();

      fireEvent.click(rendererTab("Grid"));

      expect(localStorage.getItem("qdash:chip-grid:renderer")).toBe("grid");
      expect(screen.queryByRole("button", { name: "Canvas qubit summary" })).toBeNull();
      expect(screen.getAllByRole("button", { name: "Open qubit" }).length).toBeGreaterThan(0);
    });
  });
});
