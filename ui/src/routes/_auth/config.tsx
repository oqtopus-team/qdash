import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { FilesPageContent } from "@/components/features/config/FilesPageContent";
import { EditorPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { CONFIG_WORKSPACE } from "@/lib/fileWorkspace";

export const Route = createFileRoute("/_auth/config")({
  component: ConfigEditorPage,
});

function ConfigEditorPage() {
  return (
    <Suspense fallback={<EditorPageSkeleton />}>
      <FilesPageContent workspace={CONFIG_WORKSPACE} />
    </Suspense>
  );
}
