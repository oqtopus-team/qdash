import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MemberItem, ProjectListItem, UserListItem } from "@/schemas";

import { MembersModal } from "@/components/features/admin/MembersModal";

const { useListProjectMembersAdmin } = vi.hoisted(() => ({ useListProjectMembersAdmin: vi.fn() }));

vi.mock("@/client/admin/admin", () => ({ useListProjectMembersAdmin }));

const project: ProjectListItem = {
  project_id: "p1",
  name: "Alpha",
  owner_user_id: "u9",
  owner_username: "carol",
};

const users: UserListItem[] = [
  { user_id: "u1", username: "alice" },
  { user_id: "u2", username: "bob" },
];

const refetch = vi.fn();

/** Mocks the project members query to return the given members. */
function mockMembers(members: MemberItem[]) {
  useListProjectMembersAdmin.mockReturnValue({
    data: { data: { members, total: members.length } },
    isLoading: false,
    refetch,
  });
}

/** Builds the modal element with the given add-member handler. */
function modalElement(onAddMember: (username: string, role: string) => Promise<void>) {
  return (
    <MembersModal
      project={project}
      users={users}
      onClose={vi.fn()}
      onAddMember={onAddMember}
      onRemoveMember={vi.fn().mockResolvedValue(undefined)}
      isRemovingMember={false}
      addMemberError={null}
    />
  );
}

describe("MembersModal", () => {
  afterEach(() => {
    cleanup();
    useListProjectMembersAdmin.mockReset();
    refetch.mockReset();
  });

  it("requires at least one selected user", async () => {
    mockMembers([]);
    const onAddMember = vi.fn().mockResolvedValue(undefined);
    render(modalElement(onAddMember));

    fireEvent.click(screen.getByRole("button", { name: "Add Selected" }));

    expect(await screen.findByText("Select at least one user")).toBeTruthy();
    expect(
      screen.getByRole("checkbox", { name: "Select all in results" }).getAttribute("aria-invalid"),
    ).toBe("true");
    expect(onAddMember).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText("alice"));

    await waitFor(() => expect(screen.queryByText("Select at least one user")).toBeNull());
  });

  it("adds each selected user with the chosen role and reports success", async () => {
    mockMembers([]);
    const onAddMember = vi.fn().mockResolvedValue(undefined);
    render(modalElement(onAddMember));

    fireEvent.click(screen.getByText("alice"));
    fireEvent.click(screen.getByText("bob"));
    fireEvent.change(screen.getByLabelText("Role for new members"), {
      target: { value: "editor" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add Selected" }));

    expect(await screen.findByText("Added 2 members as editor.")).toBeTruthy();
    expect(onAddMember).toHaveBeenCalledWith("alice", "editor");
    expect(onAddMember).toHaveBeenCalledWith("bob", "editor");
    expect(refetch).toHaveBeenCalled();
    expect(screen.getByText("0 selected")).toBeTruthy();
  });

  it("does not show a selection error when toggling after a successful add", async () => {
    mockMembers([]);
    const onAddMember = vi.fn().mockResolvedValue(undefined);
    render(modalElement(onAddMember));

    fireEvent.click(screen.getByText("alice"));
    fireEvent.click(screen.getByRole("button", { name: "Add Selected" }));
    await screen.findByText("Added 1 member as viewer.");

    fireEvent.click(screen.getByText("bob"));
    fireEvent.click(screen.getByText("bob"));

    expect(screen.getByText("0 selected")).toBeTruthy();
    expect(screen.queryByText("Select at least one user")).toBeNull();
  });

  it("warns on partial failure and keeps failed users selected", async () => {
    mockMembers([]);
    const onAddMember = vi.fn(async (username: string) => {
      if (username === "bob") throw new Error("boom");
    });
    render(modalElement(onAddMember));

    fireEvent.click(screen.getByText("alice"));
    fireEvent.click(screen.getByText("bob"));
    fireEvent.click(screen.getByRole("button", { name: "Add Selected" }));

    expect(await screen.findByText("Added 1 members. 1 failed: bob")).toBeTruthy();
    expect(screen.getByText("1 selected")).toBeTruthy();
  });

  it("drops users who became members and does not add anyone", async () => {
    mockMembers([]);
    const onAddMember = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(modalElement(onAddMember));

    fireEvent.click(screen.getByText("alice"));
    fireEvent.click(screen.getByText("bob"));

    mockMembers([{ user_id: "u1", username: "alice", role: "viewer" }]);
    rerender(modalElement(onAddMember));
    fireEvent.click(screen.getByRole("button", { name: "Add Selected" }));

    expect(
      await screen.findByText("alice is already a member and was removed from the selection."),
    ).toBeTruthy();
    expect(onAddMember).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByText("1 selected")).toBeTruthy());
  });
});
