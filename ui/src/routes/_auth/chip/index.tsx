import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { ChipPageContent } from "@/features/chip/ChipPageContent";
import { ChipPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchChipPage } from "@/features/chip/chipPrefetch";
import { CHIP_SEARCH_DEFAULTS, chipSearchSchema } from "@/hooks/url-state";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/chip/")({
  validateSearch: chipSearchSchema,
  search: { middlewares: [stripSearchParams(CHIP_SEARCH_DEFAULTS)] },
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) => startPagePrefetch(context.queryClient, deps, prefetchChipPage),
  component: ChipPage,
});

function ChipPage() {
  return (
    <Suspense fallback={<ChipPageSkeleton />}>
      <ChipPageContent />
    </Suspense>
  );
}
