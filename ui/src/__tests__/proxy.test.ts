import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { proxy } from "@/proxy";

const ORIGIN = "http://localhost:3000";

function request(pathname: string, token?: string): NextRequest {
  const headers = token ? { cookie: `access_token=${token}` } : undefined;
  return new NextRequest(new URL(pathname, ORIGIN), { headers });
}

function redirectTarget(response: Response): string | null {
  return response.headers.get("location");
}

describe("proxy", () => {
  it.each(["/api", "/api/auth/me"])("passes %s through without a session", (path) => {
    const response = proxy(request(path));

    expect(redirectTarget(response)).toBeNull();
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });

  it("lets a signed-out user open the login page", () => {
    const response = proxy(request("/login"));

    expect(redirectTarget(response)).toBeNull();
  });

  it("sends a signed-in user from the login page to the home page", () => {
    const response = proxy(request("/login", "token"));

    expect(redirectTarget(response)).toBe(`${ORIGIN}/home`);
  });

  it.each(["/", "/home", "/signup"])("sends a signed-out user on %s to login", (path) => {
    const response = proxy(request(path));

    expect(redirectTarget(response)).toBe(`${ORIGIN}/login`);
  });

  it("lets a signed-in user open a protected page", () => {
    const response = proxy(request("/home", "token"));

    expect(redirectTarget(response)).toBeNull();
  });
});
