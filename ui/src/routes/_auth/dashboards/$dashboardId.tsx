import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { DashboardPageContent } from "@/components/features/dashboards/DashboardPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/dashboards/$dashboardId")({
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
