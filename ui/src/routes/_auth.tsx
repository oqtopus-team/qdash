import { createFileRoute } from "@tanstack/react-router";

import { requireSession } from "@/lib/auth/routeGuards";

/** Every page under this layout needs a session; it renders its pages as they are. */
export const Route = createFileRoute("/_auth")({
  beforeLoad: requireSession,
});
