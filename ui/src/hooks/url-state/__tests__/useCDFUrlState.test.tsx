import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { renderAtRoute } from "@/test/router";

import { ANALYSIS_SEARCH_DEFAULTS, analysisSearchSchema } from "../analysisSearch";
import { URL_DEFAULTS } from "../types";
import { useCDFUrlState } from "../useCDFUrlState";

const DATETIME_LOCAL = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

async function setup(search: string) {
  const state: { current: ReturnType<typeof useCDFUrlState> | null } = { current: null };
  function Probe() {
    state.current = useCDFUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/analysis${search}`,
    path: "/analysis",
    validateSearch: analysisSearchSchema,
    searchDefaults: ANALYSIS_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useCDFUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectionMode: "latest",
      selectedParameters: [...URL_DEFAULTS.CDF_PARAMETERS],
      showAsErrorRate: false,
    });
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("reads its values from the URL", async () => {
    const { result } = await setup(
      "?chip=CHIP01&mode=best&params=frequency,amplitude&errorRate=true&start=2026-01-01T00:00&end=2026-01-15T23:59",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectionMode: "best",
      selectedParameters: ["frequency", "amplitude"],
      showAsErrorRate: true,
      startDate: "2026-01-01T00:00",
      endDate: "2026-01-15T23:59",
    });
  });

  it("reads an empty parameter list as empty, not as the defaults", async () => {
    const { result } = await setup("?params=");
    expect(result().selectedParameters).toEqual([]);
  });

  it("replaces the history entry and leaves defaults out of the URL", async () => {
    const { result, lastUpdate, urlUpdates } = await setup(
      "?mode=best&params=frequency&errorRate=true",
    );

    act(() => {
      result().setSelectionMode("latest");
      result().setSelectedParameters([...URL_DEFAULTS.CDF_PARAMETERS]);
      result().setShowAsErrorRate(false);
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result()).toMatchObject({
      selectionMode: "latest",
      selectedParameters: [...URL_DEFAULTS.CDF_PARAMETERS],
      showAsErrorRate: false,
    });
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("writes a non-default parameter list and flag", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => {
      result().setSelectedParameters(["t1", "frequency"]);
      result().setShowAsErrorRate(true);
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?params=t1,frequency&errorRate=true"),
    );
    expect(result()).toMatchObject({
      selectedParameters: ["t1", "frequency"],
      showAsErrorRate: true,
    });
  });

  it("sets the time range and keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1");

    act(() => {
      result().setStartDate("2026-01-01T00:00");
      result().setEndDate("2026-01-15T23:59");
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe(
        "?project=p1&start=2026-01-01T00:00&end=2026-01-15T23:59",
      ),
    );
  });
});
