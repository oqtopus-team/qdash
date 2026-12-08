import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { ForumDetailPage } from "@/components/features/forum/ForumDetailPage";
import { PageContainer } from "@/components/ui/PageContainer";
import { ForumDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/forum/$postId")({
  component: ForumDetailPageRoute,
});

function ForumDetailPageRoute() {
  const params = Route.useParams();

  return (
    <Suspense fallback={<ForumDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <ForumDetailPage postId={params.postId} />
      </PageContainer>
    </Suspense>
  );
}
