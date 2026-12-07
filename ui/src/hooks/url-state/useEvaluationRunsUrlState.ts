import { useCallback } from "react";

import { parseAsInteger, parseAsString, parseAsStringLiteral, useQueryStates } from "nuqs";

/** What the AI Evaluations page lists: task evaluation runs, or AI diagnoses of executions. */
const EVALUATION_SCOPES = ["tasks", "executions"] as const;
export type EvaluationScope = (typeof EVALUATION_SCOPES)[number];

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

const parsers = {
  scope: parseAsStringLiteral(EVALUATION_SCOPES),
  chip: parseAsString,
  task: parseAsString,
  page: parseAsInteger,
};

/**
 * The listed scope, the chip and task filters, and the page of the AI Evaluations page, kept in
 * the URL so reload, Back and a shared link restore them. Each change adds a history entry, and
 * changing the scope or a filter returns to the first page.
 */
export function useEvaluationRunsUrlState(): UseEvaluationRunsUrlStateResult {
  const [state, setState] = useQueryStates(parsers, { history: "push" });

  const setScope = useCallback(
    (scope: EvaluationScope) => {
      void setState({ scope: scope === "tasks" ? null : scope, page: null });
    },
    [setState],
  );

  const setChipId = useCallback(
    (chipId: string) => {
      void setState({ chip: chipId || null, page: null });
    },
    [setState],
  );

  const setTaskName = useCallback(
    (taskName: string) => {
      void setState({ task: taskName || null, page: null });
    },
    [setState],
  );

  const setPage = useCallback(
    (page: number, options: { replace?: boolean } = {}) => {
      void setState(
        { page: page > 1 ? Math.floor(page) : null },
        options.replace ? { history: "replace" } : undefined,
      );
    },
    [setState],
  );

  const rawPage = state.page;
  return {
    scope: state.scope ?? "tasks",
    chipId: state.chip ?? "",
    taskName: state.task ?? "",
    page: rawPage !== null && Number.isFinite(rawPage) && rawPage >= 1 ? rawPage : 1,
    setScope,
    setChipId,
    setTaskName,
    setPage,
  };
}
