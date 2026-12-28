import { describe, expect, it } from "vite-plus/test";

import type { TaskResultListItem } from "@/schemas";

import {
  changedRunningResults,
  addLiveSnapshot,
  countPendingUpdates as countUpdates,
  type LoadedPage,
  mergeFreshest,
  pendingResults,
  type PendingResultsInput,
  runningResults,
} from "../browse/loadedResults";

function result(task_id: string, fields: Partial<TaskResultListItem> = {}): TaskResultListItem {
  return {
    task_id,
    task_name: "CheckRabi",
    qid: "0",
    chip_id: "64Q",
    status: "running",
    execution_id: "20261031-001",
    start_at: "2026-10-31T10:00:00Z",
    ...fields,
  };
}

const page = (requestedAt: number, ...items: TaskResultListItem[]): LoadedPage => ({
  items,
  total: items.length,
  skip: 0,
  limit: 50,
  status_counts: {},
  requestedAt,
});

const NONE = mergeFreshest([]);
const countPendingUpdates = (input: PendingResultsInput) => countUpdates(pendingResults(input));

describe("mergeFreshest", () => {
  it.each([
    ["later", [page(1, result("a")), page(2, result("a", { status: "completed" }))]],
    ["earlier", [page(2, result("a", { status: "completed" })), page(1, result("a"))]],
  ])("keeps the freshest copy of a result when it comes on the %s page", (_label, pages) => {
    const merged = mergeFreshest(pages);
    expect(merged.size).toBe(1);
    expect(merged.get("a")?.item.status).toBe("completed");
  });

  it("prefers the later page when both were asked for at the same time", () => {
    const merged = mergeFreshest([page(1, result("a")), page(1, result("a", { figure_count: 2 }))]);
    expect(merged.get("a")?.item.figure_count).toBe(2);
  });
});

it("addLiveSnapshot replaces the copies the added snapshot has", () => {
  const first = { items: [result("a"), result("b")], requestedAt: 1 };
  const second = { items: [result("a", { figure_count: 1 })], requestedAt: 2 };
  const third = { items: [result("b", { status: "failed" })], requestedAt: 3 };
  const snapshots = addLiveSnapshot(addLiveSnapshot([first], second), third);
  expect(snapshots).toEqual([second, third]);
});

describe("countPendingUpdates", () => {
  const shown = mergeFreshest([page(10, result("a"), result("b"))]);

  it.each<[string, Partial<TaskResultListItem>]>([
    ["completed", { status: "completed" }],
    ["failed", { status: "failed" }],
    ["ended", { end_at: "2026-10-31T10:01:00Z" }],
    ["ran longer", { elapsed_time: "0:00:12" }],
    ["saved a figure", { figure_count: 1 }],
    ["reported a message", { message: "Fit did not converge" }],
    ["reported a warning", { warnings: [{ code: "low_r2", message: "Low R2" }] }],
  ])("counts a running result that %s", (_label, fields) => {
    const head = page(20, result("a", fields), result("b"));
    expect(countPendingUpdates({ head, shown, known: NONE })).toEqual({
      newCount: 0,
      updatedCount: 1,
    });
  });

  it("counts new results apart from updated ones", () => {
    const head = page(20, result("new"), result("a", { status: "completed" }), result("b"));
    expect(countPendingUpdates({ head, shown, known: NONE })).toEqual({
      newCount: 1,
      updatedCount: 1,
    });
  });

  it("treats absent and empty fields alike", () => {
    const head = page(
      20,
      result("a", { end_at: null, message: "", warnings: [], figure_count: 0 }),
    );
    expect(countPendingUpdates({ head, shown, known: NONE })).toEqual({
      newCount: 0,
      updatedCount: 0,
    });
  });

  it("ignores an answer older than the row on hand", () => {
    const head = page(5, result("a", { status: "pending" }));
    expect(countPendingUpdates({ head, shown, known: NONE })).toEqual({
      newCount: 0,
      updatedCount: 0,
    });
  });

  it("compares with the row on screen before another list's copy", () => {
    const known = mergeFreshest([page(15, result("a", { status: "completed" }), result("c"))]);
    const head = page(20, result("a", { status: "completed" }), result("c"));
    expect(countPendingUpdates({ head, shown, known })).toEqual({ newCount: 0, updatedCount: 1 });
  });

  it("counts nothing before the first answer", () => {
    expect(countPendingUpdates({ head: undefined, shown, known: NONE })).toEqual({
      newCount: 0,
      updatedCount: 0,
    });
  });

  it("counts a result that both polls report once", () => {
    const head = page(20, result("a", { status: "completed" }));
    expect(countPendingUpdates({ head, shown, known: NONE, changed: new Set(["a", "b"]) })).toEqual(
      { newCount: 0, updatedCount: 2 },
    );
  });

  it("takes only results newer than those on hand as new when asked to", () => {
    const head = page(
      20,
      result("newer", { start_at: "2026-10-31T12:00:00Z" }),
      result("not-loaded", { start_at: "2026-10-31T10:59:00Z" }),
    );
    const newestKnownMs = Date.UTC(2026, 9, 31, 11);
    expect(countPendingUpdates({ head, shown, known: NONE, newestKnownMs }).newCount).toBe(1);
  });
});

describe("changedRunningResults", () => {
  const at = (minute: number) => `2026-10-31T10:0${minute}:00Z`;
  const running = runningResults(
    mergeFreshest([
      page(10, result("a", { start_at: at(2) }), result("b", { start_at: at(1) })),
      page(10, result("done", { status: "completed" })),
    ]),
    mergeFreshest([page(10, result("c", { start_at: at(3) }))]),
  );
  const changed = (answer: LoadedPage) => [...changedRunningResults(answer, running)].sort();

  it("finds the running results that ended or changed", () => {
    expect([...running.keys()]).toEqual(["a", "b", "c"]);
    const fresh = result("a", { start_at: at(2), figure_count: 1 });
    expect(changed(page(20, fresh, result("b", { start_at: at(1) })))).toEqual(["a", "c"]);
    expect(changed(page(20))).toEqual(["a", "b", "c"]);
  });

  it("does not judge results older than a full answer reaches", () => {
    const full = { ...page(20, result("other", { start_at: at(2) })), limit: 1 };
    expect(changed(full)).toEqual(["c"]);
  });

  it("ignores an answer older than the row on hand", () => {
    expect(changed(page(5))).toEqual([]);
  });

  it("goes by the row on screen when another list has a different copy", () => {
    const shown = mergeFreshest([page(10, result("a", { status: "completed" }))]);
    expect(runningResults(shown, mergeFreshest([page(5, result("a"))])).size).toBe(0);
  });
});
