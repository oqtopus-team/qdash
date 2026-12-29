import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { AuthenticatedShell } from "@/components/layout/AuthenticatedShell";
import { expectNoA11yViolations } from "@/test/a11y";
import { deferred } from "@/test/deferred";
import { renderWithRouter } from "@/test/router";

/** The URL the layout is rendered at. */
let currentUrl = "/workflow/new";

const LAB = { project_id: "p1", name: "Lab" };
const session = vi.hoisted(() => ({
  systemRole: "user",
  mustChangePassword: false,
  projects: [] as Array<{ project_id: string; name: string }>,
}));

const toast = vi.hoisted(() => ({ warning: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({
    user: {
      username: "tester",
      system_role: session.systemRole,
      must_change_password: session.mustChangePassword,
    },
    logout: vi.fn(),
  }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    canEdit: true,
    currentProject: session.projects[0] ?? null,
    projects: session.projects,
    loading: false,
    switchProject: vi.fn(),
  }),
}));

vi.mock("@/contexts/ThemeContext", () => ({
  useTheme: () => ({ theme: "light", setTheme: vi.fn() }),
}));

// Chat and onboarding layers are outside the navigation chrome under test.
vi.mock("@/contexts/AgentChatSessionContext", () => ({
  AgentChatSessionProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/contexts/ChatDockContext", () => ({
  ChatDockProvider: ({ children }: { children: ReactNode }) => children,
}));
const mockAgentTabShown = vi.hoisted(() => vi.fn(() => true));
vi.mock("@/components/layout/AgentDockSidebar", () => ({
  AGENT_TAB_WIDTH: "2rem",
  AgentDockSidebar: () => null,
  useAgentTabShown: () => mockAgentTabShown(),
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

function renderLayout() {
  return renderWithRouter(
    <AuthenticatedShell>
      <div data-testid="page">Page</div>
    </AuthenticatedShell>,
    { url: currentUrl },
  );
}

beforeEach(() => {
  session.systemRole = "user";
  session.mustChangePassword = false;
  session.projects = [LAB];
  toast.warning.mockClear();
});

afterEach(() => {
  cleanup();
  currentUrl = "/workflow/new";
});

describe("AuthenticatedShell navigation chrome", () => {
  it("does not remount Metrics while Home is loading", async () => {
    const root = createRootRoute({
      component: () => (
        <AuthenticatedShell>
          <Outlet />
        </AuthenticatedShell>
      ),
    });
    const metrics = createRoute({
      getParentRoute: () => root,
      path: "/metrics",
      component: () => <div>Metrics content</div>,
    });
    const pending = deferred<void>();
    const home = createRoute({
      getParentRoute: () => root,
      path: "/home",
      loader: () => pending.promise,
      component: () => <div>Home content</div>,
    });
    const router = createRouter({
      routeTree: root.addChildren([metrics, home]),
      history: createMemoryHistory({ initialEntries: ["/metrics"] }),
    });
    render(<RouterProvider router={router} />);
    const page = await screen.findByText("Metrics content");
    await act(async () => {
      void router.navigate({ href: "/home" });
    });
    expect(router.state.location.pathname).toBe("/home");
    const outgoing = screen.getByText("Metrics content");
    await act(async () => pending.resolve());
    await screen.findByText("Home content");
    // A fresh mount replays the active cooldown selection and writes the Metrics URL.
    expect(outgoing === page).toBe(true);
  });

  it("keeps the desktop rail and adds the tab bar after main in the content column", () => {
    const { container } = renderLayout();

    const rail = container.querySelector('aside[aria-label="Primary navigation"]');
    const main = container.querySelector("main") as HTMLElement;
    const tabBar = container.querySelector('nav#mobile-tab-bar[aria-label="Primary navigation"]');

    expect(rail?.className).toContain("hidden");
    expect(rail?.className).toContain("lg:flex");
    expect(tabBar?.className).toContain("lg:hidden");
    // In-flow sibling after main: main shrinks above the bar, so nothing scrolls under it.
    expect(main.nextElementSibling).toBe(tabBar);
    expect(main.className).toContain("flex-1");
    expect(within(tabBar as HTMLElement).getByRole("link", { name: "Workflow" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(tabBar as HTMLElement).getByRole("link", { name: "Agent" })).toHaveAttribute(
      "href",
      "/chat",
    );
    // The desktop rail still lists Agent; only the mobile menu drops tab destinations.
    expect(within(rail as HTMLElement).getByRole("link", { name: "Agent" })).toBeTruthy();
  });

  it("sizes the shell to the visible viewport and pads it by the safe-area insets", () => {
    const { container } = renderLayout();

    const shell = container.firstElementChild as HTMLElement;

    expect(shell.className).toContain("h-dvh");
    expect(shell.className).not.toContain("h-screen");
    expect(shell.className).toContain("pl-[env(safe-area-inset-left)]");
    expect(shell.className).toContain("pr-[env(safe-area-inset-right)]");
    expect(shell.className).toContain("pt-[env(safe-area-inset-top)]");
  });

  it("removes the header hamburger and makes More the last tab bar item", () => {
    const { container } = renderLayout();

    expect(screen.queryByRole("button", { name: "Open menu" })).toBeNull();
    const header = container.querySelector("nav.navbar") as HTMLElement;
    expect(within(header).queryByRole("button", { name: "More" })).toBeNull();

    const tabBar = container.querySelector('nav#mobile-tab-bar[aria-label="Primary navigation"]');
    const dock = (tabBar as HTMLElement).querySelector(".dock") as HTMLElement;
    expect(dock.lastElementChild).toBe(within(dock).getByRole("button", { name: "More" }));
  });

  it("opens the More sheet, lists the other destinations, and restores focus on Escape", async () => {
    const { container } = renderLayout();

    const tabBar = container.querySelector('nav#mobile-tab-bar[aria-label="Primary navigation"]');
    const trigger = within(tabBar as HTMLElement).getByRole("button", { name: "More" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveAttribute("aria-haspopup", "dialog");

    act(() => trigger.focus());
    fireEvent.click(trigger);

    const sheet = screen.getByRole("dialog", { name: "More" });
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(sheet.contains(document.activeElement)).toBe(true);

    const nav = within(within(sheet).getByRole("navigation", { name: "More navigation" }));
    for (const label of [
      "Home",
      "Metrics",
      "Chip",
      "Analysis",
      "Task Results",
      "AI Evaluations",
      "Tasks",
      "Cryo",
      "Calibration DB",
      "Forum",
      "Knowledge",
      "Config",
      "Settings",
      "Docs",
      "Prefect",
    ]) {
      expect(nav.getByRole("link", { name: label })).toBeTruthy();
    }
    // The Beta badge is part of the Dashboards link name.
    expect(nav.getByRole("link", { name: /^Dashboards/ })).toHaveAttribute("href", "/dashboards");
    for (const label of ["Overview", "Workflow", "Execution", "Agent", "Admin"]) {
      expect(nav.queryByRole("link", { name: label })).toBeNull();
    }
    // The profile entry stays in the sheet.
    expect(within(sheet).getByRole("button", { name: /tester/ })).toBeTruthy();

    fireEvent.keyDown(sheet, { key: "Escape" });

    expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("closes the More sheet from its close button and returns focus to More", async () => {
    renderLayout();

    const trigger = screen.getByRole("button", { name: "More" });
    act(() => trigger.focus());
    fireEvent.click(trigger);

    const sheet = screen.getByRole("dialog", { name: "More" });
    fireEvent.click(within(sheet).getByRole("button", { name: "Close menu" }));

    expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("closes the More sheet after choosing a destination", () => {
    renderLayout();

    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(
      within(screen.getByRole("dialog", { name: "More" })).getByRole("link", {
        name: "Metrics",
      }),
    );

    expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
  });

  it("closes the More sheet when the viewport widens to the desktop rail", () => {
    renderLayout();

    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("dialog", { name: "More" })).toBeTruthy();

    const previousWidth = window.innerWidth;
    try {
      act(() => {
        Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
        window.dispatchEvent(new Event("resize"));
      });
      expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: previousWidth });
    }
  });

  it("highlights More on an overflow route", () => {
    currentUrl = "/metrics";
    const { container } = renderLayout();

    const tabBar = container.querySelector('nav#mobile-tab-bar[aria-label="Primary navigation"]');
    const more = within(tabBar as HTMLElement).getByRole("button", { name: "More" });
    expect(more).toHaveAttribute("data-active", "true");
  });
});

describe("AuthenticatedShell room for the Ask Agent tab", () => {
  afterEach(() => {
    mockAgentTabShown.mockReturnValue(true);
  });

  it("reserves the tab's width at the page edge while the tab floats over it", () => {
    renderLayout();
    const main = document.querySelector("main")!;
    expect(main.style.getPropertyValue("--agent-tab-inset")).toBe("calc(2rem + 0.25rem)");
  });

  it("reserves nothing while the sidebar is open or on the chat page", () => {
    mockAgentTabShown.mockReturnValue(false);
    renderLayout();
    const main = document.querySelector("main")!;
    expect(main.style.getPropertyValue("--agent-tab-inset")).toBe("");
  });
});

describe("AuthenticatedShell project access", () => {
  it("replaces a project page with the no-access state for a user without a project", async () => {
    session.projects = [];
    const { container } = renderLayout();

    expect(screen.queryByTestId("page")).toBeNull();
    expect(screen.getByRole("heading", { name: "No project access" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Settings" })).toHaveAttribute(
      "href",
      "/settings",
    );
    expect(screen.queryByRole("link", { name: "Open Admin" })).toBeNull();
    // The chrome stays, so the user can still reach Settings from the navigation.
    const main = container.querySelector("main");
    expect(main).not.toBeNull();
    await expectNoA11yViolations(main!);
  });

  it("offers the admin page to a system administrator without a project", () => {
    session.projects = [];
    session.systemRole = "admin";
    renderLayout();

    expect(screen.getByRole("link", { name: "Open Admin" })).toHaveAttribute("href", "/admin");
  });

  it.each(["/admin", "/settings"])("opens %s without a project", (url) => {
    session.projects = [];
    currentUrl = url;
    renderLayout();

    expect(screen.getByTestId("page")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "No project access" })).toBeNull();
  });
});

describe("AuthenticatedShell forced password change", () => {
  const notice = "Please change your password before navigating to other pages.";

  it("sends a user who must change the password to the settings page and says why", () => {
    session.mustChangePassword = true;
    const { navigate } = renderLayout();

    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ href: "/settings", replace: true }),
    );
    expect(toast.warning).toHaveBeenCalledExactlyOnceWith(notice);
  });

  it("shows one notice when StrictMode runs the redirect effect twice", () => {
    session.mustChangePassword = true;
    const { navigate } = renderWithRouter(
      <AuthenticatedShell>
        <div>Page</div>
      </AuthenticatedShell>,
      { url: currentUrl, reactStrictMode: true },
    );

    // Two redirects prove that the effect was replayed.
    expect(navigate).toHaveBeenCalledTimes(2);
    expect(toast.warning).toHaveBeenCalledTimes(1);
  });

  it("shows the notice again when the user leaves the settings page for the same path", async () => {
    session.mustChangePassword = true;
    const { setUrl } = renderLayout();
    expect(toast.warning).toHaveBeenCalledTimes(1);

    await setUrl("/settings");
    expect(toast.warning).toHaveBeenCalledTimes(1);

    await setUrl("/workflow/new");
    expect(toast.warning).toHaveBeenCalledTimes(2);
  });

  it("leaves the user on the settings page while the change is pending", () => {
    session.mustChangePassword = true;
    currentUrl = "/settings";
    const { navigate } = renderLayout();

    expect(navigate).not.toHaveBeenCalled();
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it("leaves a user with a current password where they are", () => {
    const { navigate } = renderLayout();

    expect(navigate).not.toHaveBeenCalled();
    expect(toast.warning).not.toHaveBeenCalled();
  });
});
