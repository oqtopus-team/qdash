import { cleanup, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { AuthProvider, useAuth } from "@/contexts/AuthContext";
import { renderWithRouter } from "@/test/router";

const mutations = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  reset: vi.fn(),
}));

/** What `/auth/me` has answered so far. */
const currentUser = vi.hoisted(() => ({
  data: undefined as { data: { username: string } } | undefined,
  error: null as unknown,
}));

// Like TanStack Query, each render returns a new result object around the same functions.
vi.mock("@/client/auth/auth", () => ({
  useGetCurrentUser: () => ({ data: currentUser.data, error: currentUser.error }),
  useLogin: () => ({ mutateAsync: mutations.login, reset: mutations.reset }),
  useLogout: () => ({ mutateAsync: mutations.logout, reset: mutations.reset }),
}));

vi.mock("@/lib/avatar/avatarSpecs", () => ({ startAvatarSpecSession: vi.fn() }));

const seen: ReturnType<typeof useAuth>[] = [];

function Probe() {
  seen.push(useAuth());
  return null;
}

describe("AuthProvider value", () => {
  afterEach(() => {
    cleanup();
    seen.length = 0;
    currentUser.data = undefined;
    currentUser.error = null;
    document.cookie = "access_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("keeps the same value and callbacks across unrelated re-renders", async () => {
    const tree = () => (
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );
    const { rerender } = renderWithRouter(tree());
    await waitFor(() => expect(seen[seen.length - 1]?.loading).toBe(false));
    const before = seen[seen.length - 1];

    rerender(tree());
    rerender(tree());
    const after = seen[seen.length - 1];
    expect(seen.length).toBeGreaterThan(2);
    expect(after).toBe(before);
    expect(after.login).toBe(before.login);
    expect(after.logout).toBe(before.logout);
  });

  it.each([
    ["answers", { data: { data: { username: "alice" } } }],
    ["fails", { error: new Error("Request failed with status code 500") }],
  ])("stops loading the user once /auth/me %s", async (_outcome, settled) => {
    document.cookie = "access_token=token; path=/";
    // AuthProvider logs a failed `/auth/me`; that log is expected here.
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const tree = () => (
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );
    const { rerender } = renderWithRouter(tree());
    await waitFor(() => expect(seen[seen.length - 1]?.accessToken).toBe("token"));
    expect(seen[seen.length - 1]?.userLoading).toBe(true);

    Object.assign(currentUser, settled);
    rerender(tree());

    await waitFor(() => expect(seen[seen.length - 1]?.userLoading).toBe(false));
    consoleError.mockRestore();
  });
});
