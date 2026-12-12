import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { NotificationsPageContent } from "@/features/inbox/NotificationsPageContent";
import { INBOX_SEARCH_DEFAULTS, inboxSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/inbox")({
  validateSearch: inboxSearchSchema,
  search: { middlewares: [stripSearchParams(INBOX_SEARCH_DEFAULTS)] },
  component: InboxPage,
});

function InboxPage() {
  return <NotificationsPageContent />;
}
