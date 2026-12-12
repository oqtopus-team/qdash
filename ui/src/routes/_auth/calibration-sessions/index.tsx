import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { CalibrationSessionListPageContent } from "@/features/calibration-session/CalibrationSessionListPageContent";
import {
  SESSION_LIST_SEARCH_DEFAULTS,
  sessionListSearchSchema,
} from "@/hooks/url-state/useCalibrationSessionListUrlState";

export const Route = createFileRoute("/_auth/calibration-sessions/")({
  validateSearch: sessionListSearchSchema,
  search: { middlewares: [stripSearchParams(SESSION_LIST_SEARCH_DEFAULTS)] },
  component: CalibrationSessionsPage,
});

function CalibrationSessionsPage() {
  return (
    <Suspense fallback={null}>
      <CalibrationSessionListPageContent />
    </Suspense>
  );
}
