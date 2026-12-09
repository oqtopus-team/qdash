import { createFileRoute } from "@tanstack/react-router";

import { AgentSessionPageContent } from "@/components/features/agent-session/AgentSessionPageContent";

export const Route = createFileRoute("/_auth/agent-sessions/$sessionId/")({
  component: AgentSessionPage,
});

function AgentSessionPage() {
  const params = Route.useParams();
  return <AgentSessionPageContent sessionId={params.sessionId} />;
}
