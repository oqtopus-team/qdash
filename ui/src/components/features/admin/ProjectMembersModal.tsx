"use client";

import { useState } from "react";

import type { MemberItem, ProjectListItem, ProjectRole, UserListItem } from "@/schemas";

import { useListProjectMembersAdmin } from "@/client/admin/admin";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { UserAvatar } from "@/components/ui/UserAvatar";

/** Dialog for listing, adding, and removing members of one project. */
export function MembersModal({
  project,
  users,
  onClose,
  onAddMember,
  onRemoveMember,
  isRemovingMember,
  addMemberError,
}: {
  project: ProjectListItem;
  users: UserListItem[];
  onClose: () => void;
  onAddMember: (username: string, role: ProjectRole) => Promise<void>;
  onRemoveMember: (username: string) => Promise<void>;
  isRemovingMember: boolean;
  addMemberError: Error | unknown | null;
}) {
  const [candidateSearch, setCandidateSearch] = useState("");
  const [selectedCandidateUsernames, setSelectedCandidateUsernames] = useState<string[]>([]);
  const [selectedRole, setSelectedRole] = useState<ProjectRole>("viewer");
  const [removingUsername, setRemovingUsername] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [membersFeedback, setMembersFeedback] = useState<{
    tone: "success" | "warning" | "error";
    message: string;
  } | null>(null);
  const [isBulkAdding, setIsBulkAdding] = useState(false);

  // Fetch members for this project
  const {
    data: membersData,
    isLoading: membersLoading,
    refetch,
  } = useListProjectMembersAdmin(project.project_id);

  const members = membersData?.data?.members || [];

  // Filter out users who are already members
  const availableUsers = users.filter(
    (u) => !members.some((m: MemberItem) => m.username === u.username),
  );
  const filteredAvailableUsers = availableUsers.filter((userItem) => {
    const normalizedSearch = candidateSearch.trim().toLowerCase();
    return (
      normalizedSearch.length === 0 ||
      userItem.username.toLowerCase().includes(normalizedSearch) ||
      (userItem.display_name ?? "").toLowerCase().includes(normalizedSearch) ||
      (userItem.organization ?? "").toLowerCase().includes(normalizedSearch)
    );
  });
  const allFilteredCandidatesSelected =
    filteredAvailableUsers.length > 0 &&
    filteredAvailableUsers.every((userItem) =>
      selectedCandidateUsernames.includes(userItem.username),
    );

  const handleToggleCandidate = (username: string) => {
    setSelectedCandidateUsernames((current) =>
      current.includes(username)
        ? current.filter((item) => item !== username)
        : [...current, username],
    );
  };

  const handleToggleAllCandidates = () => {
    if (allFilteredCandidatesSelected) {
      setSelectedCandidateUsernames((current) =>
        current.filter(
          (username) => !filteredAvailableUsers.some((userItem) => userItem.username === username),
        ),
      );
      return;
    }

    setSelectedCandidateUsernames((current) => {
      const next = new Set(current);
      filteredAvailableUsers.forEach((userItem) => next.add(userItem.username));
      return Array.from(next);
    });
  };

  const handleAddMembers = async () => {
    setLocalError(null);
    setMembersFeedback(null);

    if (selectedCandidateUsernames.length === 0) {
      setLocalError("Select at least one user");
      return;
    }

    setIsBulkAdding(true);
    const added: string[] = [];
    const failed: string[] = [];

    try {
      for (const username of selectedCandidateUsernames) {
        try {
          await onAddMember(username, selectedRole);
          added.push(username);
        } catch {
          failed.push(username);
        }
      }

      setSelectedCandidateUsernames((current) =>
        current.filter((username) => !added.includes(username)),
      );
      refetch();
      setMembersFeedback({
        tone: failed.length === 0 ? "success" : added.length > 0 ? "warning" : "error",
        message:
          failed.length === 0
            ? `Added ${added.length} member${added.length !== 1 ? "s" : ""} as ${selectedRole}.`
            : added.length > 0
              ? `Added ${added.length} members. ${failed.length} failed: ${failed.join(", ")}`
              : `Failed to add selected members: ${failed.join(", ")}`,
      });
    } finally {
      setIsBulkAdding(false);
    }
  };

  const handleRemoveMember = async (username: string) => {
    setMembersFeedback(null);
    setRemovingUsername(username);
    await onRemoveMember(username);
    setRemovingUsername(null);
    refetch();
  };

  const getRoleBadgeClass = (role: string) => {
    switch (role) {
      case "owner":
        return "badge-secondary";
      case "editor":
        return "badge-primary";
      case "viewer":
        return "badge-ghost";
      default:
        return "badge-ghost";
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !isBulkAdding && !isRemovingMember && onClose()}>
      <DialogContent className="max-w-5xl max-h-[90vh] p-4 sm:p-6">
        <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <DialogTitle>Members of {project.name}</DialogTitle>
            <DialogDescription className="text-sm text-base-content/60">
              Add multiple users at once and manage memberships in one place.
            </DialogDescription>
          </div>
          <span className="badge badge-ghost self-start sm:self-auto">
            {members.length} member{members.length !== 1 ? "s" : ""}
          </span>
        </div>

        {membersFeedback && (
          <div
            className={`alert mb-4 ${
              membersFeedback.tone === "success"
                ? "alert-success"
                : membersFeedback.tone === "warning"
                  ? "alert-warning"
                  : "alert-error"
            }`}
            role="status"
          >
            <span>{membersFeedback.message}</span>
          </div>
        )}

        {membersLoading ? (
          <div className="flex justify-center py-8">
            <span className="loading loading-spinner loading-lg" />
          </div>
        ) : (
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="card bg-base-100 shadow-sm">
              <div className="card-body p-4">
                <div>
                  <h4 className="font-medium">Current members</h4>
                  <p className="text-sm text-base-content/60">
                    Remove non-owner members from this list.
                  </p>
                </div>

                <div className="overflow-x-auto mt-2">
                  <table className="table table-zebra table-sm">
                    <thead>
                      <tr>
                        <th>Username</th>
                        <th>Role</th>
                        <th className="text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {members.map((member: MemberItem) => (
                        <tr key={member.username}>
                          <td>
                            <div className="flex items-center gap-2">
                              <UserAvatar username={member.username} size={24} />
                              <div className="min-w-0">
                                <div className="font-mono text-sm">{member.username}</div>
                                {member.display_name && (
                                  <div className="text-xs text-base-content/60">
                                    {member.display_name}
                                  </div>
                                )}
                              </div>
                            </div>
                          </td>
                          <td>
                            <span className={`badge badge-sm ${getRoleBadgeClass(member.role)}`}>
                              {member.role}
                            </span>
                          </td>
                          <td className="text-right">
                            {member.role !== "owner" ? (
                              <button
                                className="btn btn-xs btn-ghost btn-error"
                                onClick={() => handleRemoveMember(member.username)}
                                disabled={isRemovingMember && removingUsername === member.username}
                              >
                                {isRemovingMember && removingUsername === member.username ? (
                                  <span className="loading loading-spinner loading-xs" />
                                ) : (
                                  "Remove"
                                )}
                              </button>
                            ) : (
                              <span className="text-xs text-base-content/60">Owner</span>
                            )}
                          </td>
                        </tr>
                      ))}
                      {members.length === 0 && (
                        <tr>
                          <td colSpan={3} className="text-center text-base-content/60">
                            No members found
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <div className="card bg-base-100 shadow-sm">
              <div className="card-body p-4">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h4 className="font-medium">Add members</h4>
                    <p className="text-sm text-base-content/60">
                      Search, select multiple, and add them with one role.
                    </p>
                  </div>
                  <span className="badge badge-outline shrink-0">
                    {availableUsers.length} available
                  </span>
                </div>

                {(localError || !!addMemberError) && (
                  <div className="alert alert-error">
                    <span>
                      {localError || (addMemberError as Error)?.message || "Failed to add member"}
                    </span>
                  </div>
                )}

                <label className="input input-bordered flex items-center gap-2">
                  <input
                    type="text"
                    className="grow"
                    value={candidateSearch}
                    onChange={(event) => setCandidateSearch(event.target.value)}
                    placeholder="Search username, display name, organization"
                    aria-label="Search candidates"
                  />
                </label>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="choice-field">
                    <input
                      type="checkbox"
                      className="checkbox checkbox-sm"
                      checked={allFilteredCandidatesSelected}
                      onChange={handleToggleAllCandidates}
                      disabled={filteredAvailableUsers.length === 0}
                    />
                    <span className="text-sm font-medium">Select all in results</span>
                  </label>
                  <span className="text-sm text-base-content/60">
                    {selectedCandidateUsernames.length} selected
                  </span>
                </div>

                <div className="max-h-[22rem] overflow-y-auto rounded-lg border border-base-300">
                  {filteredAvailableUsers.length === 0 ? (
                    <div className="p-6 text-center text-sm text-base-content/60">
                      No available users match the current search.
                    </div>
                  ) : (
                    <ul className="divide-y divide-base-300">
                      {filteredAvailableUsers.map((userItem) => (
                        <li key={userItem.username}>
                          <label className="choice-field gap-3 p-3 hover:bg-base-200">
                            <input
                              type="checkbox"
                              className="checkbox checkbox-sm"
                              checked={selectedCandidateUsernames.includes(userItem.username)}
                              onChange={() => handleToggleCandidate(userItem.username)}
                            />
                            <UserAvatar username={userItem.username} size={24} />
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-mono text-sm">{userItem.username}</span>
                                <span
                                  className={`badge badge-sm ${
                                    userItem.system_role === "admin"
                                      ? "badge-primary"
                                      : "badge-ghost"
                                  }`}
                                >
                                  {userItem.system_role}
                                </span>
                              </div>
                              <div className="text-sm text-base-content/70">
                                {userItem.display_name || "No display name"}
                              </div>
                              <div className="text-xs text-base-content/50">
                                {userItem.organization || "No organization"}
                              </div>
                            </div>
                          </label>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="flex flex-col gap-2 sm:flex-row">
                  <select
                    className="select select-bordered sm:w-40"
                    value={selectedRole}
                    onChange={(event) => setSelectedRole(event.target.value as ProjectRole)}
                    aria-label="Role for new members"
                  >
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                  </select>
                  <button
                    className="btn btn-primary sm:flex-1"
                    onClick={handleAddMembers}
                    disabled={isBulkAdding || selectedCandidateUsernames.length === 0}
                  >
                    {isBulkAdding ? (
                      <span
                        data-icon="inline-start"
                        className="loading loading-spinner loading-sm"
                      />
                    ) : null}
                    Add Selected
                  </button>
                </div>

                <div className="alert alert-info">
                  <span className="text-sm">
                    Viewers can read project data. Editors can also operate workflows, notes, chips,
                    and calibration data.
                  </span>
                </div>
              </div>
            </div>
          </div>
        )}

        <div className="modal-action">
          <button
            type="button"
            className="btn"
            onClick={onClose}
            disabled={isBulkAdding || isRemovingMember}
          >
            Close
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
