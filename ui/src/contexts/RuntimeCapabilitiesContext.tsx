import { createContext, useContext, type ReactNode } from "react";

import { useGetConfigAll } from "@/client/config/config";
import { useAuth } from "@/contexts/AuthContext";
import type { RuntimeCapabilities } from "@/schemas";

/** An optional feature's state; the reason is there exactly when it cannot be used. */
export type FeatureState = { available: true; reason: null } | { available: false; reason: string };

const AVAILABLE: FeatureState = { available: true, reason: null };
const DEFAULT_REASON = "This feature is not available on this server.";

/** The browser's cache lifetime of `/config/all`; the answer changes only on a restart. */
const STALE_TIME_MS = 5 * 60 * 1000;

const RuntimeCapabilitiesContext = createContext<RuntimeCapabilities | null>(null);

/** Reads which optional features the server has, once the user is signed in. */
export function RuntimeCapabilitiesProvider({ children }: { children: ReactNode }) {
  const { accessToken } = useAuth();
  const { data } = useGetConfigAll({
    query: { enabled: accessToken !== null, staleTime: STALE_TIME_MS },
  });
  return (
    <RuntimeCapabilitiesContext.Provider value={data?.data.capabilities ?? null}>
      {children}
    </RuntimeCapabilitiesContext.Provider>
  );
}

/**
 * Whether the server has an optional feature. A feature counts as available until the server
 * says otherwise: while the answer loads, when it fails, and outside the provider.
 */
export function useFeatureAvailability(feature: keyof RuntimeCapabilities): FeatureState {
  const state = useContext(RuntimeCapabilitiesContext)?.[feature];
  if (!state || state.available) return AVAILABLE;
  return { available: false, reason: state.reason || DEFAULT_REASON };
}
