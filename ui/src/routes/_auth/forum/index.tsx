import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ForumPageContent } from "@/components/features/forum/ForumPageContent";
import { ForumPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/forum/")({
  component: ForumPage,
});

function ForumPage() {
  return (
    <Suspense fallback={<ForumPageSkeleton />}>
      <ForumPageContent />
    </Suspense>
  );
}
