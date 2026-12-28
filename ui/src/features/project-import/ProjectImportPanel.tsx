import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import type { FormEvent } from "react";
import { useForm, useWatch } from "react-hook-form";

import { useToast } from "@/components/ui/Toast";
import { useProject } from "@/contexts/ProjectContext";
import type { ProjectResponse } from "@/schemas";

import { ProjectImportAdvancedOptions } from "./ProjectImportAdvancedOptions";
import { ProjectImportArchiveField } from "./ProjectImportArchiveField";
import { ProjectImportHistory } from "./ProjectImportHistory";
import { ProjectImportPreview } from "./ProjectImportPreview";
import {
  ProjectImportSourceFields,
  ProjectImportSourceKindField,
} from "./ProjectImportSourceFields";
import {
  defaultProjectImportValues,
  hasAdvancedOptionError,
  projectImportSchema,
  sameImportSelection,
  toImportSelection,
  type ProjectImportFormValues,
} from "./projectImportForm";
import { useProjectImportRun } from "./useProjectImportRun";
import { useProjectImportSource } from "./useProjectImportSource";

/**
 * Settings card that previews and runs a one-way import of chip metadata and calibration
 * parameters from another project or a ZIP file into the current one.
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
  const toast = useToast();
  const sourceProjects = projects.filter((project) => project.project_id !== projectId);
  const hasSourceProjects = sourceProjects.length > 0;
  const form = useForm<ProjectImportFormValues>({
    resolver: zodResolver(projectImportSchema),
    defaultValues: {
      ...defaultProjectImportValues,
      sourceKind: hasSourceProjects ? "project" : "archive",
    },
  });
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const run = useProjectImportRun(projectId);

  const source = useProjectImportSource(form.control, sourceProjects);
  const { sourceProjectId, sourceChipId } = source;
  const watched = useWatch({ control: form.control });
  const sourceKind = hasSourceProjects ? (watched.sourceKind ?? "project") : "archive";
  const projectName = (id: string) =>
    projects.find((project) => project.project_id === id)?.name ?? id;
  const busy = run.pending !== null;

  // Never offer a preview to a non-editor.
  const previewed = canEdit ? run.previewed : null;
  const selection = toImportSelection({ ...watched, sourceKind, sourceProjectId, sourceChipId });
  const stale =
    previewed !== null &&
    (selection === null || !sameImportSelection(selection, previewed.selection));

  const selectSourceKind = (kind: ProjectImportFormValues["sourceKind"]) => {
    form.setValue("sourceKind", kind);
    form.setValue("archiveFile", null);
    form.clearErrors(["sourceProjectId", "sourceChipId", "archiveFile"]);
    run.discard();
  };

  const selectArchiveFile = (file: File | null) => {
    form.setValue("sourceKind", "archive");
    form.setValue("archiveFile", file, { shouldValidate: true });
    run.discard();
  };

  const submitPreview = (event: FormEvent<HTMLFormElement>) => {
    // Commit the source the form shows, which may be an automatic selection.
    form.setValue("sourceKind", sourceKind);
    form.setValue("sourceProjectId", sourceProjectId);
    form.setValue("sourceChipId", sourceChipId);
    void form.handleSubmit(
      async (values) => {
        const submitted = toImportSelection(values);
        if (canEdit && submitted) await run.runPreview(submitted);
      },
      (errors) => {
        if (hasAdvancedOptionError(errors)) setAdvancedOpen(true);
      },
    )(event);
  };

  const runImport = async () => {
    if (!previewed || stale) return;
    const record = await run.runImport();
    if (record) toast.success(`Imported ${record.counts.applied_count ?? 0} item(s)`);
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
            Editors and owners of this project can import from other projects and ZIP files.
          </p>
        ) : (
          <form
            aria-label="Import calibration data"
            className="flex flex-col gap-4"
            onSubmit={submitPreview}
            noValidate
          >
            <ProjectImportSourceKindField
              value={sourceKind}
              onChange={selectSourceKind}
              hasSourceProjects={hasSourceProjects}
              disabled={busy}
            />
            {sourceKind === "archive" ? (
              <ProjectImportArchiveField
                control={form.control}
                onSelect={selectArchiveFile}
                disabled={busy}
              />
            ) : (
              <ProjectImportSourceFields
                form={form}
                sourceProjects={sourceProjects}
                source={source}
                disabled={busy}
              />
            )}
            <ProjectImportAdvancedOptions
              form={form}
              expanded={advancedOpen}
              onToggle={() => setAdvancedOpen((open) => !open)}
              disabled={busy}
            />
            <div className="flex justify-end">
              <button
                type="submit"
                className={`btn w-full sm:w-auto ${previewed ? "btn-outline" : "btn-primary"}`}
                disabled={busy}
              >
                {run.pending === "preview" ? "Previewing…" : "Preview import"}
              </button>
            </div>
          </form>
        )}

        {run.errorMessage && (
          <div role="alert" className="alert alert-error alert-soft text-sm">
            {run.errorMessage}
          </div>
        )}

        {run.result && (
          <div role="status" className="alert alert-success alert-soft text-sm">
            Imported {run.result.counts.applied_count ?? 0} item(s) from {run.result.source_chip_id}{" "}
            into {run.result.target_chip_id}
            {(run.result.counts.skipped_count ?? 0) > 0 &&
              `; kept ${run.result.counts.skipped_count} conflicting destination value(s)`}
            .
          </div>
        )}

        {previewed && (
          <ProjectImportPreview
            key={previewed.preview.preview_token}
            preview={previewed.preview}
            projectName={projectName}
            stale={stale}
            importing={run.pending === "import"}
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
