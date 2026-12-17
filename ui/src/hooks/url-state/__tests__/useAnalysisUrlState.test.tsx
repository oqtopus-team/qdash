import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import { ANALYSIS_SEARCH_DEFAULTS, analysisSearchSchema, readParamList } from "../analysisSearch";
import { useAnalysisUrlState } from "../useAnalysisUrlState";

describe("analysisSearchSchema", () => {
  it("reads every param from the URL", () => {
    expect(
      analysisSearchSchema.parse(
        parseSearch(
          "?aview=histogram&chip=CHIP01&parameter=t2_echo&params=t1,t2_echo&tag=weekly&mode=best" +
            "&param=t2_star&errorRate=TRUE&threshold=0.25&xParam=a&yParam=b" +
            "&start=2026-01-01T00:00&end=2026-01-15T23:59",
        ),
      ),
    ).toEqual({
      aview: "histogram",
      chip: "CHIP01",
      parameter: "t2_echo",
      params: "t1,t2_echo",
      tag: "weekly",
      mode: "best",
      param: "t2_star",
      errorRate: true,
      threshold: 0.25,
      xParam: "a",
      yParam: "b",
      start: "2026-01-01T00:00",
      end: "2026-01-15T23:59",
    });
  });

  it.each([
    "",
    "?aview=bogus&mode=bogus&errorRate=yes&threshold=abc",
    "?mode=best&mode=average&param=a&param=b&chip=a&chip=b",
  ])("reads %j as the defaults instead of failing", (search) => {
    expect(analysisSearchSchema.parse(parseSearch(search))).toEqual(ANALYSIS_SEARCH_DEFAULTS);
  });

  it("reads a threshold by its leading number, as nuqs did", () => {
    expect(analysisSearchSchema.parse(parseSearch("?threshold=1.5e-3x")).threshold).toBe(0.0015);
  });

  it.each([
    {
      aview: "cdf",
      chip: "CHIP01",
      parameter: "t1",
      params: "t1,t2_echo",
      tag: "daily",
      mode: "average",
      param: "t2_echo",
      errorRate: true,
      threshold: 0.5,
      xParam: "a",
      yParam: "b",
      start: "a",
      end: "b",
    },
    { ...ANALYSIS_SEARCH_DEFAULTS, params: "" },
    ANALYSIS_SEARCH_DEFAULTS,
  ])("reads its own output %j unchanged, as a navigation hands it back", (search) => {
    expect(analysisSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts the defaults as valid values, not as caught failures", () => {
    const { mode, param, errorRate, xParam, yParam } = analysisSearchSchema.shape;
    expect(mode.unwrap().safeParse(ANALYSIS_SEARCH_DEFAULTS.mode).success).toBe(true);
    expect(param.unwrap().safeParse(ANALYSIS_SEARCH_DEFAULTS.param).success).toBe(true);
    expect(errorRate.unwrap().safeParse(ANALYSIS_SEARCH_DEFAULTS.errorRate).success).toBe(true);
    expect(xParam.unwrap().safeParse(ANALYSIS_SEARCH_DEFAULTS.xParam).success).toBe(true);
    expect(yParam.unwrap().safeParse(ANALYSIS_SEARCH_DEFAULTS.yParam).success).toBe(true);
  });
});

describe("readParamList", () => {
  it.each([
    [undefined, undefined],
    ["", []],
    ["t1", ["t1"]],
    ["t1,t2_echo", ["t1", "t2_echo"]],
  ])("reads %j as %j", (params, list) => {
    expect(readParamList(params)).toEqual(list);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useAnalysisUrlState> | null } = { current: null };
  function Probe() {
    state.current = useAnalysisUrlState();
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

describe("useAnalysisUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectedParameter: "t1",
      selectedParameters: [],
      selectedTag: "",
      analysisViewType: "timeseries",
    });
  });

  it("reads its values from the URL", async () => {
    const { result } = await setup(
      "?chip=CHIP01&parameter=t2_echo&params=t1,t2_echo&tag=weekly&aview=correlation",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectedParameter: "t2_echo",
      selectedParameters: ["t1", "t2_echo"],
      selectedTag: "weekly",
      analysisViewType: "correlation",
    });
  });

  it("keeps the view and parameter in the URL even at their defaults, as it did under nuqs", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("");

    act(() => {
      result().setAnalysisViewType("timeseries");
      result().setSelectedParameter("t1");
    });
    await waitFor(() =>
      expect(lastUpdate()).toEqual({
        searchStr: "?aview=timeseries&parameter=t1",
        history: "replace",
      }),
    );
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("writes the secondary parameters comma-separated and clears an empty list", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => result().setSelectedParameters(["t1", "t2_echo"]));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?params=t1,t2_echo"));
    expect(result().selectedParameters).toEqual(["t1", "t2_echo"]);

    act(() => result().setSelectedParameters([]));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result().selectedParameters).toEqual([]);
  });

  it("sets and clears the chip and tag in one step", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => {
      result().setSelectedChip("CHIP02");
      result().setSelectedTag("weekly");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP02&tag=weekly"));

    act(() => {
      result().setSelectedChip("");
      result().setSelectedTag("");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result()).toMatchObject({ selectedChip: "", selectedTag: "" });
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1&mode=best");

    act(() => result().setSelectedChip("CHIP01"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1&mode=best&chip=CHIP01"));
  });
});
