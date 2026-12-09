import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { QubitDetailPageContent } from "@/features/qubit/QubitDetailPageContent";
import { QubitDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchQubitDetailPage } from "@/features/qubit/qubitDetailPrefetch";
import { QUBIT_DETAIL_SEARCH_DEFAULTS, qubitDetailSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/chip/$chipId/qubit/$qubitId")({
  validateSearch: qubitDetailSearchSchema,
  search: { middlewares: [stripSearchParams(QUBIT_DETAIL_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDepsOn(),
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchQubitDetailPage(request, params.chipId),
    ),
  component: QubitDetailPage,
});

function QubitDetailPage() {
  const { chipId, qubitId } = Route.useParams();
  return (
    <Suspense fallback={<QubitDetailPageSkeleton />}>
      <QubitDetailPageContent chipId={chipId} qubitId={qubitId} />
    </Suspense>
  );
}
