import { createFileRoute } from "@tanstack/react-router";

import { EvaluationRunsPageContent } from "@/components/features/evaluations/EvaluationRunsPageContent";

export const Route = createFileRoute("/_auth/evaluations/")({
  component: EvaluationsPage,
});

function EvaluationsPage() {
  return <EvaluationRunsPageContent />;
}
