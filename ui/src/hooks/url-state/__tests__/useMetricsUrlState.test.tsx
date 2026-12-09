import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import {
  METRICS_SEARCH_DEFAULTS,
  metricsSearchSchema,
  useMetricsUrlState,
} from "../useMetricsUrlState";

const DATETIME_LOCAL = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

describe("metricsSearchSchema", () => {
  it("reads every param from the URL", () => {
    expect(
      metricsSearchSchema.parse(
        parseSearch(
          "?chip=CHIP01&mode=best&type=coupling&metric=t2_echo&start=2026-01-01T00:00&end=2026-01-15T23:59",
        ),
      ),
    ).toEqual({
      chip: "CHIP01",
      mode: "best",
      type: "coupling",
      metric: "t2_echo",
      start: "2026-01-01T00:00",
      end: "2026-01-15T23:59",
    });
  });

  it.each(["", "?mode=bogus&type=bogus", "?mode=best&mode=average&metric=a&metric=b"])(
    "reads %j as the defaults instead of failing",
    (search) => {
      expect(metricsSearchSchema.parse(parseSearch(search))).toEqual(METRICS_SEARCH_DEFAULTS);
    },
  );

  it.each([
    { chip: "CHIP01", mode: "average", type: "coupling", metric: "zx90", start: "a", end: "b" },
    METRICS_SEARCH_DEFAULTS,
  ])("reads its own output %j unchanged, as a navigation hands it back", (search) => {
    expect(metricsSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts the defaults as valid values, not as caught failures", () => {
    const { mode, type, metric } = metricsSearchSchema.shape;
    expect(mode.unwrap().safeParse(METRICS_SEARCH_DEFAULTS.mode).success).toBe(true);
    expect(type.unwrap().safeParse(METRICS_SEARCH_DEFAULTS.type).success).toBe(true);
    expect(metric.unwrap().safeParse(METRICS_SEARCH_DEFAULTS.metric).success).toBe(true);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useMetricsUrlState> | null } = { current: null };
  function Probe() {
    state.current = useMetricsUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/metrics${search}`,
    path: "/metrics",
    validateSearch: metricsSearchSchema,
    searchDefaults: METRICS_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useMetricsUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectionMode: "latest",
      metricType: "qubit",
      selectedMetric: "t1",
    });
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("reads its values from the URL", async () => {
    const { result } = await setup(
      "?chip=CHIP01&mode=best&type=coupling&metric=t2_echo&start=2026-01-01T00:00&end=2026-01-15T23:59",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectionMode: "best",
      metricType: "coupling",
      selectedMetric: "t2_echo",
      startDate: "2026-01-01T00:00",
      endDate: "2026-01-15T23:59",
    });
  });

  it("replaces the history entry and leaves defaults out of the URL", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("?mode=best&type=coupling&metric=t2");

    act(() => result().setSelectionMode("latest"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?type=coupling&metric=t2", history: "replace" }),
    );

    act(() => {
      result().setMetricType("qubit");
      result().setSelectedMetric("t1");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result()).toMatchObject({
      selectionMode: "latest",
      metricType: "qubit",
      selectedMetric: "t1",
    });
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("sets and clears the chip", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => result().setSelectedChip("CHIP01"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01"));

    act(() => result().setSelectedChip(""));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result().selectedChip).toBe("");
  });

  it("sets the time range and a quick range", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => {
      result().setStartDate("2026-01-01T00:00");
      result().setEndDate("2026-01-15T23:59");
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?start=2026-01-01T00:00&end=2026-01-15T23:59"),
    );

    act(() => result().setQuickRange(1));
    await waitFor(() => expect(result().startDate).not.toBe("2026-01-01T00:00"));
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1");

    act(() => result().setSelectionMode("best"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1&mode=best"));
  });
});
