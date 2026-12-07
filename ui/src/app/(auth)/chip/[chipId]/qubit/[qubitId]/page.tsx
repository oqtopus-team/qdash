"use client";

import { Suspense } from "react";

import { QubitDetailPageContent } from "@/components/features/qubit/QubitDetailPageContent";
import { QubitDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function QubitDetailPage() {
  return (
    <Suspense fallback={<QubitDetailPageSkeleton />}>
      <QubitDetailPageContent />
    </Suspense>
  );
}
