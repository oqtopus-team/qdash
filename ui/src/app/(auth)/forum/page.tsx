"use client";

import { Suspense } from "react";

import { ForumPageContent } from "@/components/features/forum/ForumPageContent";
import { ForumPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export default function ForumPage() {
  return (
    <Suspense fallback={<ForumPageSkeleton />}>
      <ForumPageContent />
    </Suspense>
  );
}
