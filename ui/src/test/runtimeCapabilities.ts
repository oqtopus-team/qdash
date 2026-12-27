import type { FeatureState } from "@/contexts/RuntimeCapabilitiesContext";
import type { RuntimeCapabilities } from "@/schemas";

const unavailable = new Map<keyof RuntimeCapabilities, string>();

/** Makes a feature unavailable for the reason given, until `resetFeatures`. */
export function setFeatureUnavailable(feature: keyof RuntimeCapabilities, reason: string) {
  unavailable.set(feature, reason);
}

export function resetFeatures() {
  unavailable.clear();
}

/**
 * Stand-ins for `@/contexts/RuntimeCapabilitiesContext`, for tests that mock that module to
 * render a component on a server without a feature.
 */
export const runtimeCapabilitiesMocks = {
  useFeatureAvailability: (feature: keyof RuntimeCapabilities): FeatureState => {
    const reason = unavailable.get(feature);
    return reason === undefined ? { available: true, reason: null } : { available: false, reason };
  },
};
