import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { AdminPageContent } from "@/features/admin/AdminPageContent";
import { ADMIN_SEARCH_DEFAULTS, adminSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/admin")({
  validateSearch: adminSearchSchema,
  search: { middlewares: [stripSearchParams(ADMIN_SEARCH_DEFAULTS)] },
  component: AdminPage,
});

function AdminPage() {
  return <AdminPageContent />;
}
