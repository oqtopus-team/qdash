import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { searchPage } from "@/lib/router/searchSchema";

/** What the AI Evaluations page lists: task evaluation runs, or AI diagnoses of executions. */
const EVALUATION_SCOPES = ["tasks", "executions"] as const;
export type EvaluationScope = (typeof EVALUATION_SCOPES)[number];

/** The values the AI Evaluations URL leaves out: the route strips them from every navigation. */
export const EVALUATION_RUNS_SEARCH_DEFAULTS = { scope: "tasks", page: 1 } as const;

/**
 * The AI Evaluations page's URL: the listed scope, the chip and task filters, and a one-based
 * page. A missing or invalid value reads as its default.
 */
export const evaluationRunsSearchSchema = z.object({
  scope: z.enum(EVALUATION_SCOPES).catch(EVALUATION_RUNS_SEARCH_DEFAULTS.scope),
  chip: z.string().optional().catch(undefined),
  task: z.string().optional().catch(undefined),
  page: searchPage,
});

type EvaluationRunsSearch = z.output<typeof evaluationRunsSearchSchema>;

interface UseEvaluationRunsUrlStateResult {
  scope: EvaluationScope;
  chipId: string;
  taskName: string;
  /** One-based page, at least 1. A missing, non-numeric or non-positive `page` reads as 1. */
  page: number;
  /** Switches the list, returning to its first page and keeping the chip filter. */
  setScope: (scope: EvaluationScope) => void;
  setChipId: (chipId: string) => void;
  setTaskName: (taskName: string) => void;
  /** Goes to a page; `replace` corrects the URL without adding a history entry. */
  setPage: (page: number, options?: { replace?: boolean }) => void;
}

const evaluationsRoute = getRouteApi("/_auth/evaluations/");

/**
 * The listed scope, the chip and task filters, and the page of the AI Evaluations page, kept in
 * the URL so reload, Back and a shared link restore them. Each change adds a history entry, and
 * changing the scope or a filter returns to the first page.
 */
export function useEvaluationRunsUrlState(): UseEvaluationRunsUrlStateResult {
  const { scope, chip, task, page } = evaluationsRoute.useSearch();
  const navigate = evaluationsRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<EvaluationRunsSearch>, history: "push" | "replace") => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: history === "replace",
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const setScope = useCallback(
    (next: EvaluationScope) => update({ scope: next, page: 1 }, "push"),
    [update],
  );

  const setChipId = useCallback(
    (next: string) => update({ chip: next || undefined, page: 1 }, "push"),
    [update],
  );

  const setTaskName = useCallback(
    (next: string) => update({ task: next || undefined, page: 1 }, "push"),
    [update],
  );

  const setPage = useCallback(
    (next: number, options: { replace?: boolean } = {}) =>
      update({ page: next > 1 ? Math.floor(next) : 1 }, options.replace ? "replace" : "push"),
    [update],
  );

  return {
    scope,
    chipId: chip ?? "",
    taskName: task ?? "",
    page,
    setScope,
    setChipId,
    setTaskName,
    setPage,
  };
}
