"use client";

import dynamic from "next/dynamic";
import { Suspense } from "react";

import { useFirstCalibrationJourney } from "./useFirstCalibrationJourney";

// driver.js and its stylesheet load only for a user with an active journey, not on every route.
const FirstCalibrationCoachmarks = dynamic(
  () => import("./FirstCalibrationCoachmarks").then((m) => m.FirstCalibrationCoachmarks),
  { ssr: false },
);

/** The first calibration coachmarks, fetched and mounted only while a journey is active. */
export function LazyFirstCalibrationCoachmarks() {
  const journey = useFirstCalibrationJourney();
  if (journey.state?.status !== "active") return null;
  return (
    <Suspense fallback={null}>
      <FirstCalibrationCoachmarks />
    </Suspense>
  );
}
