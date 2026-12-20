import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { METRICS_SEARCH_DEFAULTS, metricsSearchSchema } from "@/hooks/url-state";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { renderAtRoute } from "@/test/router";

import { MetricsPageContent } from "../MetricsPageContent";
import { QUBIT_RENDERER_STORAGE_KEY } from "../useQubitMetricsRenderer";

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({ data: { data: { chips: [{ chip_id: "64Qv1" }] } }, isLoading: false }),
  useGetChip: () => ({ data: { data: { chip_id: "64Qv1", size: 4 } } }),
}));
vi.mock("@/components/selectors/ChipSelector", () => ({ ChipSelector: () => null }));
vi.mock("@/components/selectors/CooldownSelector", () => ({ CooldownSelector: () => null }));
vi.mock("../MetricsCdfChart", () => ({ MetricsCdfChart: () => null }));
vi.mock("../MetricsPdfDownloadButton", () => ({ MetricsPdfDownloadButton: () => null }));
vi.mock("../MetricsYamlDownloadButton", () => ({ MetricsYamlDownloadButton: () => null }));
vi.mock("../CouplingMetricsGrid", () => ({ CouplingMetricsGrid: () => null }));
vi.mock("../QubitMetricsGrid", () => ({
  QubitMetricsGrid: ({ title }: { title: string }) => <div data-testid="qubit-grid">{title}</div>,
}));
vi.mock("../QubitMetricsCanvas", () => ({
  QubitMetricsCanvas: ({ title }: { title: string }) => (
    <div data-testid="qubit-canvas">{title}</div>
  ),
}));

const CONFIG = {
  qubit_metrics: {
    t1: { title: "T1", unit: "us", scale: 1, evaluation: { mode: "maximize" } },
  },
  coupling_metrics: {},
  color_scale: { colors: [] },
};

const METRICS = {
  chip_id: "64Qv1",
  qubit_metrics: { t1: { Q00: { value: 10 } } },
  coupling_metrics: {},
};

const fakeAdapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => ({
  data: config.url === "/metrics/config" ? CONFIG : METRICS,
  status: 200,
  statusText: "OK",
  headers: {},
  config,
});
const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

async function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await renderAtRoute(
    <QueryClientProvider client={client}>
      <MetricsPageContent />
    </QueryClientProvider>,
    {
      url: "/metrics?chip=64Qv1",
      path: "/metrics",
      validateSearch: metricsSearchSchema,
      searchDefaults: METRICS_SEARCH_DEFAULTS,
    },
  );
}

const rendererTab = (name: string) => screen.getByRole("tab", { name });

beforeEach(() => {
  AXIOS_INSTANCE.defaults.adapter = fakeAdapter;
});

afterEach(() => {
  cleanup();
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  localStorage.clear();
});

describe("MetricsPageContent qubit renderer", () => {
  it("defaults to the grid and switches to the canvas and back", async () => {
    await setup();
    expect(await screen.findByTestId("qubit-grid")).toHaveTextContent("T1");
    expect(screen.queryByTestId("qubit-canvas")).toBeNull();
    expect(rendererTab("Grid")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tablist", { name: "Qubit chip renderer" })).toBeInTheDocument();

    fireEvent.click(rendererTab("Canvas (Beta)"));
    expect(screen.getByTestId("qubit-canvas")).toHaveTextContent("T1");
    expect(screen.queryByTestId("qubit-grid")).toBeNull();
    expect(localStorage.getItem(QUBIT_RENDERER_STORAGE_KEY)).toBe("canvas");

    fireEvent.click(rendererTab("Grid"));
    expect(screen.getByTestId("qubit-grid")).toBeInTheDocument();
    expect(screen.queryByTestId("qubit-canvas")).toBeNull();
    expect(localStorage.getItem(QUBIT_RENDERER_STORAGE_KEY)).toBe("grid");
  });

  it("restores the stored canvas choice", async () => {
    localStorage.setItem(QUBIT_RENDERER_STORAGE_KEY, "canvas");
    await setup();
    expect(await screen.findByTestId("qubit-canvas")).toBeInTheDocument();
    expect(rendererTab("Canvas (Beta)")).toHaveAttribute("aria-selected", "true");
  });

  it("hides the renderer switch for coupling metrics", async () => {
    await setup();
    await screen.findByTestId("qubit-grid");

    fireEvent.click(screen.getByRole("tab", { name: "Coupling" }));
    await waitFor(() =>
      expect(screen.queryByRole("tablist", { name: "Qubit chip renderer" })).toBeNull(),
    );
  });
});
