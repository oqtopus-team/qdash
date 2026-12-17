import { getListChipsQueryOptions } from "@/client/chip/chip";
import { prefetchMetricsConfig } from "@/hooks/useMetricsConfig";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The queries the Analysis page waits for before it shows a view: the chip list and the metrics
 * configuration. Each view's data waits for the page, whose time range starts from the clock.
 */
export function prefetchAnalysisPage({ queryClient }: PagePrefetchRequest): Promise<unknown> {
  return Promise.all([
    queryClient.prefetchQuery(getListChipsQueryOptions()),
    prefetchMetricsConfig(queryClient),
  ]);
}
