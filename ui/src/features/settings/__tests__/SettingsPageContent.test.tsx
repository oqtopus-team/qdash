import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { SettingsPageContent } from "@/features/settings/SettingsPageContent";
import { SETTINGS_SEARCH_DEFAULTS, settingsSearchSchema } from "@/hooks/url-state";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderAtRoute } from "@/test/router";

const demo = vi.hoisted(() => ({ on: false }));
vi.mock("@/lib/demo/demoMode", () => ({
  get IS_DEMO_MODE() {
    return demo.on;
  },
}));

const session = vi.hoisted(() => ({ mustChangePassword: false }));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({
    user: { username: "tester", must_change_password: session.mustChangePassword },
  }),
}));

// The password form is real; the other panels are outside the notice and order under test.
vi.mock("@/features/settings/ProfileSettingsPanel", () => ({
  ProfileSettingsPanel: () => (
    <section>
      <h2>Profile</h2>
      <input aria-label="Display name" defaultValue="" />
    </section>
  ),
}));
vi.mock("@/features/settings/AppearanceSettingsPanel", () => ({
  AppearanceSettingsPanel: () => <h2>Appearance panel</h2>,
}));
vi.mock("@/features/settings/ApiAccessTokenPanel", () => ({
  ApiAccessTokenPanel: () => <h2>API token panel</h2>,
}));
vi.mock("@/features/settings/AgentIntegrationPanel", () => ({
  AgentIntegrationPanel: ({ onOpenApiTokenTab }: { onOpenApiTokenTab: () => void }) => (
    <section>
      <h2>Agent integration panel</h2>
      <button type="button" onClick={onOpenApiTokenTab}>
        Get token
      </button>
    </section>
  ),
}));
vi.mock("@/features/settings/ProjectSettingsPanel", () => ({
  ProjectSettingsPanel: () => <h2>Project panel</h2>,
}));
vi.mock("@/features/project-import/ProjectExportPanel", () => ({
  ProjectExportPanel: () => <h2>Export panel</h2>,
}));
vi.mock("@/features/project-import/ProjectImportPanel", () => ({
  ProjectImportPanel: () => null,
}));

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>;
}

function renderSettings(url: string) {
  return renderAtRoute(<SettingsPageContent />, {
    url,
    path: "/settings",
    validateSearch: settingsSearchSchema,
    searchDefaults: SETTINGS_SEARCH_DEFAULTS,
    wrapper: Wrapper,
  });
}

async function openTab(name: string) {
  await act(async () => {
    fireEvent.click(screen.getByText(name, { selector: ".tab" }));
  });
}

function headings() {
  return screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
}

beforeEach(() => {
  session.mustChangePassword = false;
});

afterEach(cleanup);

describe("SettingsPageContent API token tab", () => {
  afterEach(() => {
    demo.on = false;
  });

  it("opens from the URL on a server", async () => {
    await renderSettings("/settings?tab=api");

    expect(headings()).toEqual(["API token panel"]);
    expect(screen.getByText("API Token", { selector: ".tab" })).toBeTruthy();
  });

  it("is missing in the static demo, also when the URL names it", async () => {
    demo.on = true;
    await renderSettings("/settings?tab=api");

    expect(screen.queryByText("API token panel")).toBeNull();
    expect(screen.queryByText("API Token", { selector: ".tab" })).toBeNull();
    expect(headings()).toEqual(["Appearance panel"]);
  });
});

describe("SettingsPageContent Agent Integration tab", () => {
  afterEach(() => {
    demo.on = false;
  });

  it("opens from the URL and leads to the API token", async () => {
    await renderSettings("/settings?tab=integrations");

    expect(headings()).toEqual(["Agent integration panel"]);
    expect(screen.getByText("Agent Integration", { selector: ".tab" })).toHaveClass("tab-active");

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Get token" }));
    });
    expect(headings()).toEqual(["API token panel"]);
  });

  it("is a native button that the keyboard can focus and activate", async () => {
    await renderSettings("/settings");
    const tab = screen.getByRole("button", { name: "Agent Integration" });

    // A native button without a negative tabindex is in the tab order and handles Enter and Space.
    expect(tab.tagName).toBe("BUTTON");
    expect(tab.tabIndex).toBe(0);
    tab.focus();
    expect(tab).toHaveFocus();

    await act(async () => {
      tab.click();
    });
    expect(headings()).toEqual(["Agent integration panel"]);
    await expectNoA11yViolations();
  });

  it("is missing in the static demo, also when the URL names it", async () => {
    demo.on = true;
    await renderSettings("/settings?tab=integrations");

    expect(screen.queryByText("Agent Integration", { selector: ".tab" })).toBeNull();
    expect(headings()).toEqual(["Appearance panel"]);
  });
});

describe("SettingsPageContent project tab", () => {
  it("shows the calibration export after the project settings", async () => {
    await renderSettings("/settings?tab=project");

    expect(headings()).toEqual(["Project panel", "Export panel"]);
  });
});

describe("SettingsPageContent with a temporary password", () => {
  beforeEach(() => {
    session.mustChangePassword = true;
  });

  it("opens Account with the notice above the tabs and the password form first", async () => {
    await renderSettings("/settings");

    expect(await screen.findByRole("heading", { name: "Change Password" })).toBeTruthy();
    const banner = screen.getByRole("alert");
    expect(banner).toHaveTextContent(/temporary password/);
    const tabs = document.querySelector(".tabs")!;
    expect(banner.compareDocumentPosition(tabs)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(within(banner).queryByRole("button")).toBeNull();
    expect(headings()).toEqual(["Change Password", "Profile"]);
    await expectNoA11yViolations();
  });

  it.each([
    ["Appearance", "Appearance panel"],
    ["Project", "Project panel"],
    ["API Token", "API token panel"],
  ])("keeps the notice on the %s tab and links back to Account", async (tab, panel) => {
    await renderSettings("/settings?tab=account");
    await openTab(tab);

    expect(screen.getByRole("heading", { name: panel })).toBeTruthy();
    const button = within(screen.getByRole("alert")).getByRole("button", {
      name: "Go to Account",
    });
    await expectNoA11yViolations();

    await act(async () => {
      fireEvent.click(button);
    });

    expect(headings()).toEqual(["Change Password", "Profile"]);
    expect(screen.queryByRole("button", { name: "Go to Account" })).toBeNull();
    expect(screen.getByRole("alert")).toBeTruthy();
  });
});

describe("SettingsPageContent after the password change", () => {
  it("restores the card order without discarding unsaved profile edits", async () => {
    session.mustChangePassword = true;
    const { rerender } = await renderSettings("/settings?tab=account");
    const input = screen.getByLabelText("Display name");
    fireEvent.change(input, { target: { value: "Unsaved name" } });
    expect(headings()).toEqual(["Change Password", "Profile"]);

    session.mustChangePassword = false;
    rerender(<SettingsPageContent />);

    expect(headings()).toEqual(["Profile", "Change Password"]);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByLabelText("Display name")).toBe(input);
    expect(input).toHaveValue("Unsaved name");
  });
});

describe("SettingsPageContent with a current password", () => {
  it("shows no notice and keeps the profile before the password form", async () => {
    await renderSettings("/settings?tab=account");

    expect(screen.queryByRole("alert")).toBeNull();
    expect(headings()).toEqual(["Profile", "Change Password"]);
    await expectNoA11yViolations();

    await openTab("Appearance");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
