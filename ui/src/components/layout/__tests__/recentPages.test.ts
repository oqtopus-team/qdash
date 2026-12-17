// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import {
  clearRecentPages,
  describeRecentPage,
  getRecentPagesSnapshot,
  MAX_RECENT_PAGES,
  recentPagesFor,
  recordRecentPage,
  subscribeRecentPages,
} from "@/components/layout/command-palette/recentPages";

const STORAGE_KEY = "qdash.commandPalette.recentPages";

function hrefs(projectId: string | null): string[] {
  return recentPagesFor(getRecentPagesSnapshot(), projectId).map((page) => page.href);
}

describe("recent pages", () => {
  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  describe("describeRecentPage", () => {
    it.each([
      ["/overview", "Overview", "Explore"],
      ["/inbox", "Inbox", "Inbox"],
      ["/chip/64Qv3/qubit/5", "Qubit Q5", "64Qv3"],
      ["/executions/exec-1", "Execution exec-1", "Execution"],
      ["/execution/64Qv3/exec-1", "Execution exec-1", "64Qv3"],
      ["/execution/64Qv3/sessions/s-1", "Session s-1", "64Qv3"],
      ["/calibration-sessions/cs-1", "Calibration session cs-1", "Execution"],
      ["/task-results/t-1", "Task result t-1", "Task Results"],
      ["/workflow/daily%20cal", "Workflow daily cal", "Workflow"],
      ["/forum/post-1", "Thread post-1", "Forum"],
      ["/knowledge/CheckT1", "CheckT1", "Knowledge"],
      ["/dashboards/dash-1", "Dashboard dash-1", "Dashboards"],
      ["/evaluations/run-1", "Evaluation run-1", "AI Evaluations"],
      ["/agent-sessions/a-1", "Agent session a-1", "Agent"],
    ])("labels %s", (href, label, hint) => {
      expect(describeRecentPage(href)).toMatchObject({ href, label, hint });
    });

    it("drops the query, hash, and trailing slash from the path", () => {
      expect(describeRecentPage("/chip/64Qv3/qubit/5/?project=p#top")?.href).toBe(
        "/chip/64Qv3/qubit/5",
      );
    });

    it.each([
      "/login",
      "/",
      "/workflow/new",
      "/forum/new",
      "/dashboards/new",
      "/evaluations/compare",
      "/chip/64Qv3",
      "/unknown/page",
    ])("does not remember %s", (href) => {
      expect(describeRecentPage(href)).toBeNull();
    });
  });

  it("keeps the most recent visit first and lists each page once", () => {
    recordRecentPage("/overview", "p1");
    recordRecentPage("/chip/64Qv3/qubit/5", "p1");
    recordRecentPage("/overview", "p1");

    expect(hrefs("p1")).toEqual(["/overview", "/chip/64Qv3/qubit/5"]);
  });

  it("treats the same path with another query as the same page", () => {
    recordRecentPage("/metrics?metric=t1", "p1");
    recordRecentPage("/metrics?metric=t2", "p1");
    expect(hrefs("p1")).toEqual(["/metrics"]);
  });

  it(`keeps at most ${MAX_RECENT_PAGES} pages`, () => {
    for (let qubit = 0; qubit < MAX_RECENT_PAGES + 3; qubit++) {
      recordRecentPage(`/chip/64Qv3/qubit/${qubit}`, "p1");
    }
    const pages = hrefs("p1");
    expect(pages).toHaveLength(MAX_RECENT_PAGES);
    expect(pages[0]).toBe(`/chip/64Qv3/qubit/${MAX_RECENT_PAGES + 2}`);
    expect(pages).not.toContain("/chip/64Qv3/qubit/0");
  });

  it("keeps a separate history for each project", () => {
    recordRecentPage("/overview", "p1");
    recordRecentPage("/metrics", "p2");

    expect(hrefs("p1")).toEqual(["/overview"]);
    expect(hrefs("p2")).toEqual(["/metrics"]);
    expect(hrefs(null)).toEqual([]);
  });

  it("clears only the given project's history", () => {
    recordRecentPage("/overview", "p1");
    recordRecentPage("/metrics", "p2");
    clearRecentPages("p1");

    expect(hrefs("p1")).toEqual([]);
    expect(hrefs("p2")).toEqual(["/metrics"]);
  });

  it("ignores pages that are not worth remembering", () => {
    recordRecentPage("/login", "p1");
    recordRecentPage("/workflow/new", "p1");
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it("notifies subscribers on record and clear, and stops after unsubscribing", () => {
    const listener = vi.fn();
    const unsubscribe = subscribeRecentPages(listener);
    recordRecentPage("/overview", "p1");
    clearRecentPages("p1");
    expect(listener).toHaveBeenCalledTimes(2);

    unsubscribe();
    recordRecentPage("/metrics", "p1");
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("returns the same snapshot until the storage changes", () => {
    recordRecentPage("/overview", "p1");
    const first = getRecentPagesSnapshot();
    expect(getRecentPagesSnapshot()).toBe(first);
    recordRecentPage("/metrics", "p1");
    expect(getRecentPagesSnapshot()).not.toBe(first);
  });

  it.each([
    ["invalid JSON", "{"],
    ["an array", "[]"],
    ["non-string entries", JSON.stringify({ p1: [1, null, "/overview"] })],
  ])("reads %s in storage without failing", (_label, raw) => {
    localStorage.setItem(STORAGE_KEY, raw);
    expect(() => hrefs("p1")).not.toThrow();
    expect(hrefs("p1").every((href) => href === "/overview")).toBe(true);
  });

  it("skips stored paths that no longer have a label", () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ p1: ["/gone", "/overview"] }));
    expect(hrefs("p1")).toEqual(["/overview"]);
  });

  it("keeps working when the storage refuses reads and writes", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("quota");
    });
    expect(() => recordRecentPage("/overview", "p1")).not.toThrow();
    expect(() => clearRecentPages("p1")).not.toThrow();
    expect(hrefs("p1")).toEqual([]);
  });
});
