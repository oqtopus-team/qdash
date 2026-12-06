"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import type { MemberItem, ProjectListItem, ProjectRole, UserListItem } from "@/schemas";

import { useListProjectMembersAdmin } from "@/client/admin/admin";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { UserAvatar } from "@/components/ui/UserAvatar";

/** Props for the project members modal. */
type MembersModalProps = {
  project: ProjectListItem;
  users: UserListItem[];
  onClose: () => void;
  onAddMember: (username: string, role: ProjectRole) => Promise<void>;
  onRemoveMember: (username: string) => Promise<void>;
  isRemovingMember: boolean;
  addMemberError: Error | unknown | null;
};

const addMembersSchema = z.object({
  usernames: z.array(z.string()).min(1, "Select at least one user"),
  role: z.enum(["viewer", "editor"]),
});

type AddMembersFormInput = z.input<typeof addMembersSchema>;
type AddMembersFormData = z.output<typeof addMembersSchema>;

/** Modal for listing, removing, and bulk-adding members of a project. */
export function MembersModal({
  project,
  users,
  onClose,
  onAddMember,
  onRemoveMember,
  isRemovingMember,
  addMemberError,
}: MembersModalProps) {
  const [candidateSearch, setCandidateSearch] = useState("");
  const [removingUsername, setRemovingUsername] = useState<string | null>(null);
  const [membersFeedback, setMembersFeedback] = useState<{
    tone: "success" | "warning" | "error";
    message: string;
  } | null>(null);
  const [isBulkAdding, setIsBulkAdding] = useState(false);
  const {
    register,
    handleSubmit,
    control,
    getValues,
    setValue,
    setError,
    formState: { errors, isSubmitting },
  } = useForm<AddMembersFormInput, unknown, AddMembersFormData>({
    resolver: zodResolver(addMembersSchema),
    defaultValues: { usernames: [], role: "viewer" },
  });
  const selectedCandidateUsernames = useWatch({ control, name: "usernames" });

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

  /** Updates the selection and re-checks it only while a selection error is shown. */
  const updateSelection = (next: string[]) => {
    setValue("usernames", next, { shouldValidate: errors.usernames !== undefined });
  };

  /** Adds or removes one candidate from the selection. */
  const handleToggleCandidate = (username: string) => {
    updateSelection(
      selectedCandidateUsernames.includes(username)
        ? selectedCandidateUsernames.filter((item) => item !== username)
        : [...selectedCandidateUsernames, username],
    );
  };

  /** Selects or clears every candidate in the current search results. */
  const handleToggleAllCandidates = () => {
    if (allFilteredCandidatesSelected) {
      updateSelection(
        selectedCandidateUsernames.filter(
          (username) => !filteredAvailableUsers.some((userItem) => userItem.username === username),
        ),
      );
      return;
    }

    const next = new Set(selectedCandidateUsernames);
    filteredAvailableUsers.forEach((userItem) => next.add(userItem.username));
    updateSelection(Array.from(next));
  };

  /** Adds the validated selection, rejecting users who have become members since loading. */
  const addMembers = async ({ usernames, role }: AddMembersFormData) => {
    const stale = usernames.filter((username) =>
      members.some((member: MemberItem) => member.username === username),
    );
    if (stale.length > 0) {
      setValue(
        "usernames",
        usernames.filter((username) => !stale.includes(username)),
      );
      setError("usernames", {
        message:
          stale.length === 1
            ? `${stale[0]} is already a member and was removed from the selection.`
            : `${stale.join(", ")} are already members and were removed from the selection.`,
      });
      return;
    }

    setIsBulkAdding(true);
    const added: string[] = [];
    const failed: string[] = [];

    try {
      for (const username of usernames) {
        try {
          await onAddMember(username, role);
          added.push(username);
        } catch {
          failed.push(username);
        }
      }

      setValue(
        "usernames",
        getValues("usernames").filter((username) => !added.includes(username)),
      );
      refetch();
      setMembersFeedback({
        tone: failed.length === 0 ? "success" : added.length > 0 ? "warning" : "error",
        message:
          failed.length === 0
            ? `Added ${added.length} member${added.length !== 1 ? "s" : ""} as ${role}.`
            : added.length > 0
              ? `Added ${added.length} members. ${failed.length} failed: ${failed.join(", ")}`
              : `Failed to add selected members: ${failed.join(", ")}`,
      });
    } finally {
      setIsBulkAdding(false);
    }
  };

  /** Clears the previous feedback and submits the add-members form. */
  const handleAddMembers = () => {
    setMembersFeedback(null);
    return handleSubmit(addMembers)();
  };

  /** Removes a member and refreshes the member list. */
  const handleRemoveMember = async (username: string) => {
    setMembersFeedback(null);
    setRemovingUsername(username);
    await onRemoveMember(username);
    setRemovingUsername(null);
    refetch();
  };

  /** Returns the badge class for a project role. */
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

                {!!addMemberError && (
                  <div className="alert alert-error">
                    <span>
                      {addMemberError instanceof Error && addMemberError.message
                        ? addMemberError.message
                        : "Failed to add member"}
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
                      aria-invalid={Boolean(errors.usernames)}
                      aria-describedby={errors.usernames ? "members-usernames-error" : undefined}
                      disabled={filteredAvailableUsers.length === 0}
                    />
                    <span className="text-sm font-medium">Select all in results</span>
                  </label>
                  <span className="text-sm text-base-content/60">
                    {selectedCandidateUsernames.length} selected
                  </span>
                </div>

                <div
                  role="group"
                  aria-label="Candidates"
                  aria-describedby={errors.usernames ? "members-usernames-error" : undefined}
                  className="max-h-[22rem] overflow-y-auto rounded-lg border border-base-300"
                >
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
                {errors.usernames && (
                  <p id="members-usernames-error" className="text-sm text-error">
                    {errors.usernames.message}
                  </p>
                )}

                <div className="flex flex-col gap-2 sm:flex-row">
                  <select
                    className="select select-bordered sm:w-40"
                    aria-label="Role for new members"
                    {...register("role")}
                  >
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                  </select>
                  <button
                    className="btn btn-primary sm:flex-1"
                    onClick={handleAddMembers}
                    disabled={isBulkAdding || isSubmitting}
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
