import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { CryoPageContent } from "@/components/features/cryo/CryoPageContent";
import { MetricsPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/cryo")({
  component: CryoPage,
});

function CryoPage() {
  return (
    <Suspense fallback={<MetricsPageSkeleton />}>
      <CryoPageContent />
    </Suspense>
  );
}
