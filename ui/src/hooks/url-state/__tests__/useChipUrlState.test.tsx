import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import { URL_DEFAULTS } from "../types";
import { CHIP_SEARCH_DEFAULTS, chipSearchSchema, useChipUrlState } from "../useChipUrlState";

const DATETIME_LOCAL = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

const FULL_SEARCH = {
  chip: "CHIP01",
  date: "20240101",
  task: "CheckT1",
  cooldown: "cd-1",
  view: "2q",
  start: "2024-01-01T00:00",
  end: "2024-01-02T12:30",
};

describe("chipSearchSchema", () => {
  it("reads every param from the URL as written", () => {
    expect(
      chipSearchSchema.parse(
        parseSearch(
          "?chip=CHIP01&date=20240101&task=CheckT1&cooldown=cd-1&start=2024-01-01T00:00&end=2024-01-02T12:30&view=2q",
        ),
      ),
    ).toEqual(FULL_SEARCH);
  });

  it("reads a missing or repeated value as its default", () => {
    expect(chipSearchSchema.parse({})).toEqual(CHIP_SEARCH_DEFAULTS);
    expect(chipSearchSchema.parse(parseSearch("?chip=a&chip=b&task=x&task=y"))).toEqual(
      CHIP_SEARCH_DEFAULTS,
    );
  });

  it.each([FULL_SEARCH, CHIP_SEARCH_DEFAULTS, { chip: "CHIP01", ...CHIP_SEARCH_DEFAULTS }])(
    "reads its own output %j unchanged, as a navigation hands it back",
    (search) => {
      expect(chipSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
    },
  );

  it("accepts the defaults as valid values, not as caught failures", () => {
    const { date, task, view } = chipSearchSchema.shape;
    expect(date.unwrap().safeParse(CHIP_SEARCH_DEFAULTS.date).success).toBe(true);
    expect(task.unwrap().safeParse(CHIP_SEARCH_DEFAULTS.task).success).toBe(true);
    expect(view.unwrap().safeParse(CHIP_SEARCH_DEFAULTS.view).success).toBe(true);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useChipUrlState> | null } = { current: null };
  function Probe() {
    state.current = useChipUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/chip${search}`,
    path: "/chip/",
    validateSearch: chipSearchSchema,
    searchDefaults: CHIP_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useChipUrlState", () => {
  it("returns the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result()).toMatchObject({
      selectedChip: "",
      selectedDate: URL_DEFAULTS.DATE,
      selectedTask: URL_DEFAULTS.TASK,
      selectedCooldownId: null,
      hasTimeRangeParams: false,
      viewMode: URL_DEFAULTS.VIEW,
    });
    expect(result().startDate).toMatch(DATETIME_LOCAL);
    expect(result().endDate).toMatch(DATETIME_LOCAL);
  });

  it("reads its values from the URL", async () => {
    const { result } = await setup(
      "?chip=CHIP01&date=20240101&task=CheckT1&cooldown=cd-1&start=2024-01-01T00:00&end=2024-01-02T12:30&view=2q",
    );
    expect(result()).toMatchObject({
      selectedChip: "CHIP01",
      selectedDate: "20240101",
      selectedTask: "CheckT1",
      selectedCooldownId: "cd-1",
      startDate: "2024-01-01T00:00",
      endDate: "2024-01-02T12:30",
      hasTimeRangeParams: true,
      viewMode: "2q",
    });
  });

  it("replaces the history entry and leaves defaults out of the URL", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("?date=20240101&task=CheckT1&view=2q");

    act(() => result().setSelectedDate(URL_DEFAULTS.DATE));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?task=CheckT1&view=2q", history: "replace" }),
    );

    act(() => result().setSelectedTask(URL_DEFAULTS.TASK));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?view=2q"));

    act(() => result().setViewMode(URL_DEFAULTS.VIEW));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result()).toMatchObject({
      selectedDate: URL_DEFAULTS.DATE,
      selectedTask: URL_DEFAULTS.TASK,
      viewMode: URL_DEFAULTS.VIEW,
    });
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("sets and clears the chip and cooldown", async () => {
    const { result, lastUpdate } = await setup("?cooldown=cd-1");
    expect(result().selectedCooldownId).toBe("cd-1");

    act(() => result().setSelectedChip("CHIP02"));
    await waitFor(() => expect(result().selectedChip).toBe("CHIP02"));

    act(() => result().setSelectedCooldownId(null));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=CHIP02"));
    expect(result().selectedCooldownId).toBeNull();

    act(() => result().setSelectedChip(""));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result().selectedChip).toBe("");
  });

  it("applies several changes made in one handler", async () => {
    const { result, lastUpdate } = await setup("?cooldown=cd-1");

    act(() => {
      result().setSelectedCooldownId(null);
      result().setStartDate("2024-01-01T00:00");
      result().setEndDate("2024-01-02T12:30");
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?start=2024-01-01T00:00&end=2024-01-02T12:30"),
    );
    expect(result()).toMatchObject({
      selectedCooldownId: null,
      startDate: "2024-01-01T00:00",
      endDate: "2024-01-02T12:30",
      hasTimeRangeParams: true,
    });
  });

  it("drops the range params when the dates are cleared", async () => {
    const { result, lastUpdate } = await setup("?start=2024-01-01T00:00&end=2024-01-02T12:30");

    act(() => {
      result().setStartDate("");
      result().setEndDate("");
    });
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe(""));
    expect(result().hasTimeRangeParams).toBe(false);
  });

  it("sets a quick range of the last days", async () => {
    const { result, lastUpdate } = await setup("");

    act(() => result().setQuickRange(1));
    await waitFor(() => expect(result().hasTimeRangeParams).toBe(true));
    const params = new URLSearchParams(lastUpdate()?.searchStr);
    expect(params.get("start")).toMatch(DATETIME_LOCAL);
    expect(params.get("end")).toMatch(DATETIME_LOCAL);
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?project=p1&qview=history");

    act(() => result().setSelectedChip("CHIP01"));
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?project=p1&qview=history&chip=CHIP01"),
    );
  });
});
