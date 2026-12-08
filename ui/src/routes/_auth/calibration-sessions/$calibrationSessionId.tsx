import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { CalibrationSessionPageContent } from "@/components/features/calibration-session/CalibrationSessionPageContent";

export const Route = createFileRoute("/_auth/calibration-sessions/$calibrationSessionId")({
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
