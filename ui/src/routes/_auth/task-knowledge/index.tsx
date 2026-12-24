import { createFileRoute } from "@tanstack/react-router";

import { movedTo } from "@/lib/router/movedTo";

/** Task Knowledge was renamed Knowledge in 2026-10. */
export const Route = createFileRoute("/_auth/task-knowledge/")({
  beforeLoad: movedTo("/knowledge"),
});
