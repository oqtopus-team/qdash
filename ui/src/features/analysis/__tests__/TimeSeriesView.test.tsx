import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { TimeSeriesView } from "@/features/analysis/TimeSeriesView";
import { expectNoA11yViolations } from "@/test/a11y";

type Data = Record<
  string,
  { value: number; error?: number; unit: string; calibrated_at: string }[]
>;

const mocks = vi.hoisted(() => ({
  data: {} as Record<string, unknown>,
  url: { selectedChip: "chip", selectedParameters: [] as string[] },
  exportCsv: vi.fn(),
}));

vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => false }));
vi.mock("@/client/chip/chip", () => ({ useListChips: () => ({ data: undefined }) }));
vi.mock("@/client/tag/tag", () => ({
  useListTags: () => ({ data: { data: { tags: [] } }, isLoading: false }),
}));
vi.mock("@/client/task-result/task-result", () => ({
  useGetTimeseriesTaskResults: ({ parameter }: { parameter: string }) => ({
    data: mocks.data[parameter],
    isLoading: false,
    error: null,
    refetch: vi.fn(),
  }),
}));
vi.mock("@/hooks/useMetricsConfig", () => {
  const config = {
    qubitMetrics: [
      { key: "t1", title: "T1", unit: "μs", scale: 1 },
      { key: "frequency", title: "Frequency", unit: "MHz", scale: 1000 },
    ],
    couplingMetrics: [],
    isLoading: false,
    isError: false,
  };
  return { useMetricsConfig: () => config };
});
vi.mock("@/hooks/useCSVExport", () => ({
  useCSVExport: () => ({ exportTimeSeriesCSV: mocks.exportCsv }),
}));
vi.mock("@/hooks/url-state", () => ({
  useAnalysisUrlState: () => ({
    ...mocks.url,
    selectedParameter: "t1",
    selectedTag: "",
    setSelectedChip: vi.fn(),
    setSelectedParameter: vi.fn(),
    setSelectedParameters: vi.fn(),
    setSelectedTag: vi.fn(),
  }),
}));
// The parameter panel has its own queries and does not affect the chart.
vi.mock("@/features/analysis/TimeSeriesView/TimeSeriesParameterPanel", () => ({
  TimeSeriesParameterPanel: () => null,
}));

const at = "2026-01-01T00:00:00Z";
const respond = (data: Data) => ({ data: { data } });
const legend = () => screen.getAllByRole("listitem").map((item) => item.textContent);

describe("TimeSeriesView", () => {
  beforeEach(() => {
    mocks.url = { selectedChip: "chip", selectedParameters: [] };
    mocks.data = {
      t1: respond({
        "10": [{ value: 30, unit: "us", calibrated_at: at }],
        "2": [{ value: 0, error: 1, unit: "us", calibrated_at: at }],
      }),
      frequency: respond({
        "2": [
          { value: 5.1, unit: "GHz", calibrated_at: at },
          { value: 3, unit: "V", calibrated_at: at },
        ],
      }),
    };
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("charts one series per QID in numeric order", async () => {
    render(<TimeSeriesView />);

    expect(legend()).toEqual(["T1 Q2", "T1 Q10"]);
    expect(
      screen.getByRole("img", { name: /^T1 Time Series by QID\. 2 of 2 series shown, 2 points/ }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/hidden from the chart/)).not.toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("adds the secondary metric with diamonds and reports its incompatible point", () => {
    mocks.url.selectedParameters = ["frequency"];
    const { container } = render(<TimeSeriesView />);

    expect(legend()).toEqual(["T1 Q2", "T1 Q10", "Frequency Q2"]);
    expect(container.querySelectorAll("li [data-marker='diamond']")).toHaveLength(1);
    expect(screen.getByRole("img", { name: /^T1 & Frequency\. .* 3 points/ })).toBeInTheDocument();
    expect(screen.getByText(/^1 of 4 points hidden from the chart/)).toBeInTheDocument();
  });

  it("keeps the color of a QID on both axes", () => {
    mocks.url.selectedParameters = ["frequency"];
    render(<TimeSeriesView />);

    const color = (name: string) =>
      screen.getByRole("button", { name }).querySelector("svg")?.style.color;
    expect(color("Frequency Q2")).toBe(color("T1 Q2"));
    expect(color("T1 Q10")).not.toBe(color("T1 Q2"));
  });

  it("explains an empty chart and still exports the table", () => {
    mocks.data = { t1: respond({ "2": [{ value: 1, unit: "V", calibrated_at: at }] }) };
    render(<TimeSeriesView />);

    expect(screen.getByText(/uses a unit incompatible/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    expect(mocks.exportCsv).toHaveBeenCalledWith(
      [expect.objectContaining({ qid: "2", value: 1, unit: "V" })],
      "t1",
      "chip",
      "",
    );
  });

  it("asks for a chip before showing data", () => {
    mocks.url.selectedChip = "";
    render(<TimeSeriesView />);

    expect(screen.getByText("Select chip and parameters to visualize data")).toBeInTheDocument();
  });
});
