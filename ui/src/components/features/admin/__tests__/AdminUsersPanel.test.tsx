import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdminUsersPanel } from "@/components/features/admin/AdminUsersPanel";
import { SystemRole, type UserListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

// Avatars render from the username alone; keep the custom-spec lookup off the network.
vi.mock("@/client/user-avatar/user-avatar", () => ({
  listUserAvatars: vi.fn().mockResolvedValue({ data: { avatars: [] } }),
}));

const alice: UserListItem = {
  user_id: "user-1",
  username: "alice",
  system_role: SystemRole.user,
  disabled: false,
};
const bob: UserListItem = {
  user_id: "user-2",
  username: "bob",
  system_role: SystemRole.user,
  disabled: false,
  default_project_id: "project-bob",
};

type PanelProps = ComponentProps<typeof AdminUsersPanel>;

function renderPanel(overrides: Partial<PanelProps> = {}) {
  const props: PanelProps = {
    users: [alice, bob],
    filteredUsers: [alice, bob],
    selectedUsers: [alice, bob],
    selectedUsernames: ["alice", "bob"],
    bulkProjectCandidates: [alice],
    userSearch: "",
    userRoleFilter: "all",
    userProjectFilter: "all",
    currentUsername: "root",
    allSelectableUsersSelected: true,
    selectableFilteredUsersCount: 2,
    bulkAction: null,
    isCreatingProject: false,
    onSearchChange: vi.fn(),
    onRoleFilterChange: vi.fn(),
    onProjectFilterChange: vi.fn(),
    onOpenBulkImport: vi.fn(),
    onOpenCreateUser: vi.fn(),
    onSetBulkDeleteTargets: vi.fn(),
    onBulkCreateProjects: vi.fn(),
    onOpenAssignProject: vi.fn(),
    onClearSelection: vi.fn(),
    onToggleSelectAll: vi.fn(),
    onToggleUserSelection: vi.fn(),
    onCreateProject: vi.fn(),
    onEditUser: vi.fn(),
    onDeleteUser: vi.fn(),
    ...overrides,
  };
  render(<AdminUsersPanel {...props} />);
  return props;
}

const bulkBar = () => screen.getByRole("region", { name: "Bulk actions for selected users" });

describe("AdminUsersPanel bulk selection bar", () => {
  afterEach(cleanup);

  it("stays hidden without a selection", () => {
    renderPanel({ selectedUsers: [], selectedUsernames: [], bulkProjectCandidates: [] });
    expect(screen.queryByRole("region", { name: "Bulk actions for selected users" })).toBeNull();
  });

  it("shows the selection on a neutral surface instead of a solid alert", async () => {
    renderPanel();
    const bar = bulkBar();
    expect(bar).toHaveTextContent("2 selected");
    expect(bar).toHaveTextContent("1 can get a default project");
    // Outline and ghost buttons are unreadable on a solid alert-info fill (issue #2186).
    expect(bar).toHaveClass("bg-base-200");
    expect(bar.className).not.toMatch(/\balert/);
    await expectNoA11yViolations();
  });

  it("routes each bulk action to its callback", () => {
    const props = renderPanel();
    const bar = bulkBar();
    const click = (name: string) => fireEvent.click(within(bar).getByRole("button", { name }));

    click("Delete Selected");
    expect(props.onSetBulkDeleteTargets).toHaveBeenCalledWith([alice, bob]);
    click("Create Default Projects");
    expect(props.onBulkCreateProjects).toHaveBeenCalledOnce();
    click("Assign To Project");
    expect(props.onOpenAssignProject).toHaveBeenCalledOnce();
    click("Clear");
    expect(props.onClearSelection).toHaveBeenCalledOnce();
  });

  it("disables the bulk actions while one is running but keeps Clear available", () => {
    renderPanel({ bulkAction: "create-project" });
    const bar = bulkBar();
    for (const name of ["Delete Selected", "Create Default Projects", "Assign To Project"]) {
      expect(within(bar).getByRole("button", { name })).toBeDisabled();
    }
    expect(within(bar).getByRole("button", { name: "Clear" })).toBeEnabled();
  });

  it("disables default project creation when no selected user needs one", () => {
    renderPanel({ bulkProjectCandidates: [] });
    expect(
      within(bulkBar()).getByRole("button", { name: "Create Default Projects" }),
    ).toBeDisabled();
  });
});
