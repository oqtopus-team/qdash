"use client";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import type { ProjectListItem, UserListItem } from "@/schemas";

type DeleteUserDialogProps = {
  user: UserListItem;
  isLoading: boolean;
  onClose: () => void;
  onConfirm: () => void;
};

export function DeleteUserDialog({ user, isLoading, onClose, onConfirm }: DeleteUserDialogProps) {
  return (
    <ConfirmDialog
      open
      title="Confirm Delete"
      description={
        <>
          Are you sure you want to delete user <span className="font-medium">{user.username}</span>?
          This action cannot be undone.
        </>
      }
      confirmLabel="Delete"
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onClose()}
      pending={isLoading}
      destructive
    />
  );
}

type BulkDeleteUsersDialogProps = {
  users: UserListItem[];
  isLoading: boolean;
  onClose: () => void;
  onConfirm: () => void;
};

export function BulkDeleteUsersDialog({
  users,
  isLoading,
  onClose,
  onConfirm,
}: BulkDeleteUsersDialogProps) {
  return (
    <ConfirmDialog
      open
      title="Delete Selected Users"
      description={`Delete ${users.length} selected user${users.length !== 1 ? "s" : ""}?`}
      confirmLabel="Delete Users"
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onClose()}
      pending={isLoading}
      destructive
    >
      <p className="mt-2 text-sm text-base-content/60">
        Owned projects and project memberships for these users will also be removed.
      </p>
      <div className="card mt-4 bg-base-200">
        <div className="card-body p-3">
          <div className="text-sm font-medium">Targets</div>
          <ul
            className="flex max-h-40 flex-wrap gap-2 overflow-y-auto"
            aria-label="Users to delete"
          >
            {users.map((user) => (
              <li key={user.username} className="badge badge-ghost font-mono">
                {user.username}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </ConfirmDialog>
  );
}

type DeleteProjectDialogProps = {
  project: ProjectListItem;
  isLoading: boolean;
  onClose: () => void;
  onConfirm: () => void;
};

export function DeleteProjectDialog({
  project,
  isLoading,
  onClose,
  onConfirm,
}: DeleteProjectDialogProps) {
  return (
    <ConfirmDialog
      open
      title="Confirm Delete Project"
      description={
        <>
          Are you sure you want to delete project{" "}
          <span className="font-medium">{project.name}</span>?
        </>
      }
      confirmLabel="Delete"
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onClose()}
      pending={isLoading}
      destructive
    >
      <p className="mt-2 text-sm text-base-content/60">
        This will also remove all project memberships. This action cannot be undone.
      </p>
    </ConfirmDialog>
  );
}
