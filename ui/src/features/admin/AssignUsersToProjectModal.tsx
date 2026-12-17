import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useController, useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import type { ProjectListItem, ProjectRole, UserListItem } from "@/schemas";

import { useListProjectMembersAdmin } from "@/client/admin/admin";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

/** Props for the bulk project assignment modal. */
type AssignUsersToProjectModalProps = {
  users: UserListItem[];
  projects: ProjectListItem[];
  onClose: () => void;
  onAssign: (projectId: string, role: ProjectRole, usernames: string[]) => Promise<void>;
  isLoading: boolean;
  error: Error | unknown | null;
};

const assignUsersSchema = z.object({
  projectId: z.string().min(1, "Select a project"),
  role: z.enum(["viewer", "editor"]),
});

type AssignUsersFormInput = z.input<typeof assignUsersSchema>;
type AssignUsersFormData = z.output<typeof assignUsersSchema>;

/** Modal for assigning the selected users to one project with a single role. */
export function AssignUsersToProjectModal({
  users,
  projects,
  onClose,
  onAssign,
  isLoading,
  error,
}: AssignUsersToProjectModalProps) {
  const [projectSearch, setProjectSearch] = useState("");
  const {
    register,
    handleSubmit,
    control,
    setError,
    setValue,
    formState: { errors, isSubmitting },
  } = useForm<AssignUsersFormInput, unknown, AssignUsersFormData>({
    resolver: zodResolver(assignUsersSchema),
    defaultValues: { projectId: "", role: "viewer" },
  });
  const selectedProjectId = useWatch({ control, name: "projectId" });
  const { field: projectField } = useController({ control, name: "projectId" });
  const { data: selectedProjectMembersData, isLoading: selectedProjectMembersLoading } =
    useListProjectMembersAdmin(selectedProjectId, {
      query: { enabled: Boolean(selectedProjectId) },
    });

  const filteredProjects = projects.filter((project) => {
    const normalizedSearch = projectSearch.trim().toLowerCase();
    return (
      normalizedSearch.length === 0 ||
      project.name.toLowerCase().includes(normalizedSearch) ||
      project.owner_username.toLowerCase().includes(normalizedSearch) ||
      project.project_id.toLowerCase().includes(normalizedSearch)
    );
  });
  const selectedProjectMemberUsernames = new Set(
    selectedProjectMembersData?.data?.members.map((member) => member.username) ?? [],
  );
  const assignableUsers = users.filter(
    (user) => !selectedProjectMemberUsernames.has(user.username),
  );
  const alreadyAssignedUsers = users.filter((user) =>
    selectedProjectMemberUsernames.has(user.username),
  );

  /** Assigns the non-member users, using the loaded members of the chosen project. */
  const assignUsers = async ({ projectId, role }: AssignUsersFormData) => {
    if (users.length === 0) {
      setError("root", { message: "No users selected" });
      return;
    }

    if (assignableUsers.length === 0) {
      setError("projectId", { message: "All selected users are already members of this project" });
      return;
    }

    await onAssign(
      projectId,
      role,
      assignableUsers.map((user) => user.username),
    );
    onClose();
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !isLoading && onClose()}>
      <DialogContent className="max-w-4xl max-h-[90vh] p-4 sm:p-6">
        <DialogTitle>Assign Users To Project</DialogTitle>
        <DialogDescription className="text-sm text-base-content/60 mb-4">
          Add the selected users to one project with the same role in a single action.
        </DialogDescription>

        {errors.root && (
          <div className="alert alert-error mb-4">
            <span>{errors.root.message}</span>
          </div>
        )}

        {!!error && (
          <div className="alert alert-error mb-4">
            <span>
              {error instanceof Error && error.message ? error.message : "Failed to assign users"}
            </span>
          </div>
        )}

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="card bg-base-100 shadow-sm">
            <div className="card-body p-4">
              <div className="flex items-center justify-between gap-2">
                <h4 className="font-medium">Selected users</h4>
                <span className="badge badge-ghost">{users.length}</span>
              </div>
              <div className="flex flex-wrap gap-2 max-h-32 overflow-y-auto">
                {users.map((u) => (
                  <span key={u.username} className="badge badge-ghost font-mono">
                    {u.username}
                  </span>
                ))}
              </div>

              {selectedProjectId && (
                <div className="stats stats-vertical sm:stats-horizontal w-full bg-base-200">
                  <div className="stat py-2 px-3">
                    <div className="stat-title text-xs">Will add</div>
                    <div className="stat-value">
                      {selectedProjectMembersLoading ? "-" : assignableUsers.length}
                    </div>
                  </div>
                  <div className="stat py-2 px-3">
                    <div className="stat-title text-xs">Already member</div>
                    <div className="stat-value">
                      {selectedProjectMembersLoading ? "-" : alreadyAssignedUsers.length}
                    </div>
                  </div>
                </div>
              )}

              {selectedProjectId &&
                alreadyAssignedUsers.length > 0 &&
                !selectedProjectMembersLoading && (
                  <div className="rounded-lg bg-base-200 p-3">
                    <div className="mb-2 text-sm font-medium">Skipped (already members)</div>
                    <div className="flex flex-wrap gap-2">
                      {alreadyAssignedUsers.map((u) => (
                        <span key={u.username} className="badge badge-outline font-mono">
                          {u.username}
                        </span>
                      ))}
                    </div>
                  </div>
                )}

              <div className="form-control">
                <label className="label" htmlFor="assign-role">
                  <span className="label-text font-medium">Role</span>
                </label>
                <select
                  id="assign-role"
                  className="select select-bordered w-full"
                  {...register("role")}
                >
                  <option value="viewer">Viewer</option>
                  <option value="editor">Editor</option>
                </select>
              </div>
            </div>
          </div>

          <div className="card bg-base-100 shadow-sm">
            <div className="card-body p-4">
              <h4 className="font-medium">Target project</h4>
              <label className="input input-bordered flex items-center gap-2">
                <input
                  type="text"
                  className="grow"
                  value={projectSearch}
                  onChange={(event) => setProjectSearch(event.target.value)}
                  placeholder="Search project name, owner, or project ID"
                  aria-label="Search projects"
                />
              </label>

              <div className="max-h-[22rem] overflow-y-auto rounded-lg border border-base-300">
                {filteredProjects.length === 0 ? (
                  <div className="p-6 text-center text-sm text-base-content/60">
                    No projects match the current search.
                  </div>
                ) : (
                  <div
                    role="radiogroup"
                    aria-label="Projects"
                    aria-invalid={Boolean(errors.projectId)}
                    aria-describedby={errors.projectId ? "assign-project-error" : undefined}
                  >
                    <ul className="divide-y divide-base-300">
                      {filteredProjects.map((project, index) => (
                        <li key={project.project_id}>
                          <label className="choice-field gap-3 p-3 hover:bg-base-200">
                            <input
                              type="radio"
                              ref={index === 0 ? projectField.ref : undefined}
                              className="radio radio-sm"
                              name="assign-project"
                              value={project.project_id}
                              checked={selectedProjectId === project.project_id}
                              onChange={() =>
                                setValue("projectId", project.project_id, {
                                  shouldValidate: errors.projectId !== undefined,
                                })
                              }
                            />
                            <div className="min-w-0 flex-1">
                              <div className="font-medium">{project.name}</div>
                              <div className="text-sm text-base-content/70">
                                Owner: <span className="font-mono">{project.owner_username}</span>
                              </div>
                              <div className="text-xs text-base-content/50">
                                {project.member_count} members · {project.project_id}
                              </div>
                            </div>
                          </label>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
              {errors.projectId && (
                <p id="assign-project-error" className="text-sm text-error">
                  {errors.projectId.message}
                </p>
              )}
            </div>
          </div>
        </div>

        <div className="modal-action">
          <button type="button" className="btn" onClick={onClose} disabled={isLoading}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleSubmit(assignUsers)}
            disabled={isLoading || isSubmitting || selectedProjectMembersLoading}
          >
            {isLoading || selectedProjectMembersLoading ? (
              <span className="loading loading-spinner loading-sm" />
            ) : (
              "Assign Users"
            )}
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
