"use client";

import { Suspense } from "react";
import { useParams } from "next/navigation";

import { ForumDetailPage } from "@/components/features/forum/ForumDetailPage";
import { PageContainer } from "@/components/ui/PageContainer";
import { ForumDetailPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function ForumDetailPageRoute() {
  const params = useParams<{ postId: string }>();

  return (
    <Suspense fallback={<ForumDetailPageSkeleton />}>
      <PageContainer maxWidth>
        <ForumDetailPage postId={params.postId} />
      </PageContainer>
    </Suspense>
  );
}
