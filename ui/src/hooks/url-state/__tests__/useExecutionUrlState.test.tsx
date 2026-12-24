import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import {
  EXECUTION_SEARCH_DEFAULTS,
  executionSearchSchema,
  useExecutionUrlState,
} from "../useExecutionUrlState";

describe("executionSearchSchema", () => {
  it("reads a day, the flat list and the page from the URL", () => {
    expect(
      executionSearchSchema.parse(parseSearch("?chip=CHIP01&date=20261120&flat=true&page=2")),
    ).toEqual({ chip: "CHIP01", date: "20261120", flat: true, page: 2 });
  });

  it("reads a missing value as its default", () => {
    expect(executionSearchSchema.parse({})).toEqual(EXECUTION_SEARCH_DEFAULTS);
  });

  it("reads malformed values as the defaults instead of failing", () => {
    expect(
      executionSearchSchema.parse(parseSearch("?chip=a&chip=b&date=2026-11-20&flat=maybe&page=-4")),
    ).toEqual({ chip: undefined, ...EXECUTION_SEARCH_DEFAULTS });
  });

  it.each([
    { chip: "CHIP01", date: "20261120", flat: true, page: 3 },
    { chip: "CHIP01", ...EXECUTION_SEARCH_DEFAULTS },
    EXECUTION_SEARCH_DEFAULTS,
  ])("reads its own output %j unchanged, as a navigation hands it back", (search) => {
    expect(executionSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts the latest day as a valid value, not as a caught failure", () => {
    const strict = executionSearchSchema.shape.date.unwrap();
    expect(strict.safeParse("latest").success).toBe(true);
    expect(strict.safeParse("20261301").success).toBe(false);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useExecutionUrlState> | null } = { current: null };
  function Probe() {
    state.current = useExecutionUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/execution${search}`,
    path: "/execution/",
    validateSearch: executionSearchSchema,
    searchDefaults: EXECUTION_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useExecutionUrlState", () => {
  it("opens an old link as the grouped latest runs on the first page", async () => {
    const { result } = await setup("?chip=CHIP01");
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectedDate: "latest",
      groupSessions: true,
      page: 1,
    });
  });

  it("reads no chip as null", async () => {
    expect((await setup("")).result().selectedChip).toBeNull();
  });

  it("restores a day, the flat list and the page", async () => {
    const { result } = await setup("?chip=CHIP01&date=20261120&flat=true&page=2");
    expect(result()).toMatchObject({
      selectedDate: "20261120",
      groupSessions: false,
      page: 2,
    });
  });

  it.each([
    "?date=20261301",
    "?date=2026-11-20",
    "?date=latest",
    "?flat=yes",
    "?page=0",
    "?page=x",
  ])("reads %j as the default", async (search) => {
    expect((await setup(search)).result()).toMatchObject({
      selectedDate: "latest",
      groupSessions: true,
      page: 1,
    });
  });

  it("adds a history entry per change and returns to the first page", async () => {
    const { result, lastUpdate } = await setup("?chip=CHIP01&date=20261120&page=3");

    await act(() => result().changeGrouping(false));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({
        searchStr: "?chip=CHIP01&date=20261120&flat=true",
        history: "push",
      }),
    );
    expect(result()).toMatchObject({ groupSessions: false, page: 1 });

    await act(() => result().changeDate("latest"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01&flat=true"));

    await act(() => result().setPage(2));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01&flat=true&page=2"));

    // Another chip has its own days: the day and page reset, the grouping stays.
    await act(() => result().changeDate("20261120"));
    await waitFor(() => expect(result().selectedDate).toBe("20261120"));
    await act(() => result().changeChip("CHIP02"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?chip=CHIP02&flat=true", history: "push" }),
    );
  });

  it("restores the previous view on Back", async () => {
    const { result, back } = await setup("?chip=CHIP01");

    await act(() => result().setPage(2));
    await waitFor(() => expect(result().page).toBe(2));
    await act(() => result().changeGrouping(false));
    await waitFor(() => expect(result().groupSessions).toBe(false));

    await back();
    expect(result()).toMatchObject({ groupSessions: true, page: 2 });
    await back();
    expect(result()).toMatchObject({ selectedChip: "CHIP01", page: 1 });
  });

  it("replaces the URL when the default chip is set or the project changes", async () => {
    const { result, lastUpdate } = await setup("?date=20261120&page=2");

    act(() => result().setSelectedChip("CHIP01"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({
        searchStr: "?date=20261120&page=2&chip=CHIP01",
        history: "replace",
      }),
    );

    act(() => result().resetForProject("CHIP02"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?chip=CHIP02", history: "replace" }),
    );
  });

  it("removes the chip for null or an empty string", async () => {
    const { result } = await setup("?chip=CHIP01");

    act(() => result().setSelectedChip(""));
    await waitFor(() => expect(result().selectedChip).toBeNull());
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1&chip=CHIP01#log");

    await act(() => result().setPage(2));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1&chip=CHIP01&page=2"));
  });
});
