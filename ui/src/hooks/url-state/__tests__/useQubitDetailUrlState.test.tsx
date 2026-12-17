import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import { QUBIT_DETAIL_SEARCH_DEFAULTS, qubitDetailSearchSchema } from "../qubitDetailSearch";
import { useQubitDetailUrlState } from "../useQubitDetailUrlState";
import { useQubitTimeSeriesUrlState } from "../useQubitTimeSeriesUrlState";

describe("qubitDetailSearchSchema", () => {
  it("reads every param from the URL", () => {
    expect(
      qubitDetailSearchSchema.parse(
        parseSearch(
          "?chip=CHIP01&task=CheckT1&qview=history&param=t2_echo&tag=weekly&start=2026-01-01T00:00&end=2026-01-15T23:59",
        ),
      ),
    ).toEqual({
      chip: "CHIP01",
      task: "CheckT1",
      qview: "history",
      param: "t2_echo",
      tag: "weekly",
      start: "2026-01-01T00:00",
      end: "2026-01-15T23:59",
    });
  });

  it.each(["", "?qview=bogus", "?task=a&task=b&param=a&param=b&tag=a&tag=b"])(
    "reads %j as the defaults instead of failing",
    (search) => {
      expect(qubitDetailSearchSchema.parse(parseSearch(search))).toEqual(
        QUBIT_DETAIL_SEARCH_DEFAULTS,
      );
    },
  );

  it.each([
    {
      chip: "CHIP01",
      task: "",
      qview: "timeseries",
      param: "t1",
      tag: "weekly",
      start: "a",
      end: "b",
    },
    QUBIT_DETAIL_SEARCH_DEFAULTS,
  ])("reads its own output %j unchanged, as a navigation hands it back", (search) => {
    expect(qubitDetailSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts the defaults as valid values, not as caught failures", () => {
    const { task, qview, param, tag } = qubitDetailSearchSchema.shape;
    expect(task.unwrap().safeParse(QUBIT_DETAIL_SEARCH_DEFAULTS.task).success).toBe(true);
    expect(qview.unwrap().safeParse(QUBIT_DETAIL_SEARCH_DEFAULTS.qview).success).toBe(true);
    expect(param.unwrap().safeParse(QUBIT_DETAIL_SEARCH_DEFAULTS.param).success).toBe(true);
    expect(tag.unwrap().safeParse(QUBIT_DETAIL_SEARCH_DEFAULTS.tag).success).toBe(true);
  });
});

function useQubitDetailPageUrlState() {
  return { detail: useQubitDetailUrlState(), timeSeries: useQubitTimeSeriesUrlState() };
}

async function setup(search: string) {
  const state: { current: ReturnType<typeof useQubitDetailPageUrlState> | null } = {
    current: null,
  };
  function Probe() {
    state.current = useQubitDetailPageUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/chip/CHIP01/qubit/3${search}`,
    path: "/chip/$chipId/qubit/$qubitId",
    validateSearch: qubitDetailSearchSchema,
    searchDefaults: QUBIT_DETAIL_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useQubitDetailUrlState and useQubitTimeSeriesUrlState", () => {
  it("return the defaults without URL params", async () => {
    const { result } = await setup("");
    expect(result().detail).toMatchObject({
      selectedChip: "",
      selectedTask: "CheckRabi",
      qubitViewMode: "dashboard",
    });
    expect(result().timeSeries).toMatchObject({ selectedParameter: "t1", selectedTag: "daily" });
  });

  it("read their values from the URL", async () => {
    const { result } = await setup(
      "?chip=CHIP01&task=CheckT1&qview=timeseries&param=t2_echo&tag=weekly&start=2026-01-01T00:00&end=2026-01-15T23:59",
    );
    expect(result().detail).toMatchObject({
      selectedChip: "CHIP01",
      selectedTask: "CheckT1",
      qubitViewMode: "timeseries",
      startDate: "2026-01-01T00:00",
      endDate: "2026-01-15T23:59",
    });
    expect(result().timeSeries).toMatchObject({
      selectedParameter: "t2_echo",
      selectedTag: "weekly",
    });
  });

  it("apply setters of both hooks called in one step, leaving defaults out", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("?task=CheckT1&tag=weekly");

    act(() => {
      result().detail.setSelectedChip("CHIP01");
      result().detail.setSelectedTask("CheckRabi");
      result().detail.setQubitViewMode("history");
      result().timeSeries.setSelectedParameter("t2_echo");
      result().timeSeries.setSelectedTag("daily");
    });
    await waitFor(() =>
      expect(lastUpdate()?.searchStr).toBe("?chip=CHIP01&qview=history&param=t2_echo"),
    );
    expect(result().detail).toMatchObject({ selectedTask: "CheckRabi", qubitViewMode: "history" });
    expect(result().timeSeries).toMatchObject({
      selectedParameter: "t2_echo",
      selectedTag: "daily",
    });
    expect(urlUpdates.every((update) => update.history === "replace")).toBe(true);
  });

  it("keeps an empty task, which the page replaces with the first task", async () => {
    const { result } = await setup("?task=");
    expect(result().detail.selectedTask).toBe("");
  });

  it("keeps query params it does not own and stays on the qubit's path", async () => {
    const { result, lastUpdate, router } = await setup("?project=p1");

    act(() => result().detail.setQubitViewMode("timeseries"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?project=p1&qview=timeseries"));
    expect(router.state.location.pathname).toBe("/chip/CHIP01/qubit/3");
  });
});
