import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";
import { DashboardPageContent } from "@/features/dashboards/DashboardPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import {
  DASHBOARD_SEARCH_DEFAULTS,
  dashboardSearchSchema,
} from "@/hooks/url-state/useDashboardUrlState";

export const Route = createFileRoute("/_auth/dashboards/$dashboardId")({
  validateSearch: dashboardSearchSchema,
  search: { middlewares: [stripSearchParams(DASHBOARD_SEARCH_DEFAULTS)] },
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
