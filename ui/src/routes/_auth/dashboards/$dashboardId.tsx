import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";
import { DashboardPageContent } from "@/features/dashboards/DashboardPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchDashboardPage } from "@/features/dashboards/dashboardsPrefetch";
import {
  DASHBOARD_SEARCH_DEFAULTS,
  dashboardSearchSchema,
} from "@/hooks/url-state/useDashboardUrlState";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/dashboards/$dashboardId")({
  validateSearch: dashboardSearchSchema,
  search: { middlewares: [stripSearchParams(DASHBOARD_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDepsOn("chip"),
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchDashboardPage(request, params.dashboardId),
    ),
  component: DashboardPage,
});

function DashboardPage() {
  const params = Route.useParams();

  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <DashboardPageContent dashboardId={params.dashboardId} />
    </Suspense>
  );
}
