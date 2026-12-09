import { isRedirect } from "@tanstack/react-router";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { redirectSignedInUser, requireSession } from "@/lib/auth/routeGuards";

const session = vi.hoisted(() => ({ token: null as string | null }));
vi.mock("@/lib/auth/session", () => ({ getAccessToken: () => session.token }));

/** The path a guard redirected to, or null when it let the visitor through. */
function redirectTarget(guard: () => void): string | null {
  try {
    guard();
    return null;
  } catch (error) {
    if (!isRedirect(error)) throw error;
    return error.options.to ?? null;
  }
}

afterEach(() => {
  session.token = null;
});

describe("requireSession", () => {
  it("sends a signed-out visitor to the login page", () => {
    expect(redirectTarget(requireSession)).toBe("/login");
  });

  it("lets a signed-in user open the page", () => {
    session.token = "token";
    expect(redirectTarget(requireSession)).toBeNull();
  });
});

describe("redirectSignedInUser", () => {
  it("lets a signed-out visitor open the login page", () => {
    expect(redirectTarget(redirectSignedInUser)).toBeNull();
  });

  it("sends a signed-in user to the home page", () => {
    session.token = "token";
    expect(redirectTarget(redirectSignedInUser)).toBe("/home");
  });
});
