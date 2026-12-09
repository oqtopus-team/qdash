import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { MetricsPageContent } from "@/features/metrics/MetricsPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchMetricsPage } from "@/features/metrics/metricsPrefetch";
import { METRICS_SEARCH_DEFAULTS, metricsSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/metrics")({
  validateSearch: metricsSearchSchema,
  search: { middlewares: [stripSearchParams(METRICS_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) => startPagePrefetch(context.queryClient, deps, prefetchMetricsPage),
  component: MetricsPage,
});

function MetricsPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <MetricsPageContent />
    </Suspense>
  );
}
