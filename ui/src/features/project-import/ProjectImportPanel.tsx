import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { useForm, useWatch } from "react-hook-form";

import { getListChipsQueryKey } from "@/client/chip/chip";
import {
  getListProjectImportsQueryKey,
  useApplyProjectImport,
  usePreviewProjectImport,
} from "@/client/projects/projects";
import { useToast } from "@/components/ui/Toast";
import { useProject } from "@/contexts/ProjectContext";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { ProjectResponse } from "@/schemas";

import { ProjectImportFields } from "./ProjectImportFields";
import { ProjectImportHistory } from "./ProjectImportHistory";
import { ProjectImportPreview } from "./ProjectImportPreview";
import {
  defaultProjectImportValues,
  projectImportSchema,
  sameImportRequest,
  toImportRequest,
  type ProjectImportFormValues,
} from "./projectImportForm";

/**
 * Settings card that previews and runs a one-way import of chip metadata and calibration
 * parameters from another project into the current one.
 */
export function ProjectImportPanel() {
  const { projectId, projects, canEdit } = useProject();
  if (!projectId) return null;
  // Keyed by the destination, so switching projects drops the form, the preview, and any
  // result that belonged to the previous project.
  return (
    <ProjectImportCard
      key={projectId}
      projectId={projectId}
      projects={projects}
      canEdit={canEdit}
    />
  );
}

interface ProjectImportCardProps {
  projectId: string;
  projects: ProjectResponse[];
  canEdit: boolean;
}

function ProjectImportCard({ projectId, projects, canEdit }: ProjectImportCardProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const form = useForm<ProjectImportFormValues>({
    resolver: zodResolver(projectImportSchema),
    defaultValues: defaultProjectImportValues,
  });
  const values = useWatch({ control: form.control });
  const previewMutation = usePreviewProjectImport();
  const applyMutation = useApplyProjectImport();

  const sourceProjects = projects.filter((project) => project.project_id !== projectId);
  const previewed = previewMutation.variables;
  // A preview describes one destination; never offer it for another, or to a non-editor.
  const previewValid = canEdit && previewed !== undefined && previewed.projectId === projectId;
  const preview = previewValid ? previewMutation.data?.data : undefined;
  const parsed = projectImportSchema.safeParse(values);
  const stale =
    previewed !== undefined &&
    (!parsed.success || !sameImportRequest(toImportRequest(parsed.data), previewed.data));
  const failed = previewMutation.isError || applyMutation.isError;
  const errorMessage = failed
    ? getApiErrorMessage(previewMutation.error ?? applyMutation.error, "The import request failed")
    : null;
  const result =
    applyMutation.variables?.projectId === projectId ? applyMutation.data?.data : undefined;

  const runPreview = async (formValues: ProjectImportFormValues) => {
    if (!canEdit) return;
    applyMutation.reset();
    try {
      await previewMutation.mutateAsync({ projectId, data: toImportRequest(formValues) });
    } catch {
      // The alert renders the mutation error.
    }
  };

  const runImport = async () => {
    if (!previewValid || stale || !previewed || !preview) return;
    try {
      // The token makes the server refuse the import if anything changed since this preview.
      const response = await applyMutation.mutateAsync({
        projectId,
        data: { ...previewed.data, preview_token: preview.preview_token },
      });
      toast.success(`Imported ${response.data.counts.applied_count ?? 0} item(s)`);
    } catch {
      // The alert renders the mutation error.
    } finally {
      // Success or failure, the preview no longer describes the destination: a failed import
      // can still have written values and recorded a failed audit entry.
      previewMutation.reset();
      void queryClient.invalidateQueries({ queryKey: getListProjectImportsQueryKey(projectId) });
      void queryClient.invalidateQueries({ queryKey: getListChipsQueryKey() });
    }
  };

  return (
    <div className="card bg-base-200 shadow-sm">
      <div className="card-body gap-6">
        <div>
          <h2 className="card-title">Import from another project</h2>
          <p className="text-sm text-base-content/70">
            Copy chip metadata and calibration parameters from a project you can view into this one.
            The source project is never changed, and nothing is written to hardware or backend
            configuration. Importing again pulls newer source values.
          </p>
          <p className="mt-2 text-sm text-base-content/70">
            Only the calibration parameters stored in QDash are imported. Shared backend
            configuration, such as qubex-config, and the execution lock of a physical QPU are not
            separated by project.
          </p>
        </div>

        {!canEdit ? (
          <p className="text-sm text-base-content/60">
            Editors and owners of this project can import from other projects.
          </p>
        ) : sourceProjects.length === 0 ? (
          <p className="text-sm text-base-content/60">You have no other project to import from.</p>
        ) : (
          <form
            aria-label="Import from another project"
            className="flex flex-col gap-4"
            onSubmit={form.handleSubmit(runPreview)}
            noValidate
          >
            <ProjectImportFields
              form={form}
              sourceProjects={sourceProjects}
              disabled={previewMutation.isPending || applyMutation.isPending}
            />
            <div className="flex justify-end">
              <button
                type="submit"
                className="btn btn-outline"
                disabled={previewMutation.isPending || applyMutation.isPending}
              >
                {previewMutation.isPending ? "Previewing…" : "Preview"}
              </button>
            </div>
          </form>
        )}

        {errorMessage && (
          <div role="alert" className="alert alert-error alert-soft text-sm">
            {errorMessage}
          </div>
        )}

        {result && (
          <div role="status" className="alert alert-success alert-soft text-sm">
            Imported {result.counts.applied_count ?? 0} item(s) from {result.source_chip_id} into{" "}
            {result.target_chip_id}
            {(result.counts.skipped_count ?? 0) > 0 &&
              `; kept ${result.counts.skipped_count} conflicting destination value(s)`}
            .
          </div>
        )}

        {preview && (
          <ProjectImportPreview
            preview={preview}
            stale={stale}
            importing={applyMutation.isPending}
            onImport={() => void runImport()}
          />
        )}

        <ProjectImportHistory projectId={projectId} projects={projects} />
      </div>
    </div>
  );
}
