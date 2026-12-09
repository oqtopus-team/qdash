import { createFileRoute } from "@tanstack/react-router";

import { WorkflowPageContent } from "@/components/features/workflow/WorkflowPageContent";

export const Route = createFileRoute("/_auth/workflow/")({
  component: FlowListPage,
});

function FlowListPage() {
  return <WorkflowPageContent />;
}
