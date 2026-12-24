import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import {
  EVALUATION_RUNS_SEARCH_DEFAULTS,
  evaluationRunsSearchSchema,
  useEvaluationRunsUrlState,
} from "../useEvaluationRunsUrlState";

describe("evaluationRunsSearchSchema", () => {
  it("reads the scope, filters and page from the URL", () => {
    expect(
      evaluationRunsSearchSchema.parse(
        parseSearch("?scope=executions&chip=64Qv1&task=CheckT1&page=3"),
      ),
    ).toEqual({ scope: "executions", chip: "64Qv1", task: "CheckT1", page: 3 });
  });

  it.each(["", "?scope=bogus&page=0", "?scope=tasks&scope=executions&page=x"])(
    "reads %j as the defaults instead of failing",
    (search) => {
      expect(evaluationRunsSearchSchema.parse(parseSearch(search))).toEqual(
        EVALUATION_RUNS_SEARCH_DEFAULTS,
      );
    },
  );

  it.each([
    { scope: "executions", chip: "64Qv1", task: "CheckT1", page: 2 },
    { ...EVALUATION_RUNS_SEARCH_DEFAULTS, chip: "64Qv1", task: undefined },
    EVALUATION_RUNS_SEARCH_DEFAULTS,
  ])("reads its own output %j unchanged, as a navigation hands it back", (search) => {
    expect(evaluationRunsSearchSchema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts the task scope as a valid value, not as a caught failure", () => {
    const strict = evaluationRunsSearchSchema.shape.scope.unwrap();
    expect(strict.safeParse("tasks").success).toBe(true);
    expect(strict.safeParse("bogus").success).toBe(false);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useEvaluationRunsUrlState> | null } = {
    current: null,
  };
  function Probe() {
    state.current = useEvaluationRunsUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/evaluations${search}`,
    path: "/evaluations/",
    validateSearch: evaluationRunsSearchSchema,
    searchDefaults: EVALUATION_RUNS_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useEvaluationRunsUrlState", () => {
  it("restores chip, task and page from the URL", async () => {
    const { result } = await setup("?chip=64Qv1&task=CheckT1&page=3");
    expect(result()).toMatchObject({ chipId: "64Qv1", taskName: "CheckT1", page: 3 });
  });

  it.each([
    ["", "tasks"],
    ["?scope=executions", "executions"],
    ["?scope=bogus", "tasks"],
  ])("reads the scope of %j as %s", async (search, scope) => {
    expect((await setup(search)).result().scope).toBe(scope);
  });

  it.each(["", "?page=abc", "?page=0", "?page=-2"])(
    "reads %j as the first page",
    async (search) => {
      expect((await setup(search)).result().page).toBe(1);
    },
  );

  it("returns to the first page when the scope changes", async () => {
    const { result, lastUpdate } = await setup("?chip=64Qv1&page=3");

    act(() => result().setScope("executions"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?chip=64Qv1&scope=executions", history: "push" }),
    );
    expect(result()).toMatchObject({ scope: "executions", chipId: "64Qv1", page: 1 });

    act(() => result().setScope("tasks"));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?chip=64Qv1"));
  });

  it("returns to the first page when a filter changes, adding a history entry", async () => {
    const { result, lastUpdate } = await setup("?chip=64Qv1&page=3");

    act(() => result().setTaskName("CheckRabi"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?chip=64Qv1&task=CheckRabi", history: "push" }),
    );
    expect(result()).toMatchObject({ chipId: "64Qv1", taskName: "CheckRabi", page: 1 });

    act(() => result().setChipId(""));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?task=CheckRabi"));
  });

  it("pushes page changes and replaces corrections", async () => {
    const { result, lastUpdate } = await setup("?page=2");

    act(() => result().setPage(3));
    await waitFor(() => expect(lastUpdate()).toEqual({ searchStr: "?page=3", history: "push" }));

    act(() => result().setPage(1, { replace: true }));
    await waitFor(() => expect(lastUpdate()).toEqual({ searchStr: "", history: "replace" }));
    expect(result().page).toBe(1);
  });

  it("restores the previous filters and page on Back", async () => {
    const { result, back } = await setup("?chip=64Qv1&page=2");

    act(() => result().setTaskName("CheckRabi"));
    await waitFor(() => expect(result().taskName).toBe("CheckRabi"));

    await back();
    expect(result()).toMatchObject({ chipId: "64Qv1", taskName: "", page: 2 });
  });
});
