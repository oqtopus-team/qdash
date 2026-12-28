import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vite-plus/test";

import { AuthProvider, useAuth } from "@/contexts/AuthContext";
import { renderWithRouter } from "@/test/router";

const logoutRequest = vi.hoisted(() => vi.fn());
const toast = vi.hoisted(() => ({ info: vi.fn() }));

vi.mock("@/lib/demo/demoMode", () => ({ IS_DEMO_MODE: true, DEMO_ACCESS_TOKEN: "demo" }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));
vi.mock("@/lib/avatar/avatarSpecs", () => ({ startAvatarSpecSession: vi.fn() }));
vi.mock("@/client/auth/auth", () => ({
  useGetCurrentUser: () => ({ data: undefined, error: null }),
  useLogin: () => ({ mutateAsync: vi.fn(), reset: vi.fn() }),
  useLogout: () => ({ mutateAsync: logoutRequest, reset: vi.fn() }),
}));

function Probe() {
  const { accessToken, logout } = useAuth();
  return (
    <button type="button" onClick={logout}>
      {accessToken ?? "signed out"}
    </button>
  );
}

afterEach(cleanup);

it("stays signed in when a demo visitor logs out", async () => {
  renderWithRouter(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
  const button = screen.getByRole("button", { name: "demo" });

  await act(async () => button.click());

  expect(button).toHaveTextContent("demo");
  expect(logoutRequest).not.toHaveBeenCalled();
  expect(toast.info).toHaveBeenCalledTimes(1);
});
