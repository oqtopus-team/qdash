import { createFileRoute } from "@tanstack/react-router";
import { Suspense } from "react";

import { CalibrationSessionListPageContent } from "@/features/calibration-session/CalibrationSessionListPageContent";

export const Route = createFileRoute("/_auth/calibration-sessions/")({
  component: CalibrationSessionsPage,
});

function CalibrationSessionsPage() {
  return (
    <Suspense fallback={null}>
      <CalibrationSessionListPageContent />
    </Suspense>
  );
}
