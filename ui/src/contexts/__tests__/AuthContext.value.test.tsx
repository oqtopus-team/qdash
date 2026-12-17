import { cleanup, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { AuthProvider, useAuth } from "@/contexts/AuthContext";
import { renderWithRouter } from "@/test/router";

const mutations = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  reset: vi.fn(),
}));

// Like TanStack Query, each render returns a new result object around the same functions.
vi.mock("@/client/auth/auth", () => ({
  useGetCurrentUser: () => ({ data: undefined, error: null }),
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
});
