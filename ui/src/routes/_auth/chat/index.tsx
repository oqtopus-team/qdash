import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";
import { AgentChatPage } from "@/components/features/chat/AgentChatPage";
import { ChatPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

export const Route = createFileRoute("/_auth/chat/")({
  component: ChatPage,
});

// Sessions come from AgentChatSessionProvider in AppLayout, shared with the
// in-app sidebar and floating window.
function ChatPage() {
  return (
    <Suspense fallback={<ChatPageSkeleton />}>
      <AgentChatPage />
    </Suspense>
  );
}
