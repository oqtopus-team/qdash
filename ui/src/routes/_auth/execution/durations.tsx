import { createFileRoute } from "@tanstack/react-router";

import { movedTo } from "@/lib/router/movedTo";

/** The task duration breakdown was folded into the Execution page's activity chart. */
export const Route = createFileRoute("/_auth/execution/durations")({
  beforeLoad: movedTo("/execution"),
});
