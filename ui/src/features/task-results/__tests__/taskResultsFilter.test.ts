import { describe, expect, it } from "vite-plus/test";

import type { TaskResultListItem } from "@/schemas";

import {
  criteriaKey,
  hasCompactOnlyFilters,
  readTaskResultsCriteria,
  writeTaskResultsCriteria,
} from "../browse/browseSearchParams";
import { placePreview } from "../browse/FigureHoverPreview";
import {
  DEFAULT_CRITERIA,
  type TaskResultsCriteria,
  filterAndSortTaskResults,
  filterTaskResultsWithCounts,
} from "../browse/taskResultsFilter";

function result(task_id: string, fields: Partial<TaskResultListItem> = {}): TaskResultListItem {
  return {
    task_id,
    task_name: "CheckRabi",
    qid: "0",
    chip_id: "64Q",
    status: "completed",
    execution_id: "20261031-001",
    username: "admin",
    message: "",
    start_at: "2026-10-31T10:00:00Z",
    ...fields,
  };
}

const ids = (items: TaskResultListItem[], criteria: Partial<TaskResultsCriteria> = {}) =>
  filterAndSortTaskResults(items, { ...DEFAULT_CRITERIA, ...criteria }).map((item) => item.task_id);

describe("filterAndSortTaskResults", () => {
  const items = [
    result("a", { qid: "Q12", message: "Fit did not converge", status: "failed" }),
    result("b", { qid: "12-13", task_name: "CheckT1", start_at: "2026-10-31T12:00:00" }),
    result("c", { qid: "3", chip_id: "144Q", execution_id: "20261101-007", username: "lab" }),
    result("d", { qid: "5", start_at: null, status: "running" }),
    result("e", {
      qid: "12",
      task_name: "Ramsey",
      chip_id: "16Q",
      start_at: "2026-10-30T10:00:00Z",
    }),
  ];

  it.each<[string, Partial<TaskResultsCriteria>, string[]]>([
    ["a whole target, not part of one", { qid: " 12 " }, ["e"]],
    ["a target in its own case only", { qid: "q12" }, []],
    ["a whole execution", { executionId: "20261101-007 " }, ["c"]],
    ["no part of an execution", { executionId: "1101" }, []],
    ["part of a message in any case", { message: "FIT DID" }, ["a"]],
    ["a whole chip", { chipId: "64Q" }, ["b", "a", "d"]],
    ["a whole task name", { taskName: "Check" }, []],
    ["a whole username", { username: "lab" }, ["c"]],
    ["a status", { status: "running" }, ["d"]],
    ["every included word", { includeText: "rabi converge" }, ["a"]],
    ["no excluded word", { excludeText: "t1 converge" }, ["c", "e", "d"]],
    ["an included word and a target", { includeText: "check", qid: "12-13" }, ["b"]],
    ["part of a target, in any case", { includeText: "q1" }, ["a"]],
    ["part of an execution", { includeText: "1101" }, ["c"]],
    ["part of a chip", { includeText: "144q" }, ["c"]],
    ["no part of a chip", { excludeText: "64q" }, ["c", "e"]],
    ["no word across two fields", { includeText: "rabi0" }, []],
    [
      "an inclusive time range, with zoneless times read as UTC",
      { startFrom: "2026-10-31T12:00:00.000Z", startTo: "2026-10-31T12:00:00.000Z" },
      ["b"],
    ],
  ])("matches %s", (_label, criteria, expected) => {
    expect(ids(items, criteria)).toEqual(expected);
  });

  it("orders by start time, then task id, with undated results first in asc and last in desc", () => {
    const rows = [...items, result("f", { start_at: undefined })];
    expect(ids(rows)).toEqual(["b", "a", "c", "e", "d", "f"]);
    expect(ids(rows, { sortOrder: "asc" })).toEqual(["f", "d", "e", "c", "a", "b"]);
  });

  it("finds part of a task id by include and exclude", () => {
    const rows = [result("4f2a-aaaa"), result("4f2a-bbbb")];
    expect(ids(rows, { includeText: "4F2A" })).toEqual(["4f2a-aaaa", "4f2a-bbbb"]);
    expect(ids(rows, { includeText: "a-bb" })).toEqual(["4f2a-bbbb"]);
    expect(ids(rows, { excludeText: "bbbb" })).toEqual(["4f2a-aaaa"]);
  });

  it("counts every status that matches the other filters", () => {
    const { items: shown, statusCounts } = filterTaskResultsWithCounts(items, {
      ...DEFAULT_CRITERIA,
      status: "failed",
      chipId: "64Q",
    });
    expect(shown.map((item) => item.task_id)).toEqual(["a"]);
    expect(statusCounts).toEqual({ failed: 1, completed: 1, running: 1 });
  });
});

describe("compact view URL", () => {
  it("round-trips every filter and keeps unrelated parameters", () => {
    const search =
      "project=p1&view=compact&status=failed&chip_id=64Q&task_name=CheckRabi&qid=1&execution_id=e1" +
      "&username=admin&message_contains=fit&start_from=2026-10-31T00%3A00%3A00.000Z" +
      "&start_to=2026-11-01T00%3A00%3A00.000Z&include=a+b&exclude=c&sort=oldest";
    const params = new URLSearchParams(search);
    const criteria = readTaskResultsCriteria(params);
    expect(criteria).toMatchObject({ includeText: "a b", excludeText: "c", sortOrder: "asc" });
    expect(writeTaskResultsCriteria(params, criteria).toString()).toBe(params.toString());
  });

  it("leaves defaults, invalid times, and the Classic page out", () => {
    const params = new URLSearchParams("skip=50&start_from=yesterday&sort=newest");
    const criteria = readTaskResultsCriteria(params);
    expect(criteria).toEqual(DEFAULT_CRITERIA);
    expect(criteriaKey(criteria)).toBe("");
    expect(writeTaskResultsCriteria(params, criteria).toString()).toBe("");
    expect(hasCompactOnlyFilters(params)).toBe(false);
    expect(hasCompactOnlyFilters(new URLSearchParams("exclude=t1"))).toBe(true);
  });
});

describe("placePreview", () => {
  const viewport = { width: 1200, height: 800 };
  const anchorAt = (left: number, top: number) => ({ left, top, bottom: top + 40, width: 64 });

  it("opens below the thumbnail, or above it near the bottom edge", () => {
    expect(placePreview(anchorAt(600, 100), viewport).top).toBe(148);
    const above = placePreview(anchorAt(600, 700), viewport);
    expect(above.top + above.height).toBe(692);
  });

  it("stays inside the viewport", () => {
    for (const [left, top] of [
      [0, 0],
      [1190, 790],
      [600, 380],
    ]) {
      for (const size of [viewport, { width: 360, height: 300 }]) {
        const box = placePreview(anchorAt(left, top), size);
        expect(box.left).toBeGreaterThanOrEqual(0);
        expect(box.top).toBeGreaterThanOrEqual(0);
        expect(box.left + box.width).toBeLessThanOrEqual(size.width);
        expect(box.top + box.height).toBeLessThanOrEqual(size.height);
      }
    }
  });
});
