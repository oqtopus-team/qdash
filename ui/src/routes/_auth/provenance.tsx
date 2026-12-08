import { createFileRoute } from "@tanstack/react-router";

import { movedTo } from "@/lib/router/movedTo";

/** Provenance is shown on task results, metric history and executions; the page is gone. */
export const Route = createFileRoute("/_auth/provenance")({
  beforeLoad: movedTo("/analysis"),
});
