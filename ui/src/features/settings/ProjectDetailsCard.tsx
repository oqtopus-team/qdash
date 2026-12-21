import { useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { Trash2 } from "lucide-react";
import { useForm } from "react-hook-form";
import { useQueryClient } from "@tanstack/react-query";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import {
  getListProjectsQueryKey,
  useDeleteProject,
  useUpdateProject,
  type ListProjectsQueryResult,
} from "@/client/projects/projects";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { ProjectResponse } from "@/schemas";

import { projectFormSchema, type ProjectFormData, type ProjectFormInput } from "./projectForm";

interface ProjectDetailsFormProps {
  project: ProjectResponse;
  isDefault: boolean;
}

/** Owner form that renames, describes, and deletes the current project. */
function ProjectDetailsForm({ project, isDefault }: ProjectDetailsFormProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const updateMutation = useUpdateProject();
  const deleteMutation = useDeleteProject();

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting, isDirty },
  } = useForm<ProjectFormInput, unknown, ProjectFormData>({
    resolver: zodResolver(projectFormSchema),
    values: { name: project.name, description: project.description ?? "" },
  });

  const refreshProjects = () =>
    queryClient.invalidateQueries({ queryKey: getListProjectsQueryKey() });

  const save = async (data: ProjectFormData) => {
    try {
      await updateMutation.mutateAsync({
        projectId: project.project_id,
        data: { name: data.name, description: data.description },
      });
      await refreshProjects();
      toast.success("Project saved");
    } catch {
      // The alert renders the mutation error.
    }
  };

  const remove = async () => {
    try {
      await deleteMutation.mutateAsync({ projectId: project.project_id });
      setConfirmDelete(false);
      toast.success(`Deleted ${project.name}`);
      // Drop the project from the cache first: the refetch swallows its own failure, and the
      // project context falls back to another project once the list no longer has this one.
      queryClient.setQueryData<ListProjectsQueryResult>(getListProjectsQueryKey(), (cached) =>
        cached
          ? {
              ...cached,
              data: {
                ...cached.data,
                projects: cached.data.projects.filter((p) => p.project_id !== project.project_id),
              },
            }
          : cached,
      );
      await refreshProjects();
    } catch (error) {
      setConfirmDelete(false);
      toast.error(getApiErrorMessage(error, "Failed to delete the project"));
    }
  };

  return (
    <>
      <form className="mt-4 flex flex-col gap-4" onSubmit={handleSubmit(save)} noValidate>
        <div className="flex flex-col gap-1">
          <label className="text-sm font-medium" htmlFor="project-details-name">
            Name
          </label>
          <input
            id="project-details-name"
            className={`input input-bordered w-full max-w-md ${errors.name ? "input-error" : ""}`}
            autoComplete="off"
            aria-invalid={Boolean(errors.name)}
            aria-describedby={errors.name ? "project-details-name-error" : undefined}
            {...register("name")}
          />
          {errors.name && (
            <p id="project-details-name-error" className="text-sm text-error">
              {errors.name.message}
            </p>
          )}
        </div>
        <div className="flex flex-col gap-1">
          <label className="text-sm font-medium" htmlFor="project-details-description">
            Description
          </label>
          <textarea
            id="project-details-description"
            className={`textarea textarea-bordered w-full max-w-xl ${
              errors.description ? "textarea-error" : ""
            }`}
            rows={2}
            aria-invalid={Boolean(errors.description)}
            aria-describedby={errors.description ? "project-details-description-error" : undefined}
            {...register("description")}
          />
          {errors.description && (
            <p id="project-details-description-error" className="text-sm text-error">
              {errors.description.message}
            </p>
          )}
        </div>
        {updateMutation.isError ? (
          <div role="alert" className="alert alert-error text-sm">
            <span>{getApiErrorMessage(updateMutation.error, "Failed to save the project")}</span>
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            className="btn btn-primary btn-sm"
            disabled={!isDirty || isSubmitting}
          >
            Save
          </button>
          <button
            type="button"
            className="btn btn-error btn-ghost btn-sm"
            disabled={isDefault || deleteMutation.isPending}
            aria-describedby={isDefault ? "project-details-delete-hint" : undefined}
            onClick={() => setConfirmDelete(true)}
          >
            <Trash2 data-icon="inline-start" aria-hidden="true" />
            Delete project
          </button>
          {isDefault && (
            <span id="project-details-delete-hint" className="text-xs text-base-content/60">
              This is your default project. Set another default before deleting it.
            </span>
          )}
        </div>
      </form>

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={`Delete ${project.name}?`}
        description="Members lose access to the project at once. This cannot be undone."
        confirmLabel="Delete project"
        pendingLabel="Deleting…"
        onConfirm={remove}
        pending={deleteMutation.isPending}
        destructive
      />
    </>
  );
}

/** Details of the current project; its owner can edit and delete it. */
export function ProjectDetailsCard() {
  const { user } = useAuth();
  const { currentProject, isOwner } = useProject();

  if (!currentProject) return null;

  return (
    <div className="card bg-base-200 shadow-sm">
      <div className="card-body">
        <h2 className="card-title">Current project</h2>
        <p className="text-sm text-base-content/60">
          Owned by <span className="font-mono">{currentProject.owner_username}</span>
        </p>
        {isOwner ? (
          <ProjectDetailsForm
            key={currentProject.project_id}
            project={currentProject}
            isDefault={user?.default_project_id === currentProject.project_id}
          />
        ) : (
          <div className="mt-2 flex flex-col gap-1">
            <span className="font-medium">{currentProject.name}</span>
            {currentProject.description && (
              <span className="text-sm text-base-content/70">{currentProject.description}</span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
