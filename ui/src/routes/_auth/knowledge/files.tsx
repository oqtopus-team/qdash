import { createFileRoute } from "@tanstack/react-router";

import { movedTo } from "@/lib/router/movedTo";

/** The knowledge file editor was removed: Knowledge is read-only. */
export const Route = createFileRoute("/_auth/knowledge/files")({
  beforeLoad: movedTo("/knowledge"),
});
