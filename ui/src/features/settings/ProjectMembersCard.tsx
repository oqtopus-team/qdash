import { useQueryClient } from "@tanstack/react-query";

import { Select } from "@/components/ui/Select";
import { UserAvatar } from "@/components/ui/UserAvatar";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import {
  getListProjectMembersQueryKey,
  useInviteProjectMember,
  useListProjectMembers,
  useRemoveProjectMember,
  useUpdateProjectMember,
} from "@/client/projects/projects";
import type { MemberResponse, ProjectRole } from "@/schemas";
import { getApiErrorMessage } from "@/lib/utils/apiError";

import { ProjectInviteForm, type ProjectInviteFormData } from "./ProjectInviteForm";
import { roleBadgeClass } from "./projectRoles";

const editableProjectRoles: ProjectRole[] = ["viewer", "editor"];

const editableRoleOptions = editableProjectRoles.map((role) => ({
  value: role,
  label: role.charAt(0).toUpperCase() + role.slice(1),
}));

/** Project member list with owner controls to invite, change roles and remove members. */
export function ProjectMembersCard() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const { currentProject, projectId, isOwner } = useProject();

  const membersQuery = useListProjectMembers(projectId ?? "", {
    query: {
      enabled: !!projectId,
      retry: false,
    },
  });
  const inviteMutation = useInviteProjectMember();
  const updateMutation = useUpdateProjectMember();
  const removeMutation = useRemoveProjectMember();
  const members = membersQuery.data?.data.members ?? [];
  const isMutating =
    inviteMutation.isPending || updateMutation.isPending || removeMutation.isPending;
  const memberMutationError = inviteMutation.error || updateMutation.error || removeMutation.error;
  const memberError = memberMutationError
    ? getApiErrorMessage(memberMutationError, "Failed to update project members")
    : null;

  const refreshMembers = () => {
    if (!projectId) return;
    queryClient.invalidateQueries({
      queryKey: getListProjectMembersQueryKey(projectId),
    });
  };

  // Rejections propagate so the form keeps its values; the alert renders the mutation error.
  const handleInvite = async (data: ProjectInviteFormData) => {
    if (!projectId) return;
    await inviteMutation.mutateAsync({ projectId, data });
    refreshMembers();
  };

  const handleRoleChange = async (member: MemberResponse, role: ProjectRole) => {
    if (!projectId || member.role === role) return;
    try {
      await updateMutation.mutateAsync({
        projectId,
        username: member.username,
        data: { role },
      });
      refreshMembers();
    } catch {
      // The mutation error is rendered from TanStack Query state.
    }
  };

  const handleRemove = async (member: MemberResponse) => {
    if (!projectId) return;
    try {
      await removeMutation.mutateAsync({
        projectId,
        username: member.username,
      });
      refreshMembers();
    } catch {
      // The mutation error is rendered from TanStack Query state.
    }
  };

  return (
    <div className="card bg-base-200 shadow-sm">
      <div className="card-body">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <h2 className="card-title">Project Members</h2>
            <p className="text-sm text-base-content/60">
              {currentProject?.name ?? "Current project"}
            </p>
          </div>
          <div className={`badge ${isOwner ? "badge-secondary" : "badge-ghost"} w-fit`}>
            {isOwner ? "Owner controls" : "Read only"}
          </div>
        </div>

        {!isOwner && (
          <div className="alert alert-info mt-4">
            <span>
              Only the project owner can invite members, remove members, or change Viewer and Editor
              roles.
            </span>
          </div>
        )}

        {isOwner && <ProjectInviteForm onInvite={handleInvite} disabled={isMutating} />}

        {memberError && (
          <div className="alert alert-error mt-4">
            <span>{memberError}</span>
          </div>
        )}

        <div className="mt-4 overflow-x-auto">
          <table className="table table-zebra">
            <thead>
              <tr>
                <th>Username</th>
                <th>Role</th>
                <th>Status</th>
                <th className="text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {membersQuery.isLoading ? (
                <tr>
                  <td colSpan={4} className="py-8 text-center">
                    <span className="loading loading-spinner" />
                  </td>
                </tr>
              ) : members.length === 0 ? (
                <tr>
                  <td colSpan={4} className="py-8 text-center text-base-content/60">
                    No members found
                  </td>
                </tr>
              ) : (
                members.map((member) => {
                  const isProjectOwner = member.role === "owner";
                  const isCurrentUser = member.username === user?.username;
                  return (
                    <tr key={member.username}>
                      <td>
                        <div className="flex items-center gap-2">
                          <UserAvatar username={member.username} size={24} />
                          <span className="font-mono">{member.username}</span>
                        </div>
                      </td>
                      <td>
                        {isOwner && !isProjectOwner ? (
                          <Select
                            className="input-sm w-32 text-xs"
                            aria-label={`Role of ${member.username}`}
                            options={editableRoleOptions}
                            value={member.role}
                            disabled={isMutating}
                            onValueChange={(value) => {
                              const role = editableProjectRoles.find((entry) => entry === value);
                              if (role) handleRoleChange(member, role);
                            }}
                          />
                        ) : (
                          <span className={`badge ${roleBadgeClass(member.role)}`}>
                            {member.role}
                          </span>
                        )}
                      </td>
                      <td>
                        <span className="badge badge-ghost">{member.status}</span>
                      </td>
                      <td className="text-right">
                        {isOwner && !isProjectOwner ? (
                          <button
                            className="btn btn-error btn-ghost btn-sm"
                            disabled={isMutating || isCurrentUser}
                            onClick={() => handleRemove(member)}
                          >
                            Remove
                          </button>
                        ) : (
                          <span className="text-xs text-base-content/50">
                            {isProjectOwner ? "Owner" : "-"}
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className="mt-3 grid gap-2 text-sm text-base-content/60 md:grid-cols-3">
          <p>
            <span className="font-medium text-base-content">Viewer</span> can read project data.
          </p>
          <p>
            <span className="font-medium text-base-content">Editor</span> can run workflows and
            update operational data.
          </p>
          <p>
            <span className="font-medium text-base-content">Owner</span> manages project settings
            and membership.
          </p>
        </div>
      </div>
    </div>
  );
}
