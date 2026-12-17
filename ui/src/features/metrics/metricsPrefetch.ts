import { getGetChipQueryOptions, getListChipsQueryOptions } from "@/client/chip/chip";
import { prefetchMetricsConfig } from "@/hooks/useMetricsConfig";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The first queries of the Metrics page: the chip list, the metrics configuration, and the chip
 * the URL names. The chip's metrics wait for the page, whose time range starts from the clock.
 */
export function prefetchMetricsPage({
  queryClient,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  const chipId = searchParams.get("chip");
  return Promise.all([
    queryClient.prefetchQuery(getListChipsQueryOptions()),
    prefetchMetricsConfig(queryClient),
    chipId ? queryClient.prefetchQuery(getGetChipQueryOptions(chipId)) : undefined,
  ]);
}
