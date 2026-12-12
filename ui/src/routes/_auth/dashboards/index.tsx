import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { DashboardListPageContent } from "@/features/dashboards/DashboardListPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchDashboardListPage } from "@/features/dashboards/dashboardsPrefetch";
import {
  DASHBOARD_LIST_SEARCH_DEFAULTS,
  dashboardListSearchSchema,
} from "@/hooks/url-state/useDashboardListUrlState";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/dashboards/")({
  validateSearch: dashboardListSearchSchema,
  search: { middlewares: [stripSearchParams(DASHBOARD_LIST_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDepsOn("tab"),
  loader: ({ context, deps }) =>
    startPagePrefetch(context.queryClient, deps, prefetchDashboardListPage),
  component: DashboardsPage,
});

function DashboardsPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <DashboardListPageContent />
    </Suspense>
  );
}
