import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { SettingsPageContent } from "@/features/settings/SettingsPageContent";
import { SETTINGS_SEARCH_DEFAULTS, settingsSearchSchema } from "@/hooks/url-state";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderAtRoute } from "@/test/router";
import { glyphAvatarDataUri, resolveAvatarSpec } from "@/lib/avatar/glyphAvatar";
import type { MemberResponse } from "@/schemas";

const mocks = vi.hoisted(() => ({
  isOwner: true,
  inviteMember: vi.fn(),
  inviteError: null as unknown,
  updateMember: vi.fn(),
  updatePending: false,
  removeMember: vi.fn(),
}));

// Avatars render from the username alone; keep the custom-spec lookup off the network.
vi.mock("@/client/user-avatar/user-avatar", () => ({
  listUserAvatars: vi.fn().mockResolvedValue({ data: { avatars: [] } }),
}));

vi.mock("@/features/settings/AppearanceSettingsPanel", () => ({
  AppearanceSettingsPanel: () => null,
}));

vi.mock("@/features/project-import/ProjectExportPanel", () => ({
  ProjectExportPanel: () => null,
}));

vi.mock("@/features/project-import/ProjectImportPanel", () => ({
  ProjectImportPanel: () => null,
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: { username: "olivia" } }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    currentProject: { project_id: "proj-1", name: "Lab project" },
    projects: [],
    projectId: "proj-1",
    isOwner: mocks.isOwner,
    switchProject: vi.fn(),
  }),
}));

function member(username: string, role: MemberResponse["role"]): MemberResponse {
  return {
    project_id: "proj-1",
    user_id: `id-${username}`,
    username,
    role,
    status: "active",
    invited_by: null,
    last_accessed_at: null,
  };
}

vi.mock("@/client/projects/projects", () => ({
  getListProjectMembersQueryKey: (projectId: string) => ["members", projectId],
  useListProjectMembers: () => ({
    data: {
      data: { members: [member("olivia", "owner"), member("bob", "viewer")] },
    },
    isLoading: false,
  }),
  useInviteProjectMember: () => ({
    mutateAsync: mocks.inviteMember,
    isPending: false,
    error: mocks.inviteError,
  }),
  useUpdateProjectMember: () => ({
    mutateAsync: mocks.updateMember,
    isPending: mocks.updatePending,
    error: null,
  }),
  useRemoveProjectMember: () => ({
    mutateAsync: mocks.removeMember,
    isPending: false,
    error: null,
  }),
  getListProjectsQueryKey: () => ["/projects"],
  useCreateProject: () => ({ mutateAsync: vi.fn(), reset: vi.fn(), error: null }),
  useUpdateProject: () => ({ mutateAsync: vi.fn(), isError: false, error: null }),
  useDeleteProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

function renderSettings(url = "/settings") {
  const client = new QueryClient();
  return renderAtRoute(<SettingsPageContent />, {
    url,
    path: "/settings",
    validateSearch: settingsSearchSchema,
    searchDefaults: SETTINGS_SEARCH_DEFAULTS,
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

async function renderProjectTab() {
  await renderSettings();
  await act(async () => fireEvent.click(screen.getByText("Project")));
  return screen.getByRole("table");
}

function memberRow(table: HTMLElement, username: string): HTMLElement {
  return within(table).getByText(username).closest("tr") as HTMLElement;
}

/** Picks an option of the open list; Base UI commits a mouse click only after a pointerdown. */
function pickOption(name: string) {
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  fireEvent.click(option);
}

function expectAvatar(row: HTMLElement, username: string) {
  const avatar = within(row).getByRole("img", { name: username });
  expect(avatar.getAttribute("src")).toBe(glyphAvatarDataUri(resolveAvatarSpec(username, null)));
}

describe("Settings project members avatars", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    mocks.isOwner = true;
    mocks.inviteError = null;
    mocks.updatePending = false;
  });

  it("shows each member's avatar beside the username", async () => {
    const table = await renderProjectTab();

    expectAvatar(memberRow(table, "olivia"), "olivia");
    expectAvatar(memberRow(table, "bob"), "bob");
  });

  it("keeps owner role change and removal controls on member rows", async () => {
    mocks.updateMember.mockResolvedValue(undefined);
    mocks.removeMember.mockResolvedValue(undefined);
    const table = await renderProjectTab();
    const bobRow = memberRow(table, "bob");

    const roleSelect = within(bobRow).getByRole("combobox", { name: "Role of bob" });
    expect(roleSelect.textContent).toContain("Viewer");
    await expectNoA11yViolations();

    fireEvent.click(roleSelect);
    await act(async () => {
      await expectNoA11yViolations();
    });
    pickOption("Editor");
    await waitFor(() =>
      expect(mocks.updateMember).toHaveBeenCalledWith({
        projectId: "proj-1",
        username: "bob",
        data: { role: "editor" },
      }),
    );

    fireEvent.click(within(bobRow).getByRole("button", { name: "Remove" }));
    await waitFor(() =>
      expect(mocks.removeMember).toHaveBeenCalledWith({
        projectId: "proj-1",
        username: "bob",
      }),
    );
  });

  it("disables member role selects while a role change is pending", async () => {
    mocks.updatePending = true;
    const table = await renderProjectTab();

    expect(within(table).getByRole("combobox", { name: "Role of bob" })).toBeDisabled();
  });

  it("shows avatars to members without owner controls", async () => {
    mocks.isOwner = false;
    const table = await renderProjectTab();
    const bobRow = memberRow(table, "bob");

    expectAvatar(bobRow, "bob");
    expect(within(bobRow).queryByRole("button", { name: "Remove" })).toBeNull();
  });

  it("invites a member through the owner invite form", async () => {
    mocks.inviteMember.mockResolvedValue(undefined);
    await renderProjectTab();

    fireEvent.change(screen.getByRole("textbox", { name: "Username" }), {
      target: { value: " carol " },
    });
    fireEvent.click(screen.getByRole("combobox", { name: "Role" }));
    pickOption("Editor");
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    await waitFor(() =>
      expect(mocks.inviteMember).toHaveBeenCalledWith({
        projectId: "proj-1",
        data: { username: "carol", role: "editor" },
      }),
    );
  });

  it("keeps invite API failures in the member error alert", async () => {
    mocks.inviteError = Object.assign(new Error("Request failed with status code 404"), {
      response: { data: { detail: "User not found" } },
    });
    await renderProjectTab();

    expect(screen.getByText("User not found")).toBeTruthy();
  });
});

describe("Settings tab in the URL", () => {
  afterEach(cleanup);

  it("opens the tab a link names", async () => {
    await renderSettings("/settings?tab=project");

    expect(screen.getByRole("table")).toBeTruthy();
  });

  it("switches tabs when a link to another tab is followed on Settings", async () => {
    const view = await renderSettings("/settings");
    expect(screen.queryByRole("table")).toBeNull();

    // The project selector's link navigates while Settings already shows Appearance.
    await view.goTo("/settings?tab=project");

    expect(screen.getByRole("table")).toBeTruthy();
    expect(screen.getByText("Project").className).toContain("tab-active");
  });

  it("writes the chosen tab to the URL and leaves the default out", async () => {
    const view = await renderSettings("/settings");

    await act(async () => fireEvent.click(screen.getByText("Project")));
    expect(view.router.state.location.search).toEqual({ tab: "project" });

    await act(async () => fireEvent.click(screen.getByText("Appearance")));
    expect(view.urlUpdates[view.urlUpdates.length - 1]?.searchStr).toBe("");
  });
});
