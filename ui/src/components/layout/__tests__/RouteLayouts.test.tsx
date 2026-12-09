import { act, cleanup, render, screen } from "@testing-library/react";
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRouteWithContext,
  createRoute,
  createRouter,
} from "@tanstack/react-router";
import { QueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { parseSearch, stringifySearch } from "@/lib/router/search";
import { Route as RootRoute } from "@/routes/__root";
import { Route as AuthRoute } from "@/routes/_auth";
import { Route as PublicRoute } from "@/routes/_public";

/*
 * The real `_auth` and `_public` layouts and the real root not-found page under a small route
 * tree, so the test checks which chrome each layout mounts without loading every page. The
 * root's providers are left out; the contexts they would supply are stubbed below.
 */

const session = vi.hoisted(() => ({
  token: null as string | null,
  mustChangePassword: false,
  hasProject: true,
}));

vi.mock("@/lib/auth/session", () => ({ getAccessToken: () => session.token }));
vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({
    user: {
      username: "tester",
      system_role: "user",
      must_change_password: session.mustChangePassword,
    },
    username: "tester",
    logout: vi.fn(),
  }),
}));
vi.mock("@/contexts/ProjectContext", () => {
  const lab = { project_id: "p1", name: "Lab" };
  return {
    useProject: () => ({
      canEdit: true,
      currentProject: session.hasProject ? lab : null,
      projectId: session.hasProject ? "p1" : null,
      projects: session.hasProject ? [lab] : [],
      loading: false,
      switchProject: vi.fn(),
    }),
  };
});
vi.mock("@/contexts/ThemeContext", () => ({
  useTheme: () => ({ theme: "light", setTheme: vi.fn() }),
}));

// The chat providers leave a marker, so a test can tell whether the layout mounted them.
vi.mock("@/contexts/AgentChatSessionContext", () => ({
  AgentChatSessionProvider: ({ children }: { children: ReactNode }) => (
    <div data-testid="agent-chat-session-provider">{children}</div>
  ),
}));
vi.mock("@/contexts/ChatDockContext", () => ({
  ChatDockProvider: ({ children }: { children: ReactNode }) => (
    <div data-testid="chat-dock-provider">{children}</div>
  ),
}));
vi.mock("@/components/layout/AgentDockSidebar", () => ({
  AGENT_TAB_WIDTH: "2rem",
  AgentDockSidebar: () => <div data-testid="agent-dock" />,
  useAgentTabShown: () => true,
}));
vi.mock("@/components/layout/MiniChatWindow", () => ({ MiniChatWindow: () => null }));
vi.mock("@/features/chat/ChatNotifier", () => ({ ChatNotifier: () => null }));
vi.mock("@/components/layout/GlobalCommandPalette", () => ({ GlobalCommandPalette: () => null }));
vi.mock("@/components/layout/GlobalExecutionIndicator", () => ({
  GlobalExecutionIndicator: () => null,
}));
vi.mock("@/components/layout/NotificationsMenu", () => ({ NotificationsMenu: () => null }));
vi.mock("@/components/ui/EnvironmentBadge", () => ({ EnvironmentBadge: () => null }));
vi.mock("@/features/first-calibration/FirstCalibrationBanner", () => ({
  FirstCalibrationBanner: () => null,
}));
vi.mock("@/features/first-calibration/LazyFirstCalibrationCoachmarks", () => ({
  LazyFirstCalibrationCoachmarks: () => null,
}));
// The root's providers are not rendered here; importing them would pull in the whole app.
vi.mock("@/providers", () => ({ Providers: ({ children }: { children: ReactNode }) => children }));

function page(name: string) {
  return function Page() {
    return <div data-testid="page">{name}</div>;
  };
}

function createAppRouter(url: string) {
  // The same router context as the app root, so the real layout options type-check under it.
  const root = createRootRouteWithContext<{ queryClient: QueryClient }>()({
    component: Outlet,
    notFoundComponent: RootRoute.options.notFoundComponent,
  });
  const auth = createRoute({
    getParentRoute: () => root,
    id: "_auth",
    beforeLoad: AuthRoute.options.beforeLoad,
    component: AuthRoute.options.component,
  });
  const publicLayout = createRoute({
    getParentRoute: () => root,
    id: "_public",
    beforeLoad: PublicRoute.options.beforeLoad,
    component: PublicRoute.options.component,
  });
  const authPages = ["/home", "/admin", "/settings"].map((path) =>
    createRoute({ getParentRoute: () => auth, path, component: page(path) }),
  );
  const login = createRoute({
    getParentRoute: () => publicLayout,
    path: "/login",
    component: page("/login"),
  });
  return createRouter({
    routeTree: root.addChildren([auth.addChildren(authPages), publicLayout.addChildren([login])]),
    context: { queryClient: new QueryClient() },
    history: createMemoryHistory({ initialEntries: [url] }),
    parseSearch,
    stringifySearch,
  });
}

