import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { DashboardPageContent } from "@/components/features/dashboards/DashboardPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/dashboards/new")({
  component: NewDashboardPage,
});

function NewDashboardPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <DashboardPageContent dashboardId={null} />
    </Suspense>
  );
}
