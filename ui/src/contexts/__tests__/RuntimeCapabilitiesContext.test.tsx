import type { ReactNode } from "react";

import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  RuntimeCapabilitiesProvider,
  useFeatureAvailability,
} from "@/contexts/RuntimeCapabilitiesContext";
import type { RuntimeCapabilities } from "@/schemas";

const mocks = vi.hoisted(() => ({
  accessToken: "token" as string | null,
  capabilities: undefined as unknown,
  enabled: undefined as boolean | undefined,
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ accessToken: mocks.accessToken }),
}));
vi.mock("@/client/config/config", () => ({
  useGetConfigAll: (options: { query: { enabled: boolean } }) => {
    mocks.enabled = options.query.enabled;
    return {
      data: mocks.capabilities ? { data: { capabilities: mocks.capabilities } } : undefined,
    };
  },
}));

const REASON = "The Agent Runtime runs only with Docker Compose.";
const CAPABILITIES: RuntimeCapabilities = {
  agent_runtime: { available: false, reason: REASON },
  agent_sandbox: { available: false, reason: "No workspace." },
  mcp: { available: false, reason: null },
  metric_script_runner: { available: true, reason: null },
  prefect_proxy: { available: true, reason: null },
};

const wrapper = ({ children }: { children: ReactNode }) => (
  <RuntimeCapabilitiesProvider>{children}</RuntimeCapabilitiesProvider>
);

function availability(feature: keyof RuntimeCapabilities) {
  return renderHook(() => useFeatureAvailability(feature), { wrapper }).result.current;
}

describe("useFeatureAvailability", () => {
  beforeEach(() => {
    mocks.accessToken = "token";
    mocks.capabilities = CAPABILITIES;
  });
  afterEach(cleanup);

  it("gives the server's reason for a feature it lacks", () => {
    expect(availability("agent_runtime")).toEqual({ available: false, reason: REASON });
    expect(availability("agent_sandbox")).toEqual({ available: false, reason: "No workspace." });
    expect(availability("metric_script_runner")).toEqual({ available: true, reason: null });
  });

  it("still gives a reason when the server names none", () => {
    expect(availability("mcp")).toEqual({
      available: false,
      reason: "This feature is not available on this server.",
    });
  });

  it("counts a feature as available until the server answers, and outside the provider", () => {
    mocks.capabilities = undefined;
    expect(availability("agent_runtime").available).toBe(true);
    expect(renderHook(() => useFeatureAvailability("mcp")).result.current.available).toBe(true);
  });

  it("asks the server only once the user is signed in", () => {
    mocks.accessToken = null;
    availability("agent_runtime");
    expect(mocks.enabled).toBe(false);

    cleanup();
    mocks.accessToken = "token";
    availability("agent_runtime");
    expect(mocks.enabled).toBe(true);
  });
});
