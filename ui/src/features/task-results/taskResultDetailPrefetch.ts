import { scopedTaskResultDetailQueryOptions } from "@/lib/browse/queryOptions";
import { prefetchDefaultBackendTasks, type PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The task result a detail page shows and the task catalog it reads the input parameters from;
 * the result's polling starts once the page mounts.
 */
export function prefetchTaskResultDetailPage(
  { queryClient, projectId }: PagePrefetchRequest,
  taskId: string,
): Promise<unknown> {
  return Promise.all([
    queryClient.prefetchQuery(scopedTaskResultDetailQueryOptions(projectId, taskId)),
    prefetchDefaultBackendTasks(queryClient),
  ]);
}
