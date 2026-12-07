"use client";

import { Suspense } from "react";

import { AnalysisPageContent } from "@/components/features/analysis/AnalysisPageContent";
import { AnalysisPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function AnalyzePage() {
  return (
    <Suspense fallback={<AnalysisPageSkeleton />}>
      <AnalysisPageContent />
    </Suspense>
  );
}
