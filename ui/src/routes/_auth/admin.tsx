import { createFileRoute } from "@tanstack/react-router";

import { AdminPageContent } from "@/components/features/admin/AdminPageContent";

export const Route = createFileRoute("/_auth/admin")({
  component: AdminPage,
});

function AdminPage() {
  return <AdminPageContent />;
}
