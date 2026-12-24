import { createFileRoute } from "@tanstack/react-router";

import { WorkflowPageContent } from "@/features/workflow/WorkflowPageContent";
import { prefetchWorkflowListPage } from "@/features/workflow/workflowQueries";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/workflow/")({
  loaderDeps: prefetchLoaderDepsOn(),
  loader: ({ context, deps }) =>
    startPagePrefetch(context.queryClient, deps, prefetchWorkflowListPage),
  component: FlowListPage,
});

function FlowListPage() {
  return <WorkflowPageContent />;
}
