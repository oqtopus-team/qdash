import { createFileRoute } from "@tanstack/react-router";

import { AgentSessionGraphPageContent } from "@/components/features/execution/AgentSessionGraphPageContent";

export const Route = createFileRoute("/_auth/execution/$chipId/sessions/$sessionId")({
  component: AgentSessionGraphPage,
});

function AgentSessionGraphPage() {
  const { chipId, sessionId } = Route.useParams();
  return <AgentSessionGraphPageContent chipId={chipId} sessionId={sessionId} />;
}
