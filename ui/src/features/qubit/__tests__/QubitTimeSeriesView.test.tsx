import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { QubitTimeSeriesView } from "@/features/qubit/QubitTimeSeriesView";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  query: { data: undefined as unknown, isLoading: false, error: null as Error | null },
  refetch: vi.fn(),
  exportCsv: vi.fn(),
}));

vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => false }));
vi.mock("@/client/task-result/task-result", () => ({
  useGetTimeseriesTaskResults: () => ({ ...mocks.query, refetch: mocks.refetch }),
}));
vi.mock("@/client/tag/tag", () => ({
  useListTags: () => ({ data: { data: { tags: ["daily"] } }, isLoading: false, error: null }),
}));
vi.mock("@/hooks/useMetricsConfig", () => {
  const config = {
    qubitMetrics: [{ key: "t1", title: "T1", unit: "μs", scale: 1 }],
    isLoading: false,
    isError: false,
  };
  return { useMetricsConfig: () => config };
});
vi.mock("@/hooks/useCSVExport", () => ({
  useCSVExport: () => ({ exportTimeSeriesCSV: mocks.exportCsv }),
}));
vi.mock("@/hooks/url-state", () => ({
  useQubitTimeSeriesUrlState: () => ({
    selectedParameter: "t1",
    selectedTag: "daily",
    setSelectedParameter: vi.fn(),
    setSelectedTag: vi.fn(),
  }),
}));

const response = {
  data: {
    data: {
      "3": [
        { value: 45.5, error: 0.5, unit: "μs", calibrated_at: "2026-01-01T00:00:00Z" },
        { value: 0, unit: "μs", calibrated_at: "2026-01-02T00:00:00Z" },
      ],
    },
  },
};

function renderView(query: Partial<typeof mocks.query> = {}) {
  mocks.query = { data: undefined, isLoading: false, error: null, ...query };
  return render(<QubitTimeSeriesView chipId="chip" qubitId="3" />);
}

describe("QubitTimeSeriesView", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("charts the qubit's measurements above their table", async () => {
    renderView({ data: response });

    expect(screen.getByRole("heading", { name: "Time Series Plot" })).toBeInTheDocument();
    expect(
      screen.getByRole("img", {
        name: "t1 Time Series - Qubit 3. 1 of 1 series shown, 2 points from 2026-01-01 09:00:00 to 2026-01-02 09:00:00",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("45.5000")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("reports points left out of the chart for their unit", () => {
    const at = "2026-01-01T00:00:00Z";
    renderView({
      data: {
        data: {
          data: {
            "3": [
              { value: null, unit: "ns", calibrated_at: at },
              { value: 45, error: 1, unit: "μs", calibrated_at: at },
              { value: 2, unit: "V", calibrated_at: at },
            ],
          },
        },
      },
    });

    expect(
      screen.getByRole("img", { name: /1 of 1 series shown, 1 point from/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/^1 of 2 points hidden from the chart/)).toBeInTheDocument();
    expect(screen.getByText("2.0000")).toBeInTheDocument();
  });

  it("downloads the table and refreshes the data", () => {
    renderView({ data: response });

    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    expect(mocks.exportCsv).toHaveBeenCalledWith(
      [expect.objectContaining({ value: 45.5 }), expect.objectContaining({ value: 0 })],
      "t1",
      "chip",
      "daily",
    );

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(mocks.refetch).toHaveBeenCalledOnce();
  });

  it("shows a spinner while loading and a hint without data", () => {
    const { container } = renderView({ isLoading: true });
    expect(container.querySelector(".loading-spinner")).not.toBeNull();
    cleanup();

    renderView();
    expect(screen.getByText("Select parameters to visualize data for Qubit 3")).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("shows a load error", () => {
    renderView({ error: new Error("Request failed") });
    expect(screen.getByText("Request failed")).toBeInTheDocument();
  });
});
