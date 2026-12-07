"use client";

import { Suspense } from "react";

import { ForumNewPage } from "@/components/features/forum/ForumNewPage";
import { PageContainer } from "@/components/ui/PageContainer";
import { ForumNewPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function ForumNewPageRoute() {
  return (
    <Suspense fallback={<ForumNewPageSkeleton />}>
      <PageContainer maxWidth>
        <ForumNewPage />
      </PageContainer>
    </Suspense>
  );
}
