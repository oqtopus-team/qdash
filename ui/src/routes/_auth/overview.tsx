import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { OverviewPageContent } from "@/components/features/overview/OverviewPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/overview")({
  component: OverviewPage,
});

function OverviewPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <OverviewPageContent />
    </Suspense>
  );
}