async function renderApp(url: string) {
  const router = createAppRouter(url);
  await act(async () => {
    await router.load();
  });
  const view = render(<RouterProvider router={router} />);
  return { ...view, router };
}

function expectAuthenticatedChrome() {
  expect(document.querySelector('aside[aria-label="Primary navigation"]')).not.toBeNull();
  expect(document.querySelector("nav.navbar")).not.toBeNull();
  expect(document.querySelector("main")).not.toBeNull();
  expect(screen.getByTestId("agent-chat-session-provider")).toBeTruthy();
  expect(screen.getByTestId("chat-dock-provider")).toBeTruthy();
  expect(screen.getByTestId("agent-dock")).toBeTruthy();
}

beforeEach(() => {
  session.token = null;
  session.mustChangePassword = false;
  session.hasProject = true;
});

afterEach(() => {
  cleanup();
});

describe("_public layout", () => {
  it("renders the login page without app chrome or chat providers", async () => {
    await renderApp("/login");

    expect(screen.getByTestId("page")).toHaveTextContent("/login");
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(document.querySelector("aside")).toBeNull();
    expect(document.querySelector("main")).toBeNull();
    expect(screen.queryByTestId("agent-chat-session-provider")).toBeNull();
    expect(screen.queryByTestId("chat-dock-provider")).toBeNull();
    expect(screen.queryByTestId("agent-dock")).toBeNull();
  });

  it("sends a signed-in user from the login page to the home page", async () => {
    session.token = "token";
    const { router } = await renderApp("/login");

    expect(router.state.location.pathname).toBe("/home");
    expect(screen.getByTestId("page")).toHaveTextContent("/home");
    expectAuthenticatedChrome();
  });
});

describe("_auth layout", () => {
  it.each(["/home", "/admin", "/settings"])("renders %s inside the app chrome", async (url) => {
    session.token = "token";
    const { router } = await renderApp(url);

    expect(router.state.location.pathname).toBe(url);
    expect(screen.getByTestId("page")).toHaveTextContent(url);
    expectAuthenticatedChrome();
  });

  it("sends a signed-out visitor to the login page", async () => {
    const { router } = await renderApp("/home");

    expect(router.state.location.pathname).toBe("/login");
    expect(screen.getByTestId("page")).toHaveTextContent("/login");
    expect(document.querySelector("main")).toBeNull();
  });

  it("shows the no-access state in place of a project page for a user without a project", async () => {
    session.token = "token";
    session.hasProject = false;
    await renderApp("/home");

    expect(screen.getByRole("heading", { name: "No project access" })).toBeTruthy();
    expect(screen.queryByTestId("page")).toBeNull();
    expectAuthenticatedChrome();
  });

  it.each(["/admin", "/settings"])("opens %s for a user without a project", async (url) => {
    session.token = "token";
    session.hasProject = false;
    await renderApp(url);

    expect(screen.getByTestId("page")).toHaveTextContent(url);
    expect(screen.queryByRole("heading", { name: "No project access" })).toBeNull();
  });

  it("sends a user who must change the password to the settings page", async () => {
    session.token = "token";
    session.mustChangePassword = true;
    const { router } = await renderApp("/home");

    await vi.waitFor(() => expect(router.state.location.pathname).toBe("/settings"));
    expect(await screen.findByText("/settings")).toBeTruthy();
  });
});

describe("root not-found page", () => {
  it("shows a signed-in user the 404 inside the app chrome", async () => {
    session.token = "token";
    await renderApp("/no-such-page");

    expect(await screen.findByRole("heading", { name: "Page Not Found" })).toBeTruthy();
    expectAuthenticatedChrome();
  });

  it("sends a signed-out visitor to the login page", async () => {
    const { router } = await renderApp("/no-such-page");

    await vi.waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(document.querySelector("main")).toBeNull();
  });
});
