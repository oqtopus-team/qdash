import { createFileRoute } from "@tanstack/react-router";

import { NewFlowPageContent } from "@/components/features/workflow/NewFlowPageContent";

export const Route = createFileRoute("/_auth/workflow/new")({
  component: NewFlowPage,
});

function NewFlowPage() {
  return <NewFlowPageContent />;
}
