// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

// Read at import time by the modules under test, so each test imports them again.
beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_DEMO_MODE", "true");
  window.history.replaceState(null, "", "/qdash/demo/#/chip?chip=demo-16q#mux-1");
});

afterEach(() => {
  vi.unstubAllEnvs();
  window.history.replaceState(null, "", "/");
});

describe("demo mode", () => {
  it("is always signed in without a cookie", async () => {
    const { getAccessToken } = await import("@/lib/auth/session");
    const { redirectSignedInUser, requireSession } = await import("@/lib/auth/routeGuards");

    expect(document.cookie).toBe("");
    expect(getAccessToken()).toBeTruthy();
    expect(() => requireSession()).not.toThrow();
    expect(() => redirectSignedInUser()).toThrow();
  });

  it("reads calibration files from the snapshot", async () => {
    const { executionArtifactUrl, executionFigureUrl } = await import("@/lib/utils/executionFiles");

    expect(executionFigureUrl("projects/p 1/fig/a#0.png")).toBe(
      "/demo-data/files/projects/p%201/fig/a%230.png",
    );
    expect(executionArtifactUrl("/qdash/raw.nc")).toBe("/demo-data/files/qdash/raw.nc");
  });

  it("keeps the page's path and query string in the hash", async () => {
    const { appUrl, currentSearch, urlWithSearch } = await import("@/lib/navigation");

    expect(appUrl("/metrics?type=coupling")).toBe("#/metrics?type=coupling");
    expect(currentSearch()).toBe("?chip=demo-16q");
    expect(urlWithSearch(new URLSearchParams({ project: "p1" }))).toBe(
      "/qdash/demo/#/chip?project=p1#mux-1",
    );
  });

  it("is off in an ordinary build", async () => {
    vi.stubEnv("VITE_DEMO_MODE", undefined);
    window.history.replaceState(null, "", "/chip?chip=a#mux-1");
    const { IS_DEMO_MODE } = await import("@/lib/demo/demoMode");
    const { getAccessToken } = await import("@/lib/auth/session");
    const { appUrl, currentSearch, urlWithSearch } = await import("@/lib/navigation");

    expect(IS_DEMO_MODE).toBe(false);
    expect(getAccessToken()).toBeNull();
    expect(appUrl("/metrics")).toBe("/metrics");
    expect(currentSearch()).toBe("?chip=a");
    expect(urlWithSearch(new URLSearchParams({ project: "p1" }))).toBe("/chip?project=p1#mux-1");
    expect(urlWithSearch(new URLSearchParams())).toBe("/chip#mux-1");
  });
});
