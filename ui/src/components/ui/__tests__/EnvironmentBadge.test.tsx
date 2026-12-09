import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentBadge } from "@/components/ui/EnvironmentBadge";
import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import type { RuntimeConfig } from "@/lib/runtimeConfig";

const runtimeConfig: RuntimeConfig = {
  env: "",
  defaultTheme: "light",
  apiUrl: "/api",
  timezone: "Asia/Tokyo",
};

describe("EnvironmentBadge", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllEnvs();
  });

  it("shows the runtime environment over the build-time value", () => {
    vi.stubEnv("VITE_ENV", "build-env");

    render(
      <RuntimeConfigProvider value={{ ...runtimeConfig, env: "lab-02" }}>
        <EnvironmentBadge />
      </RuntimeConfigProvider>,
    );

    expect(screen.getByTitle("Environment: lab-02").textContent).toBe("lab-02");
  });

  it("renders nothing when the runtime environment is empty", () => {
    vi.stubEnv("VITE_ENV", "build-env");

    render(
      <RuntimeConfigProvider value={{ ...runtimeConfig, env: "" }}>
        <EnvironmentBadge />
      </RuntimeConfigProvider>,
    );

    expect(screen.queryByTitle(/^Environment:/)).toBeNull();
  });

  it("falls back to VITE_ENV outside a RuntimeConfigProvider", () => {
    vi.stubEnv("VITE_ENV", "standalone");

    render(<EnvironmentBadge />);

    expect(screen.getByTitle("Environment: standalone")).toBeTruthy();
  });
});
