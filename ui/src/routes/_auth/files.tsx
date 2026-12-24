import { createFileRoute } from "@tanstack/react-router";

import { movedTo } from "@/lib/router/movedTo";

/** The Files editor was renamed Config in 2026-10. */
export const Route = createFileRoute("/_auth/files")({
  beforeLoad: movedTo("/config"),
});
