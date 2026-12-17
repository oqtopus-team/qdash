import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { renderAtRoute } from "@/test/router";

import { ANALYSIS_SEARCH_DEFAULTS, analysisSearchSchema } from "../analysisSearch";
import { useCorrelationUrlState } from "../useCorrelationUrlState";
import { useHistogramUrlState } from "../useHistogramUrlState";

async function setup<T>(useHook: () => T, search: string) {
  const state: { current: T | null } = { current: null };
  function Probe() {
    state.current = useHook();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/analysis${search}`,
    path: "/analysis",
    validateSearch: analysisSearchSchema,
    searchDefaults: ANALYSIS_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (state.current === null) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useHistogramUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup(useHistogramUrlState, "");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectionMode: "latest",
      selectedParameter: "t1",
      showAsErrorRate: false,
      customThreshold: null,
    });
  });

  it("reads its values from the URL", async () => {
    const { result } = await setup(
      useHistogramUrlState,
      "?chip=CHIP01&mode=average&param=t2_echo&errorRate=true&threshold=12.5",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectionMode: "average",
      selectedParameter: "t2_echo",
      showAsErrorRate: true,
      customThreshold: 12.5,
    });
  });

  it("sets and clears the custom threshold", async () => {
    const { result, lastUpdate } = await setup(useHistogramUrlState, "");

    act(() => result().setCustomThreshold(0.75));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?threshold=0.75"));
    expect(result().customThreshold).toBe(0.75);

    act(() => result().setCustomThreshold(null));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result().customThreshold).toBeNull();
  });

  it("clears the custom threshold when the parameter changes", async () => {
    const { result, lastUpdate } = await setup(
      useHistogramUrlState,
      "?param=t2_echo&threshold=3&project=p1",
    );

    act(() => result().setSelectedParameter("t1"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1"));
    expect(result()).toMatchObject({ selectedParameter: "t1", customThreshold: null });
  });

  it("applies setters called in one step and replaces the history entry", async () => {
    const { result, lastUpdate, urlUpdates } = await setup(useHistogramUrlState, "");

    act(() => {
      result().setSelectedChip("CHIP01");
      result().setSelectionMode("best");
      result().setShowAsErrorRate(true);
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01&mode=best&errorRate=true"),
    );
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });
});

describe("useCorrelationUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup(useCorrelationUrlState, "");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectionMode: "latest",
      xParameter: "t1",
      yParameter: "t2_echo",
    });
  });

  it("writes both axes and leaves their defaults out of the URL", async () => {
    const { result, lastUpdate } = await setup(useCorrelationUrlState, "?chip=CHIP01");

    act(() => {
      result().setXParameter("frequency");
      result().setYParameter("t1");
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01&xParam=frequency&yParam=t1"),
    );
    expect(result()).toMatchObject({ xParameter: "frequency", yParameter: "t1" });

    act(() => {
      result().setXParameter("t1");
      result().setYParameter("t2_echo");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01"));
  });
});
