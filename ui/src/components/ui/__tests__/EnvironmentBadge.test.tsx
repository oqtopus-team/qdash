import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EnvironmentBadge } from "@/components/ui/EnvironmentBadge";
import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";

describe("EnvironmentBadge", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllEnvs();
  });

  it("shows the runtime environment over the build-time value", () => {
    vi.stubEnv("NEXT_PUBLIC_ENV", "build-env");

    render(
      <RuntimeConfigProvider value={{ env: "lab-02", defaultTheme: "light" }}>
        <EnvironmentBadge />
      </RuntimeConfigProvider>,
    );

    expect(screen.getByTitle("Environment: lab-02").textContent).toBe("lab-02");
  });

  it("renders nothing when the runtime environment is empty", () => {
    vi.stubEnv("NEXT_PUBLIC_ENV", "build-env");

    render(
      <RuntimeConfigProvider value={{ env: "", defaultTheme: "light" }}>
        <EnvironmentBadge />
      </RuntimeConfigProvider>,
    );

    expect(screen.queryByTitle(/^Environment:/)).toBeNull();
  });

  it("falls back to NEXT_PUBLIC_ENV outside a RuntimeConfigProvider", () => {
    vi.stubEnv("NEXT_PUBLIC_ENV", "standalone");

    render(<EnvironmentBadge />);

    expect(screen.getByTitle("Environment: standalone")).toBeTruthy();
  });
});
