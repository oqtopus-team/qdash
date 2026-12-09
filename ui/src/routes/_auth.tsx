import { Outlet, createFileRoute } from "@tanstack/react-router";

import { AuthenticatedShell } from "@/components/layout/AuthenticatedShell";
import { requireSession } from "@/lib/auth/routeGuards";

/** Every page under this layout needs a session and renders inside the app chrome. */
export const Route = createFileRoute("/_auth")({
  beforeLoad: requireSession,
  component: AuthLayout,
});

function AuthLayout() {
  return (
    <AuthenticatedShell>
      <Outlet />
    </AuthenticatedShell>
  );
}
