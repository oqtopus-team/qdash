import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { MetricsPageContent } from "@/components/features/metrics/MetricsPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/metrics")({
  component: MetricsPage,
});

function MetricsPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <MetricsPageContent />
    </Suspense>
  );
}
