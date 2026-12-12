import { createContext, useContext } from "react";

import { readRuntimeConfig } from "@/lib/runtimeConfig";
import type { RuntimeConfig } from "@/lib/runtimeConfig";

const RuntimeConfigContext = createContext<RuntimeConfig | null>(null);

export function RuntimeConfigProvider({
  value,
  children,
}: {
  value: RuntimeConfig;
  children: React.ReactNode;
}) {
  return <RuntimeConfigContext.Provider value={value}>{children}</RuntimeConfigContext.Provider>;
}

/**
 * The settings the app read at start-up. Outside a RuntimeConfigProvider (isolated
 * component tests), read them directly.
 */
export function useRuntimeConfig(): RuntimeConfig {
  return useContext(RuntimeConfigContext) ?? readRuntimeConfig();
}
