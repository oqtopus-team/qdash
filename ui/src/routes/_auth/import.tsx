import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ImportPageContent } from "@/components/features/import/ImportPageContent";
import { ImportPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/import")({
  component: ImportPage,
});

function ImportPage() {
  return (
    <Suspense fallback={<ImportPageSkeleton />}>
      <ImportPageContent />
    </Suspense>
  );
}
