import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { MemberItem, ProjectListItem, UserListItem } from "@/schemas";

import { AssignUsersToProjectModal } from "@/features/admin/AssignUsersToProjectModal";
import { expectNoA11yViolations } from "@/test/a11y";

const { useListProjectMembersAdmin } = vi.hoisted(() => ({ useListProjectMembersAdmin: vi.fn() }));

vi.mock("@/client/admin/admin", () => ({ useListProjectMembersAdmin }));

const users: UserListItem[] = [
  { user_id: "u1", username: "alice" },
  { user_id: "u2", username: "bob" },
];

const projects: ProjectListItem[] = [
  { project_id: "p1", name: "Alpha", owner_user_id: "u9", owner_username: "carol" },
  { project_id: "p2", name: "Beta", owner_user_id: "u9", owner_username: "carol" },
];

/** Mocks the project members query to return the given members for every project. */
function mockMembers(members: MemberItem[]) {
  mockMembersByProject({ p1: members, p2: members });
}

/** Mocks the project members query to return members keyed by project ID. */
function mockMembersByProject(membersByProject: Record<string, MemberItem[]>) {
  useListProjectMembersAdmin.mockImplementation((projectId: string) => {
    const members = membersByProject[projectId] ?? [];
    return { data: { data: { members, total: members.length } }, isLoading: false };
  });
}

/** Renders the modal with spies for its callbacks. */
function renderModal(error: unknown = null, selectedUsers: UserListItem[] = users) {
  const onAssign = vi.fn().mockResolvedValue(undefined);
  const onClose = vi.fn();
  render(
    <AssignUsersToProjectModal
      users={selectedUsers}
      projects={projects}
      onClose={onClose}
      onAssign={onAssign}
      isLoading={false}
      error={error}
    />,
  );
  return { onAssign, onClose };
}

describe("AssignUsersToProjectModal", () => {
  afterEach(() => {
    cleanup();
    useListProjectMembersAdmin.mockReset();
  });

  it("requires a project before assigning", async () => {
    mockMembers([]);
    const { onAssign, onClose } = renderModal();

    expect(useListProjectMembersAdmin).toHaveBeenCalledWith("", { query: { enabled: false } });
    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    expect(await screen.findByText("Select a project")).toBeTruthy();
    await expectNoA11yViolations();
    expect(document.activeElement).toBe(screen.getByLabelText(/Alpha/));
    expect(screen.getByRole("radiogroup", { name: "Projects" }).getAttribute("aria-invalid")).toBe(
      "true",
    );
    expect(onAssign).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByLabelText(/Alpha/));

    await waitFor(() => expect(screen.queryByText("Select a project")).toBeNull());
    expect(useListProjectMembersAdmin).toHaveBeenLastCalledWith("p1", { query: { enabled: true } });
  });

  it("reports when no users are selected", async () => {
    mockMembers([]);
    const { onAssign } = renderModal(null, []);

    fireEvent.click(screen.getByLabelText(/Alpha/));
    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    expect(await screen.findByText("No users selected")).toBeTruthy();
    expect(onAssign).not.toHaveBeenCalled();
  });

  it("rejects a project whose members already include every selected user", async () => {
    const alice: MemberItem = { user_id: "u1", username: "alice", role: "viewer" };
    mockMembersByProject({
      p1: [alice, { user_id: "u2", username: "bob", role: "editor" }],
      p2: [alice],
    });
    const { onAssign } = renderModal();

    fireEvent.click(screen.getByLabelText(/Alpha/));
    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    const alreadyMembers = "All selected users are already members of this project";
    expect(await screen.findByText(alreadyMembers)).toBeTruthy();
    expect(onAssign).not.toHaveBeenCalled();

    fireEvent.click(screen.getByLabelText(/Beta/));

    await waitFor(() => expect(screen.queryByText(alreadyMembers)).toBeNull());
    expect(useListProjectMembersAdmin).toHaveBeenLastCalledWith("p2", { query: { enabled: true } });
  });

  it("submits the selected project after filtering out the previous selection", async () => {
    mockMembers([]);
    const { onAssign } = renderModal();

    fireEvent.click(screen.getByLabelText(/Beta/));
    fireEvent.change(screen.getByLabelText("Search projects"), { target: { value: "Alpha" } });
    fireEvent.click(screen.getByLabelText(/Alpha/));
    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    await waitFor(() => expect(onAssign).toHaveBeenCalledWith("p1", "viewer", ["alice", "bob"]));
  });

  it("assigns only non-member users with the chosen role and closes", async () => {
    mockMembers([{ user_id: "u1", username: "alice", role: "viewer" }]);
    const { onAssign, onClose } = renderModal();

    fireEvent.click(screen.getByLabelText(/Beta/));
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "editor" } });
    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(onAssign).toHaveBeenCalledWith("p2", "editor", ["bob"]);
  });

  it("shows the server error separately from field errors", async () => {
    mockMembers([]);
    renderModal(new Error("Project is archived"));

    fireEvent.click(screen.getByRole("button", { name: "Assign Users" }));

    const fieldError = await screen.findByText("Select a project");
    const serverError = screen.getByText("Project is archived");
    expect(serverError.closest(".alert")).not.toBeNull();
    expect(fieldError.closest(".alert")).toBeNull();
  });
});
