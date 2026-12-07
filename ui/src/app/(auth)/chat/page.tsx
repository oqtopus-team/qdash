"use client";

import { Suspense } from "react";
import { AgentChatPage } from "@/components/features/chat/AgentChatPage";
import { ChatPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";

// Sessions come from AgentChatSessionProvider in AppLayout, shared with the
// in-app sidebar and floating window.
export default function ChatPage() {
  return (
    <Suspense fallback={<ChatPageSkeleton />}>
      <AgentChatPage />
    </Suspense>
  );
}
