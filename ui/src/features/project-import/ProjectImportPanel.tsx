import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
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

import { ProjectImportAdvancedOptions } from "./ProjectImportAdvancedOptions";
import { ProjectImportHistory } from "./ProjectImportHistory";
import { ProjectImportPreview } from "./ProjectImportPreview";
import { ProjectImportSourceFields } from "./ProjectImportSourceFields";
import {
  defaultProjectImportValues,
  hasAdvancedOptionError,
  projectImportSchema,
  sameImportRequest,
  toImportRequest,
  type ProjectImportFormValues,
} from "./projectImportForm";
import { useProjectImportSource } from "./useProjectImportSource";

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
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const previewMutation = usePreviewProjectImport();
  const applyMutation = useApplyProjectImport();

  const sourceProjects = projects.filter((project) => project.project_id !== projectId);
  const source = useProjectImportSource(form.control, sourceProjects);
  const { sourceProjectId, sourceChipId } = source;
  const values = { ...useWatch({ control: form.control }), sourceProjectId, sourceChipId };
  const projectName = (id: string) =>
    projects.find((project) => project.project_id === id)?.name ?? id;
  const busy = previewMutation.isPending || applyMutation.isPending;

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

  const submitPreview = (event: FormEvent<HTMLFormElement>) => {
    // Commit the source the form shows, which may be an automatic selection.
    form.setValue("sourceProjectId", sourceProjectId);
    form.setValue("sourceChipId", sourceChipId);
    void form.handleSubmit(runPreview, (errors) => {
      if (hasAdvancedOptionError(errors)) setAdvancedOpen(true);
    })(event);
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
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="card-title">Import calibration data</h2>
            <span className="badge badge-outline h-auto max-w-full break-words">
              Destination: {projectName(projectId)}
            </span>
          </div>
          <p className="mt-2 text-sm text-base-content/70">
            By default, this copies chip metadata and all calibration parameters to the same chip ID
            and skips conflicting destination values; it copies QDash calibration data only, not
            hardware or backend configuration.
          </p>
          <p className="mt-2 text-xs text-base-content/60">
            Shared backend configuration, such as qubex-config, and the execution lock of a physical
            QPU are not separated by project.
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
            aria-label="Import calibration data"
            className="flex flex-col gap-4"
            onSubmit={submitPreview}
            noValidate
          >
            <ProjectImportSourceFields
              form={form}
              sourceProjects={sourceProjects}
              source={source}
              disabled={busy}
            />
            <ProjectImportAdvancedOptions
              form={form}
              expanded={advancedOpen}
              onToggle={() => setAdvancedOpen((open) => !open)}
              disabled={busy}
            />
            <div className="flex justify-end">
              <button
                type="submit"
                className={`btn w-full sm:w-auto ${preview ? "btn-outline" : "btn-primary"}`}
                disabled={busy}
              >
                {previewMutation.isPending ? "Previewing…" : "Preview import"}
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
            key={preview.preview_token}
            preview={preview}
            sourceProjectName={projectName(preview.source_project_id)}
            destinationProjectName={projectName(preview.destination_project_id)}
            stale={stale}
            importing={applyMutation.isPending}
            onImport={() => void runImport()}
          />
        )}

        <ProjectImportHistory
          projectId={projectId}
          projectName={projectName}
          defaultExpanded={!canEdit}
        />
      </div>
    </div>
  );
}
