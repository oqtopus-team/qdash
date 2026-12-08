import { createFileRoute } from "@tanstack/react-router";

import { EvaluationRunDetailPageContent } from "@/components/features/evaluations/EvaluationRunDetailPageContent";

export const Route = createFileRoute("/_auth/evaluations/$runId")({
  component: EvaluationRunPage,
});

function EvaluationRunPage() {
  const params = Route.useParams();
  return <EvaluationRunDetailPageContent runId={params.runId} />;
}
