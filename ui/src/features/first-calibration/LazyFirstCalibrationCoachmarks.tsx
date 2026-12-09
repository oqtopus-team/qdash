"use client";

import { lazyComponent } from "@/lib/lazyComponent";

import { useFirstCalibrationJourney } from "./useFirstCalibrationJourney";

// driver.js and its stylesheet load only for a user with an active journey, not on every route.
const FirstCalibrationCoachmarks = lazyComponent(async () => ({
  default: (await import("./FirstCalibrationCoachmarks")).FirstCalibrationCoachmarks,
}));

/** The first calibration coachmarks, fetched and mounted only while a journey is active. */
export function LazyFirstCalibrationCoachmarks() {
  const journey = useFirstCalibrationJourney();
  if (journey.state?.status !== "active") return null;
  return <FirstCalibrationCoachmarks />;
}
