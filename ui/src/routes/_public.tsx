import { createFileRoute } from "@tanstack/react-router";

import { redirectSignedInUser } from "@/lib/auth/routeGuards";

/** Pages for signed-out visitors; a signed-in user is sent on to the app. */
export const Route = createFileRoute("/_public")({
  beforeLoad: redirectSignedInUser,
});
