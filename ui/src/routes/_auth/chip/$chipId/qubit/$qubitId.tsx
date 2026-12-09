import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { QubitDetailPageContent } from "@/features/qubit/QubitDetailPageContent";
import { QubitDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { QUBIT_DETAIL_SEARCH_DEFAULTS, qubitDetailSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/chip/$chipId/qubit/$qubitId")({
  validateSearch: qubitDetailSearchSchema,
  search: { middlewares: [stripSearchParams(QUBIT_DETAIL_SEARCH_DEFAULTS)] },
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
