import {
  scopedExecutionDetailQueryOptions,
  scopedExecutionGraphQueryOptions,
} from "@/lib/browse/queryOptions";
import type { GetExecutionGraphParams, GetExecutionParams } from "@/schemas";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The page reads the execution without its task results or its run's, which can be thousands of
 * documents: the graph counts its own tasks, and the calibration session's run those of the rest.
 */
export const EXECUTION_METADATA_PARAMS = {
  include_tasks: false,
  include_run_progress: false,
} as const satisfies GetExecutionParams;

/** The page only counts and samples the targets of each graph node. */
export const EXECUTION_GRAPH_PARAMS = {
  include_qids: false,
} as const satisfies GetExecutionGraphParams;

/** The execution and graph a detail page shows; their polling starts once the page mounts. */
export async function prefetchExecutionDetailPage(
  { queryClient, projectId }: PagePrefetchRequest,
  executionId: string,
): Promise<void> {
  await Promise.all([
    queryClient.prefetchQuery(
      scopedExecutionDetailQueryOptions(projectId, executionId, EXECUTION_METADATA_PARAMS),
    ),
    queryClient.prefetchQuery(
      scopedExecutionGraphQueryOptions(projectId, executionId, EXECUTION_GRAPH_PARAMS),
    ),
  ]);
}
