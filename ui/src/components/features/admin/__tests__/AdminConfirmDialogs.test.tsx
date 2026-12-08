import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  BulkDeleteUsersDialog,
  DeleteProjectDialog,
  DeleteUserDialog,
} from "@/components/features/admin/AdminConfirmDialogs";
import type { ProjectListItem, UserListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const alice: UserListItem = { user_id: "u1", username: "alice" };
const bob: UserListItem = { user_id: "u2", username: "bob" };
const project: ProjectListItem = {
  project_id: "p1",
  name: "Lab A",
  owner_user_id: "u1",
  owner_username: "alice",
};

afterEach(() => cleanup());

describe("DeleteUserDialog", () => {
  it("names the user and confirms, cancels, or closes on Escape", async () => {
    const onClose = vi.fn();
    const onConfirm = vi.fn();
    render(
      <DeleteUserDialog user={alice} isLoading={false} onClose={onClose} onConfirm={onConfirm} />,
    );

    const dialog = screen.getByRole("dialog", { name: "Confirm Delete" });
    expect(dialog).toHaveAccessibleDescription(/delete user alice/);
    expect(dialog.contains(document.activeElement)).toBe(true);
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(onConfirm).toHaveBeenCalledOnce();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("locks the dialog while the deletion is pending", () => {
    const onClose = vi.fn();
    render(<DeleteUserDialog user={alice} isLoading onClose={onClose} onConfirm={vi.fn()} />);

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe("BulkDeleteUsersDialog", () => {
  it("lists every target user", async () => {
    const onConfirm = vi.fn();
    render(
      <BulkDeleteUsersDialog
        users={[alice, bob]}
        isLoading={false}
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Delete Selected Users" });
    expect(dialog).toHaveAccessibleDescription("Delete 2 selected users?");
    expect(
      within(within(dialog).getByRole("list", { name: "Users to delete" }))
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["alice", "bob"]);
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete Users" }));
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("ignores Escape while pending", () => {
    const onClose = vi.fn();
    render(
      <BulkDeleteUsersDialog users={[alice]} isLoading onClose={onClose} onConfirm={vi.fn()} />,
    );

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Delete Users" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe("DeleteProjectDialog", () => {
  it("names the project and closes on Escape when idle", async () => {
    const onClose = vi.fn();
    render(
      <DeleteProjectDialog
        project={project}
        isLoading={false}
        onClose={onClose}
        onConfirm={vi.fn()}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Confirm Delete Project" });
    expect(dialog).toHaveAccessibleDescription(/delete project Lab A/);
    expect(dialog).toHaveTextContent("This will also remove all project memberships.");
    await expectNoA11yViolations();

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("locks the dialog while pending", () => {
    const onClose = vi.fn();
    render(
      <DeleteProjectDialog project={project} isLoading onClose={onClose} onConfirm={vi.fn()} />,
    );

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Delete" })).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
  });
});
