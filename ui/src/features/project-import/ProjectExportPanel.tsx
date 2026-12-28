import { zodResolver } from "@hookform/resolvers/zod";
import { Download } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import { useController, useForm, useWatch } from "react-hook-form";

import { useExportProjectCalibration } from "@/client/projects/projects";
import { useProject } from "@/contexts/ProjectContext";
import { getApiErrorMessage, parseBlobErrorBody } from "@/lib/utils/apiError";
import { downloadFilename, saveBlob } from "@/lib/utils/download";

import { AdvancedOptionsSection } from "./AdvancedOptionsSection";
import { CalibrationSelectionFields } from "./CalibrationSelectionFields";
import { FieldError } from "./FieldError";
import {
  defaultProjectExportValues,
  hasExportOptionError,
  projectExportSchema,
  resolveSourceSelection,
  summarizeParameterSelection,
  toExportRequest,
  type ProjectExportFormValues,
} from "./projectImportForm";
import { useProjectChipIds } from "./useProjectChipIds";

/**
 * Settings card that downloads the calibration data of one chip as a ZIP file, which another
 * QDash deployment can import. Every member of the project can export.
 */
export function ProjectExportPanel() {
  const { projectId, projects } = useProject();
  if (!projectId) return null;
  const name = projects.find((project) => project.project_id === projectId)?.name ?? projectId;
  // Keyed by the project, so switching projects drops the chip, the options, and any error.
  return <ProjectExportCard key={projectId} projectId={projectId} projectName={name} />;
}

function ProjectExportCard({ projectId, projectName }: { projectId: string; projectName: string }) {
  const form = useForm<ProjectExportFormValues>({
    resolver: zodResolver(projectExportSchema),
    defaultValues: defaultProjectExportValues,
  });
  const {
    register,
    control,
    formState: { errors },
  } = form;
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const { mutateAsync: exportCalibration } = useExportProjectCalibration();

  const chip = useController({ control, name: "chipId" });
  const { chipIds, chipsLoading, chipsError } = useProjectChipIds(projectId);
  // The user's choice, or the only chip; derived, so it is committed on submit.
  const chipId = resolveSourceSelection(chip.field.value, chipIds);
  const chipError = chipId === "" ? errors.chipId?.message : undefined;
  const noChips = !chipsLoading && !chipsError && chipIds.length === 0;
  const values = { ...defaultProjectExportValues, ...useWatch({ control }) };

  const download = async (formValues: ProjectExportFormValues) => {
    setErrorMessage(null);
    setDownloading(true);
    try {
      const response = await exportCalibration({ projectId, data: toExportRequest(formValues) });
      saveBlob(
        response.data,
        downloadFilename(response.headers["content-disposition"], `${formValues.chipId}.qdash.zip`),
      );
    } catch (error) {
      setErrorMessage(getApiErrorMessage(await parseBlobErrorBody(error), "The export failed"));
    } finally {
      setDownloading(false);
    }
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    form.setValue("chipId", chipId);
    void form.handleSubmit(download, (invalid) => {
      if (hasExportOptionError(invalid)) setAdvancedOpen(true);
    })(event);
  };

  return (
    <div className="card bg-base-200 shadow-sm">
      <div className="card-body gap-6">
        <div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="card-title">Export calibration data</h2>
            <span className="badge badge-outline h-auto max-w-full break-words">
              Project: {projectName}
            </span>
          </div>
          <p className="mt-2 text-sm text-base-content/70">
            Download one chip's metadata and current calibration parameters as a ZIP file that
            another QDash deployment can import.
          </p>
        </div>

        <form
          aria-label="Export calibration data"
          className="flex flex-col gap-4"
          onSubmit={submit}
          noValidate
        >
          <div className="min-w-0 md:max-w-md">
            <label className="label text-sm font-medium" htmlFor="project-export-chip">
              Chip
            </label>
            <select
              {...chip.field}
              id="project-export-chip"
              className={`select select-bordered w-full ${chipError ? "select-error" : ""}`}
              aria-invalid={Boolean(chipError)}
              aria-describedby={chipError ? "project-export-chip-error" : undefined}
              disabled={downloading || chipIds.length === 0}
              value={chipId}
            >
              {(chipId === "" || chipIds.length > 1) && (
                <option value="">
                  {chipsLoading
                    ? "Loading chips…"
                    : noChips
                      ? "No chips available"
                      : "Select a chip"}
                </option>
              )}
              {chipIds.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>
            <FieldError id="project-export-chip-error" message={chipError} />
            {chipsError && (
              <p role="alert" className="mt-1 text-sm text-error">
                Could not load the project's chips.
              </p>
            )}
          </div>

          <AdvancedOptionsSection
            id="project-export-advanced-options"
            expanded={advancedOpen}
            onToggle={() => setAdvancedOpen((open) => !open)}
            disabled={downloading}
            invalid={hasExportOptionError(errors)}
            customized={summarizeParameterSelection(values)}
            onReset={() =>
              form.reset({ ...defaultProjectExportValues, chipId: form.getValues("chipId") })
            }
          >
            <CalibrationSelectionFields
              idPrefix="project-export"
              fields={{
                includeParameters: register("includeParameters", {
                  deps: ["qids", "couplingIds", "parameterNames"],
                }),
                qids: register("qids"),
                couplingIds: register("couplingIds"),
                parameterNames: register("parameterNames"),
              }}
              errors={errors}
              includeParameters={values.includeParameters}
            />
          </AdvancedOptionsSection>

          <div className="flex justify-end">
            <button
              type="submit"
              className="btn btn-primary w-full sm:w-auto"
              disabled={downloading || chipIds.length === 0}
            >
              {downloading ? (
                <span
                  data-icon="inline-start"
                  className="loading loading-spinner loading-xs"
                  aria-hidden="true"
                />
              ) : (
                <Download data-icon="inline-start" aria-hidden="true" />
              )}
              {downloading ? "Preparing ZIP…" : "Download ZIP"}
            </button>
          </div>
        </form>

        {errorMessage && (
          <div role="alert" className="alert alert-error alert-soft text-sm">
            {errorMessage}
          </div>
        )}
      </div>
    </div>
  );
}
