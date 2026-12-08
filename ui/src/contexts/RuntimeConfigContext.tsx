"use client";

import { createContext, useContext } from "react";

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
 * The settings the root layout read from the server environment. Outside a
 * RuntimeConfigProvider (isolated component tests), fall back to the build-time
 * `NEXT_PUBLIC_*` values.
 */
export function useRuntimeConfig(): RuntimeConfig {
  const context = useContext(RuntimeConfigContext);
  return (
    context ?? {
      env: process.env.NEXT_PUBLIC_ENV || "",
      defaultTheme: process.env.NEXT_PUBLIC_DEFAULT_THEME || "light",
    }
  );
}
