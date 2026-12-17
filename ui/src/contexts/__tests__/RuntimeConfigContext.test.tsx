// @vitest-environment happy-dom
import type { ReactNode } from "react";

import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { RuntimeConfigProvider, useRuntimeConfig } from "@/contexts/RuntimeConfigContext";
import type { RuntimeConfig } from "@/lib/runtimeConfig";

const runtimeConfig: RuntimeConfig = {
  env: "",
  defaultTheme: "light",
  apiUrl: "/api",
  timezone: "Asia/Tokyo",
};

function withConfig(value: RuntimeConfig) {
  return ({ children }: { children: ReactNode }) => (
    <RuntimeConfigProvider value={value}>{children}</RuntimeConfigProvider>
  );
}

describe("useRuntimeConfig", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("prefers the runtime environment over the build-time value", () => {
    vi.stubEnv("VITE_ENV", "build-env");
    const wrapper = withConfig({ ...runtimeConfig, env: "lab-02" });

    expect(renderHook(() => useRuntimeConfig(), { wrapper }).result.current.env).toBe("lab-02");
  });

  it("keeps the provider's empty environment instead of the build-time value", () => {
    vi.stubEnv("VITE_ENV", "build-env");
    const wrapper = withConfig({ ...runtimeConfig, env: "" });

    expect(renderHook(() => useRuntimeConfig(), { wrapper }).result.current.env).toBe("");
  });

  it("falls back to VITE_ENV outside a RuntimeConfigProvider", () => {
    vi.stubEnv("VITE_ENV", "standalone");

    expect(renderHook(() => useRuntimeConfig()).result.current.env).toBe("standalone");
  });
});
