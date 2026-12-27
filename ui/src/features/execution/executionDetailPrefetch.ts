import { scopedExecutionDetailQueryOptions } from "@/lib/browse/queryOptions";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/** The execution an execution detail page shows; its polling starts once the page mounts. */
export function prefetchExecutionDetailPage(
  { queryClient, projectId }: PagePrefetchRequest,
  executionId: string,
): Promise<void> {
  return queryClient.prefetchQuery(scopedExecutionDetailQueryOptions(projectId, executionId));
}
