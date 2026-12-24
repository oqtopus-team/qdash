import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

/** The evaluation compare URL has no default values to leave out. */
export const EVALUATION_COMPARE_SEARCH_DEFAULTS = {} as const;

/** `?a=` and `?b=` name the two evaluation runs side by side; either may be missing. */
export const evaluationCompareSearchSchema = z.object({
  a: z.string().optional().catch(undefined),
  b: z.string().optional().catch(undefined),
});

type EvaluationCompareSearch = z.output<typeof evaluationCompareSearchSchema>;

interface UseEvaluationCompareUrlStateResult {
  runA: string | null;
  runB: string | null;
  setRunA: (runId: string) => void;
  setRunB: (runId: string) => void;
  /** Shows run B on the left and run A on the right. */
  swap: () => void;
}

const compareRoute = getRouteApi("/_auth/evaluations/compare");

/**
 * The two runs of the evaluation compare page, kept in the URL so reload and a shared link
 * restore them. Each change replaces the current history entry, as it did under `nuqs`.
 */
export function useEvaluationCompareUrlState(): UseEvaluationCompareUrlStateResult {
  const { a, b } = compareRoute.useSearch();
  const navigate = compareRoute.useNavigate();

  const update = useCallback(
    (changes: EvaluationCompareSearch) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const setRunA = useCallback((runId: string) => update({ a: runId || undefined }), [update]);
  const setRunB = useCallback((runId: string) => update({ b: runId || undefined }), [update]);
  const swap = useCallback(() => update({ a: b, b: a }), [update, a, b]);

  return { runA: a ?? null, runB: b ?? null, setRunA, setRunB, swap };
}
