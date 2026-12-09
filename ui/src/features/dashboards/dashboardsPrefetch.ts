import { getGetChipQueryOptions, getListChipsQueryOptions } from "@/client/chip/chip";
import {
  getGetDashboardQueryOptions,
  getListDashboardsQueryOptions,
} from "@/client/dashboard/dashboard";
import { getListMetricScriptsQueryOptions } from "@/client/metric-script/metric-script";
import { dashboardListSearchSchema } from "@/hooks/url-state/useDashboardListUrlState";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";
import { sortChipsByDefaultPriority } from "@/lib/utils/chips";

/** The Dashboards page's list, and the metric scripts when the URL opens their tab. */
export function prefetchDashboardListPage({
  queryClient,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  const { tab } = dashboardListSearchSchema.parse(Object.fromEntries(searchParams));
  return Promise.all([
    queryClient.prefetchQuery(getListDashboardsQueryOptions()),
    tab === "scripts" ? queryClient.prefetchQuery(getListMetricScriptsQueryOptions()) : undefined,
  ]);
}

/**
 * The first queries of a dashboard page: the dashboard, the chip list, and the chip the page
 * shows, picked as the page picks it (the URL's chip, else the dashboard's, else the default
 * chip). Like the Chip page, it asks for that chip only once the project's chip list holds it.
 */
export async function prefetchDashboardPage(
  { queryClient, searchParams }: PagePrefetchRequest,
  dashboardId: string,
): Promise<unknown> {
  const [dashboard, chips] = await Promise.all([
    queryClient.fetchQuery(getGetDashboardQueryOptions(dashboardId)),
    queryClient.fetchQuery(getListChipsQueryOptions()),
  ]);
  const chipId =
    searchParams.get("chip") ||
    dashboard.data.chip_id ||
    sortChipsByDefaultPriority(chips.data.chips)[0]?.chip_id;
  if (!chipId || !chips.data.chips.some((chip) => chip.chip_id === chipId)) return;
  return queryClient.prefetchQuery(getGetChipQueryOptions(chipId));
}
