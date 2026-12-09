import { createFileRoute } from "@tanstack/react-router";

import { ExecutionDiagnosisDetailPageContent } from "@/components/features/evaluations/ExecutionDiagnosisDetailPageContent";

export const Route = createFileRoute("/_auth/evaluations/executions/$evaluationId")({
  component: ExecutionDiagnosisPage,
});

function ExecutionDiagnosisPage() {
  const params = Route.useParams();
  return <ExecutionDiagnosisDetailPageContent evaluationId={params.evaluationId} />;
}
