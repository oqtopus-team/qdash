import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Suspense } from "react";

import { CalibrationSessionPageContent } from "@/features/calibration-session/CalibrationSessionPageContent";
import {
  SESSION_RETURN_SEARCH_DEFAULTS,
  sessionReturnSearchSchema,
} from "@/hooks/url-state/useSessionReturnUrlState";

export const Route = createFileRoute("/_auth/calibration-sessions/$calibrationSessionId")({
  validateSearch: sessionReturnSearchSchema,
  search: { middlewares: [stripSearchParams(SESSION_RETURN_SEARCH_DEFAULTS)] },
  component: CalibrationSessionPage,
});

function CalibrationSessionPage() {
  const params = Route.useParams();
  return (
    <Suspense fallback={null}>
      <CalibrationSessionPageContent calibrationSessionId={params.calibrationSessionId} />
    </Suspense>
  );
}
