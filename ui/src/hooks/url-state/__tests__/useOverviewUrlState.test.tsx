import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import {
  OVERVIEW_SEARCH_DEFAULTS,
  overviewSearchSchema,
  useOverviewUrlState,
} from "../useOverviewUrlState";

const DATETIME_LOCAL = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

describe("overviewSearchSchema", () => {
  it("reads every param from the URL", () => {
    expect(
      overviewSearchSchema.parse(
        parseSearch("?chip=CHIP01&mode=best&start=2026-01-01T00:00&end=2026-01-15T23:59"),
      ),
    ).toEqual({
      chip: "CHIP01",
      mode: "best",
      start: "2026-01-01T00:00",
      end: "2026-01-15T23:59",
    });
  });

  it.each(["", "?mode=bogus", "?mode=best&mode=average&chip=a&chip=b"])(
    "reads %j as the defaults instead of failing",
    (search) => {
      expect(overviewSearchSchema.parse(parseSearch(search))).toEqual(OVERVIEW_SEARCH_DEFAULTS);
    },
  );

  it.each([{ chip: "CHIP01", mode: "average", start: "a", end: "b" }, OVERVIEW_SEARCH_DEFAULTS])(
    "reads its own output %j unchanged, as a navigation hands it back",
    (search) => {
      expect(overviewSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
    },
  );

  it("accepts the default mode as a valid value, not as a caught failure", () => {
    const { mode } = overviewSearchSchema.shape;
    expect(mode.unwrap().safeParse(OVERVIEW_SEARCH_DEFAULTS.mode).success).toBe(true);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useOverviewUrlState> | null } = { current: null };
  function Probe() {
    state.current = useOverviewUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/overview${search}`,
    path: "/overview",
    validateSearch: overviewSearchSchema,
    searchDefaults: OVERVIEW_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useOverviewUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectionMode: "latest",
      hasUrlRange: false,
    });
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("reads a valid range from the URL and reports it", async () => {
    const { result } = await setup(
      "?chip=CHIP01&mode=best&start=2026-06-01T00:00&end=2026-06-08T00:00",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectionMode: "best",
      startDate: "2026-06-01T00:00",
      endDate: "2026-06-08T00:00",
      hasUrlRange: true,
    });
  });

  it.each([
    "?start=&end=",
    "?start=2026-02-30T00:00&end=2026-03-03T00:00",
    "?start=2026-06-01T00:00",
  ])("does not report %j as a URL range", async (search) => {
    const { result } = await setup(search);
    expect(result().hasUrlRange).toBe(false);
  });

  it("replaces the history entry and leaves the default mode out of the URL", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("?mode=best");

    act(() => {
      result().setSelectedChip("CHIP01");
      result().setSelectionMode("latest");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01"));
    expect(result()).toMatchObject({ selectedChip: "CHIP01", selectionMode: "latest" });
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("sets a quick range that the URL then reports", async () => {
    const { result } = await setup("");

    act(() => result().setQuickRange(1));
    await waitFor(() => expect(result().hasUrlRange).toBe(true));
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1");

    act(() => result().setSelectionMode("best"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1&mode=best"));
  });
});
