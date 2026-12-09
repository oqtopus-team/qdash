import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { OverviewPageContent } from "@/features/overview/OverviewPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchOverviewPage } from "@/features/overview/overviewPrefetch";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/overview")({
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) => startPagePrefetch(context.queryClient, deps, prefetchOverviewPage),
  component: OverviewPage,
});

function OverviewPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <OverviewPageContent />
    </Suspense>
  );
}
