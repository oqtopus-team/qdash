import { Outlet, createFileRoute } from "@tanstack/react-router";

import { redirectSignedInUser } from "@/lib/auth/routeGuards";

/**
 * Pages for signed-out visitors, rendered bare: no app chrome and no chat providers. A
 * signed-in user is sent on to the app.
 */
export const Route = createFileRoute("/_public")({
  beforeLoad: redirectSignedInUser,
  component: PublicLayout,
});

function PublicLayout() {
  return <Outlet />;
}
