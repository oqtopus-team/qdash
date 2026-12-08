import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ChipPageContent } from "@/components/features/chip/ChipPageContent";
import { ChipPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/chip/")({
  component: ChipPage,
});

function ChipPage() {
  return (
    <Suspense fallback={<ChipPageSkeleton />}>
      <ChipPageContent />
    </Suspense>
  );
}
