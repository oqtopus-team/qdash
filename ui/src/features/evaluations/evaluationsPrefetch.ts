import { getListChipsQueryOptions } from "@/client/chip/chip";
import {
  getGetEvaluationRunQueryOptions,
  getListEvaluationRunsQueryOptions,
  getListExecutionTriagesQueryOptions,
} from "@/client/evaluation/evaluation";
import { evaluationRunsSearchSchema } from "@/hooks/url-state";
import { prefetchDefaultBackendTasks, type PagePrefetchRequest } from "@/lib/router/prefetch";
import type { ListEvaluationRunsParams, ListExecutionTriagesParams } from "@/schemas";

import { runsPageParams } from "./evaluationRunsPaging";

/*
 * The list requests of the AI Evaluations page, shared by the page and its route loader so the
 * prefetch asks for exactly the keys the page reads. This module stays free of components: the
 * route loader imports it into the route's entry chunk.
 */

/** One page of the task evaluation runs, filtered by chip and task; an empty filter is left out. */
export function evaluationRunsListParams(
  chipId: string,
  taskName: string,
  page: number,
): ListEvaluationRunsParams {
  return { chip_id: chipId || undefined, task: taskName || undefined, ...runsPageParams(page) };
}

/** One page of the AI diagnoses of executions, filtered by chip; an empty chip is left out. */
export function executionTriagesListParams(
  chipId: string,
  page: number,
): ListExecutionTriagesParams {
  return { chip_id: chipId || undefined, ...runsPageParams(page) };
}

/**
 * The first queries of the AI Evaluations page: the chip list and task catalog of its filters,
 * and the page of the list its URL selects, task evaluation runs or execution diagnoses.
 */
export function prefetchEvaluationRunsPage({
  queryClient,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  const search = evaluationRunsSearchSchema.parse(Object.fromEntries(searchParams));
  const chipId = search.chip ?? "";
  return Promise.all([
    queryClient.prefetchQuery(getListChipsQueryOptions()),
    prefetchDefaultBackendTasks(queryClient),
    search.scope === "tasks"
      ? queryClient.prefetchQuery(
          getListEvaluationRunsQueryOptions(
            evaluationRunsListParams(chipId, search.task ?? "", search.page),
          ),
        )
      : queryClient.prefetchQuery(
          getListExecutionTriagesQueryOptions(executionTriagesListParams(chipId, search.page)),
        ),
  ]);
}

/** The evaluation run a detail page shows; its polling starts once the page mounts. */
export function prefetchEvaluationRunDetailPage(
  { queryClient }: PagePrefetchRequest,
  runId: string,
): Promise<void> {
  return queryClient.prefetchQuery(getGetEvaluationRunQueryOptions(runId));
}
