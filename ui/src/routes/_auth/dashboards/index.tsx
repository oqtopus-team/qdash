import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { DashboardListPageContent } from "@/components/features/dashboards/DashboardListPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/dashboards/")({
  component: DashboardsPage,
});

function DashboardsPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <DashboardListPageContent />
    </Suspense>
  );
}
