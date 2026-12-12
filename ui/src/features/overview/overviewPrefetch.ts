import { getListCooldownsQueryOptions } from "@/client/cooldown/cooldown";
import { prefetchMetricsPage } from "@/features/metrics/metricsPrefetch";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The first queries of the Overview page: those of the Metrics page, which reads the same chip
 * list, configuration and chip, plus the cooldowns of the chip the URL names.
 */
export function prefetchOverviewPage(request: PagePrefetchRequest): Promise<unknown> {
  const chipId = request.searchParams.get("chip");
  return Promise.all([
    prefetchMetricsPage(request),
    chipId
      ? request.queryClient.prefetchQuery(
          getListCooldownsQueryOptions({ chip_id: chipId }, { query: { staleTime: 30_000 } }),
        )
      : undefined,
  ]);
}
