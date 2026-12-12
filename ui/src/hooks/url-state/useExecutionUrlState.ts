import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { isExecutionDay } from "@/lib/executionArea";
import { searchFlag, searchPage } from "@/lib/router/searchSchema";

/** The values the Executions URL leaves out: the route strips them from every navigation. */
export const EXECUTION_SEARCH_DEFAULTS = { date: "latest", flat: false, page: 1 } as const;

/**
 * The Executions list's view as a URL holds it: a picked day (`date`, absent for the latest
 * runs), the flat list instead of grouped sessions (`flat=true`), and the page. A missing or
 * invalid value reads as its default, so an old link opens the grouped latest runs. The
 * execution and calibration session pages carry the same fields to link back to the list.
 */
export const executionViewSearchShape = {
  date: z
    .string()
    .refine((value) => value === EXECUTION_SEARCH_DEFAULTS.date || isExecutionDay(value))
    .catch(EXECUTION_SEARCH_DEFAULTS.date),
  flat: searchFlag,
  page: searchPage,
};

/** The Executions list's URL: the chip, and the view `executionViewSearchShape` reads. */
export const executionSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
  ...executionViewSearchShape,
});

interface UseExecutionUrlStateResult {
  selectedChip: string | null;
  /** Sets the chip without a history entry, as when the latest chip is picked by default. */
  setSelectedChip: (chip: string | null) => void;
  /** A day written `YYYYMMDD`, or `"latest"` when none is picked or the URL's is invalid. */
  selectedDate: string;
  /** Whether sessions are grouped; `flat=true` shows every execution on its own. */
  groupSessions: boolean;
  /** One-based page, at least 1. A missing, non-numeric or non-positive `page` reads as 1. */
  page: number;
  // The list changes resolve once the router has applied the new URL, which happens after
  // the call returns; a caller that waits for the new list can await them in a transition.
  /** Picks another chip: its own days apply, so the day and page are reset. */
  changeChip: (chip: string | null) => Promise<void>;
  /** Picks a day, or `"latest"`, and returns to the first page. */
  changeDate: (date: string) => Promise<void>;
  /** Groups sessions or shows the flat list, and returns to the first page. */
  changeGrouping: (grouped: boolean) => Promise<void>;
  /** Goes to a page; `replace` corrects the URL without adding a history entry. */
  setPage: (page: number, options?: { replace?: boolean }) => Promise<void>;
  /**
   * Sets the default chip of a newly switched project and drops the previous chip's day and
   * page, in one URL update without a history entry.
   */
  resetForProject: (chip: string) => void;
}

type ExecutionSearch = z.output<typeof executionSearchSchema>;

const executionRoute = getRouteApi("/_auth/execution/");

/**
 * Chip, day, grouping and page of the Executions list, kept in the URL so reload, Back and a
 * link back from a session or execution page restore them. A filter change adds a history
 * entry and returns to the first page.
 */
export function useExecutionUrlState(): UseExecutionUrlStateResult {
  const { chip, date, flat, page } = executionRoute.useSearch();
  const navigate = executionRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<ExecutionSearch>, history: "push" | "replace") =>
      navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: history === "replace",
        hash: true,
        resetScroll: false,
      }),
    [navigate],
  );

  const setSelectedChip = useCallback(
    (next: string | null) => void update({ chip: next || undefined }, "replace"),
    [update],
  );

  const changeChip = useCallback(
    (next: string | null) => update({ chip: next || undefined, date: "latest", page: 1 }, "push"),
    [update],
  );

  const changeDate = useCallback(
    (next: string) => update({ date: next || "latest", page: 1 }, "push"),
    [update],
  );

  const changeGrouping = useCallback(
    (grouped: boolean) => update({ flat: !grouped, page: 1 }, "push"),
    [update],
  );

  const setPage = useCallback(
    (next: number, options: { replace?: boolean } = {}) =>
      update({ page: next > 1 ? Math.floor(next) : 1 }, options.replace ? "replace" : "push"),
    [update],
  );

  const resetForProject = useCallback(
    (next: string) => void update({ chip: next || undefined, date: "latest", page: 1 }, "replace"),
    [update],
  );

  return {
    selectedChip: chip ?? null,
    setSelectedChip,
    selectedDate: date,
    groupSessions: !flat,
    page,
    changeChip,
    changeDate,
    changeGrouping,
    setPage,
    resetForProject,
  };
}
