import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { ForumNewPage } from "@/components/features/forum/ForumNewPage";
import { PageContainer } from "@/components/ui/PageContainer";
import { ForumNewPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/forum/new")({
  component: ForumNewPageRoute,
});

function ForumNewPageRoute() {
  return (
    <Suspense fallback={<ForumNewPageSkeleton />}>
      <PageContainer maxWidth>
        <ForumNewPage />
      </PageContainer>
    </Suspense>
  );
}
