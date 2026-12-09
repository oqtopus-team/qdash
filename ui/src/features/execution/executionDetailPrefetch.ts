import { getGetExecutionQueryOptions } from "@/client/execution/execution";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/** The execution an execution detail page shows; its polling starts once the page mounts. */
export function prefetchExecutionDetailPage(
  { queryClient }: PagePrefetchRequest,
  executionId: string,
): Promise<void> {
  return queryClient.prefetchQuery(getGetExecutionQueryOptions(executionId));
}
