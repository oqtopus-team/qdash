import { createFileRoute } from "@tanstack/react-router";

import { AgentInterventionPageContent } from "@/components/features/agent-session/AgentInterventionPageContent";

export const Route = createFileRoute(
  "/_auth/agent-sessions/$sessionId/interventions/$interventionId",
)({
  component: AgentInterventionPage,
});

function AgentInterventionPage() {
  const params = Route.useParams();
  return (
    <AgentInterventionPageContent
      sessionId={params.sessionId}
      interventionId={params.interventionId}
    />
  );
}
