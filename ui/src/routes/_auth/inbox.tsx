import { createFileRoute } from "@tanstack/react-router";

import { NotificationsPageContent } from "@/components/features/inbox/NotificationsPageContent";

export const Route = createFileRoute("/_auth/inbox")({
  component: InboxPage,
});

function InboxPage() {
  return <NotificationsPageContent />;
}
