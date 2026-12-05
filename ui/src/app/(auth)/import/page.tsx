"use client";

import { Suspense } from "react";

import { ImportPageContent } from "@/components/features/import/ImportPageContent";
import { ImportPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function ImportPage() {
  return (
    <Suspense fallback={<ImportPageSkeleton />}>
      <ImportPageContent />
    </Suspense>
  );
}
