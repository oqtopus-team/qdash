import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { WorkflowEditorPageContent } from "@/components/features/workflow/WorkflowEditorPageContent";
import { WorkflowEditorPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/workflow/$name")({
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
