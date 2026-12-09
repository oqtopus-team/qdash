import { createFileRoute } from "@tanstack/react-router";

import { SharedChatPageContent } from "@/components/features/chat/SharedChatPageContent";

export const Route = createFileRoute("/_auth/chat/shared/$shareId")({
  component: SharedChatPage,
});

function SharedChatPage() {
  const params = Route.useParams();
  return <SharedChatPageContent shareId={params.shareId} />;
}
