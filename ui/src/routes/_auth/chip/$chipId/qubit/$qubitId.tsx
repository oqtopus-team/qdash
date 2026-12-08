import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { QubitDetailPageContent } from "@/components/features/qubit/QubitDetailPageContent";
import { QubitDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/chip/$chipId/qubit/$qubitId")({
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
