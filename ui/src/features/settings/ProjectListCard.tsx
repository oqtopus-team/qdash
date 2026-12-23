import { useState } from "react";
import { Check, Copy, Plus } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";

import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { getGetCurrentUserQueryKey, useSetCurrentUserDefaultProject } from "@/client/auth/auth";
import { useCreateProject } from "@/client/projects/projects";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { copyText } from "@/lib/utils/clipboard";
import { canCreateProjects } from "@/lib/utils/projectAccess";

import { CreateProjectDialog } from "./CreateProjectDialog";
import type { ProjectFormData } from "./projectForm";
import { roleBadgeClass } from "./projectRoles";

/** The user's projects, with switching, the default project, and self-service creation. */
export function ProjectListCard() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const { projects, projectId, switchProject } = useProject();
  const toast = useToast();
  const [createOpen, setCreateOpen] = useState(false);
  const [copiedProjectId, setCopiedProjectId] = useState<string | null>(null);

  const createMutation = useCreateProject();
  const defaultMutation = useSetCurrentUserDefaultProject();
  const allowCreate = canCreateProjects(user);
  const defaultProjectId = user?.default_project_id ?? null;

  const handleCopy = async (id: string) => {
    try {
      await copyText(id);
    } catch {
      toast.error("Failed to copy project ID");
      return;
    }
    setCopiedProjectId(id);
    setTimeout(() => setCopiedProjectId(null), 2000);
  };

  const handleCreate = async (data: ProjectFormData) => {
    const response = await createMutation.mutateAsync({
      data: { name: data.name, description: data.description || null },
    });
    setCreateOpen(false);
    toast.success(`Created ${response.data.name}`);
    // The first project of a user also becomes their default.
    void queryClient.invalidateQueries({ queryKey: getGetCurrentUserQueryKey() });
    switchProject(response.data.project_id);
  };

  const handleSetDefault = async (id: string) => {
    try {
      await defaultMutation.mutateAsync({ data: { project_id: id } });
      await queryClient.invalidateQueries({ queryKey: getGetCurrentUserQueryKey() });
    } catch (error) {
      toast.error(getApiErrorMessage(error, "Failed to set the default project"));
    }
  };

  const openCreate = (open: boolean) => {
    if (open) createMutation.reset();
    setCreateOpen(open);
  };

  return (
    <div className="card bg-base-200 shadow-sm">
      <div className="card-body">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <h2 className="card-title">Projects</h2>
            <p className="text-sm text-base-content/60">
              QDash opens the project in the link, or the one you last used in this browser;
              otherwise it opens your default project. API clients use the default when they name no
              project.
            </p>
          </div>
          {allowCreate && (
            <button
              type="button"
              className="btn btn-primary btn-sm w-fit"
              onClick={() => openCreate(true)}
            >
              <Plus data-icon="inline-start" aria-hidden="true" />
              New project
            </button>
          )}
        </div>

        {projects.length === 0 ? (
          <p className="mt-4 text-sm text-base-content/60">
            {allowCreate
              ? "You are not in any project yet. Create one to get started."
              : "You are not in any project yet. Ask a project owner or administrator to invite you."}
          </p>
        ) : (
          <ul className="mt-4 flex flex-col gap-2" aria-label="Your projects">
            {projects.map((project) => {
              const isCurrent = project.project_id === projectId;
              const isDefault = project.project_id === defaultProjectId;
              const copied = copiedProjectId === project.project_id;
              return (
                <li
                  key={project.project_id}
                  className={`flex flex-col gap-2 rounded-lg border p-3 sm:flex-row sm:items-center ${
                    isCurrent ? "border-primary bg-primary/10" : "border-base-300 bg-base-100"
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate font-medium">{project.name}</span>
                      {project.role && (
                        <span className={`badge badge-sm ${roleBadgeClass(project.role)}`}>
                          {project.role}
                        </span>
                      )}
                      {isDefault && <span className="badge badge-sm badge-outline">Default</span>}
                      {isCurrent && <span className="badge badge-sm badge-primary">Current</span>}
                    </div>
                    <div className="font-mono text-xs text-base-content/60 break-all">
                      {project.project_id}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {!isCurrent && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-xs"
                        onClick={() => switchProject(project.project_id)}
                        aria-label={`Switch to ${project.name}`}
                      >
                        Switch
                      </button>
                    )}
                    {!isDefault && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-xs"
                        disabled={defaultMutation.isPending}
                        onClick={() => handleSetDefault(project.project_id)}
                        aria-label={`Make ${project.name} the default project`}
                      >
                        Set as default
                      </button>
                    )}
                    <button
                      type="button"
                      className={`btn btn-square btn-ghost btn-xs ${copied ? "btn-success" : ""}`}
                      onClick={() => handleCopy(project.project_id)}
                      aria-label={`Copy the ID of ${project.name}`}
                      title="Copy project ID"
                    >
                      {copied ? (
                        <Check className="h-3 w-3" aria-hidden="true" />
                      ) : (
                        <Copy className="h-3 w-3" aria-hidden="true" />
                      )}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {allowCreate && (
          <CreateProjectDialog
            open={createOpen}
            onOpenChange={openCreate}
            onCreate={handleCreate}
            error={
              createMutation.error
                ? getApiErrorMessage(createMutation.error, "Failed to create the project")
                : null
            }
          />
        )}
      </div>
    </div>
  );
}
