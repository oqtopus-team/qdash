import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { DashboardListPageContent } from "@/features/dashboards/DashboardListPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import {
  DASHBOARD_LIST_SEARCH_DEFAULTS,
  dashboardListSearchSchema,
} from "@/hooks/url-state/useDashboardListUrlState";

export const Route = createFileRoute("/_auth/dashboards/")({
  validateSearch: dashboardListSearchSchema,
  search: { middlewares: [stripSearchParams(DASHBOARD_LIST_SEARCH_DEFAULTS)] },
  component: DashboardsPage,
});

function DashboardsPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <DashboardListPageContent />
    </Suspense>
  );
}
