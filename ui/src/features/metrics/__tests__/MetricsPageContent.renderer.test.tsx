import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { METRICS_SEARCH_DEFAULTS, metricsSearchSchema } from "@/hooks/url-state";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { renderAtRoute } from "@/test/router";

import { MetricsPageContent } from "../MetricsPageContent";
import {
  CHIP_GRID_RENDERER_STORAGE_KEY,
  LEGACY_QUBIT_RENDERER_STORAGE_KEY,
} from "@/hooks/useChipGridRenderer";

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({ data: { data: { chips: [{ chip_id: "64Qv1" }] } }, isLoading: false }),
  useGetChip: () => ({ data: { data: { chip_id: "64Qv1", size: 4 } } }),
}));
vi.mock("@/components/selectors/ChipSelector", () => ({ ChipSelector: () => null }));
vi.mock("@/components/selectors/CooldownSelector", () => ({ CooldownSelector: () => null }));
vi.mock("../MetricsCdfChart", () => ({ MetricsCdfChart: () => null }));
vi.mock("../MetricsPdfDownloadButton", () => ({ MetricsPdfDownloadButton: () => null }));
vi.mock("../MetricsYamlDownloadButton", () => ({ MetricsYamlDownloadButton: () => null }));
vi.mock("../CouplingMetricsGrid", () => ({
  CouplingMetricsGrid: ({ title }: { title: string }) => (
    <div data-testid="coupling-grid">{title}</div>
  ),
}));
vi.mock("../CouplingMetricsCanvas", () => ({
  CouplingMetricsCanvas: ({ title }: { title: string }) => (
    <div data-testid="coupling-canvas">{title}</div>
  ),
}));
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
  coupling_metrics: {
    zx90_gate_fidelity: { title: "ZX90", unit: "%", scale: 1, evaluation: { mode: "maximize" } },
  },
  color_scale: { colors: [] },
};

const METRICS = {
  chip_id: "64Qv1",
  qubit_metrics: { t1: { Q00: { value: 10 } } },
  coupling_metrics: { zx90_gate_fidelity: { "0-1": { value: 99 } } },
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
    await expectNoA11yViolations();

    fireEvent.click(rendererTab("Canvas (Beta)"));
    expect(screen.getByTestId("qubit-canvas")).toHaveTextContent("T1");
    expect(screen.queryByTestId("qubit-grid")).toBeNull();
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("canvas");
    await expectNoA11yViolations();

    fireEvent.click(rendererTab("Grid"));
    expect(screen.getByTestId("qubit-grid")).toBeInTheDocument();
    expect(screen.queryByTestId("qubit-canvas")).toBeNull();
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("grid");
  });

  it("restores the stored canvas choice", async () => {
    localStorage.setItem(CHIP_GRID_RENDERER_STORAGE_KEY, "canvas");
    await setup();
    expect(await screen.findByTestId("qubit-canvas")).toBeInTheDocument();
    expect(rendererTab("Canvas (Beta)")).toHaveAttribute("aria-selected", "true");
  });

  it("falls back to the legacy qubit renderer key", async () => {
    localStorage.setItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY, "canvas");
    await setup();
    expect(await screen.findByTestId("qubit-canvas")).toBeInTheDocument();

    fireEvent.click(rendererTab("Grid"));
    expect(screen.getByTestId("qubit-grid")).toBeInTheDocument();
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("grid");
    expect(localStorage.getItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY)).toBeNull();
  });

  it("switches the coupling view between grid and canvas with the same choice", async () => {
    await setup();
    await screen.findByTestId("qubit-grid");
    fireEvent.click(rendererTab("Canvas (Beta)"));
    expect(screen.getByTestId("qubit-canvas")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Coupling" }));
    expect(await screen.findByTestId("coupling-canvas")).toHaveTextContent("ZX90");
    expect(screen.getByRole("tablist", { name: "Coupling chip renderer" })).toBeInTheDocument();
    expect(screen.queryByTestId("coupling-grid")).toBeNull();

    fireEvent.click(rendererTab("Grid"));
    expect(screen.getByTestId("coupling-grid")).toHaveTextContent("ZX90");
    expect(screen.queryByTestId("coupling-canvas")).toBeNull();
    await waitFor(() =>
      expect(screen.queryByRole("tablist", { name: "Qubit chip renderer" })).toBeNull(),
    );
  });
});
