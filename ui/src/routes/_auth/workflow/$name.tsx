import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { WorkflowEditorPageContent } from "@/features/workflow/WorkflowEditorPageContent";
import { WorkflowEditorPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { prefetchWorkflowEditorPage } from "@/features/workflow/workflowQueries";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/workflow/$name")({
  loaderDeps: prefetchLoaderDepsOn("split"),
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchWorkflowEditorPage(request, params.name),
    ),
  component: EditFlowPage,
});

function EditFlowPage() {
  const { name } = Route.useParams();
  return (
    <Suspense fallback={<WorkflowEditorPageSkeleton />}>
      <WorkflowEditorPageContent name={name} />
    </Suspense>
  );
}
