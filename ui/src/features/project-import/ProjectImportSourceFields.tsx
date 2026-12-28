import type { UseFormReturn } from "react-hook-form";
import { useController } from "react-hook-form";

import type { ProjectResponse } from "@/schemas";

import { FieldError } from "./FieldError";
import type { ProjectImportFormValues } from "./projectImportForm";
import type { ProjectImportSource } from "./useProjectImportSource";

interface ProjectImportSourceFieldsProps {
  form: UseFormReturn<ProjectImportFormValues>;
  /** Projects the user can read, other than the destination. */
  sourceProjects: ProjectResponse[];
  source: ProjectImportSource;
  disabled: boolean;
}

function chipPlaceholder({
  sourceProjectId,
  chipIds,
  chipsLoading,
  chipsError,
}: ProjectImportSource) {
  if (chipsLoading) return "Loading chips…";
  if (sourceProjectId !== "" && !chipsError && chipIds.length === 0) return "No chips available";
  return "Select a chip";
}

/** Another project and one of its chips, for an import within this deployment. */
export function ProjectImportSourceFields({
  form,
  sourceProjects,
  source,
  disabled,
}: ProjectImportSourceFieldsProps) {
  const { control, setValue } = form;
  const project = useController({ control, name: "sourceProjectId" });
  const chip = useController({ control, name: "sourceChipId" });
  const { sourceProjectId, sourceChipId, chipIds, chipsLoading, chipsError } = source;
  // An automatic selection answers an earlier "choose" error without a change event.
  const projectError = sourceProjectId === "" ? project.fieldState.error?.message : undefined;
  const chipError = sourceChipId === "" ? chip.fieldState.error?.message : undefined;

  return (
    <fieldset className="grid gap-4 md:grid-cols-2" disabled={disabled}>
      <legend className="sr-only">Import source</legend>
      <div className="min-w-0">
        <label className="label text-sm font-medium" htmlFor="project-import-source-project">
          Source project
        </label>
        <select
          {...project.field}
          id="project-import-source-project"
          className={`select select-bordered w-full ${projectError ? "select-error" : ""}`}
          aria-invalid={Boolean(projectError)}
          aria-describedby={projectError ? "project-import-source-project-error" : undefined}
          value={sourceProjectId}
          onChange={(event) => {
            project.field.onChange(event);
            setValue("sourceChipId", "");
          }}
        >
          {(sourceProjectId === "" || sourceProjects.length > 1) && (
            <option value="">Select a project</option>
          )}
          {sourceProjects.map((option) => (
            <option key={option.project_id} value={option.project_id}>
              {option.name}
            </option>
          ))}
        </select>
        <FieldError id="project-import-source-project-error" message={projectError} />
      </div>

      <div className="min-w-0">
        <label className="label text-sm font-medium" htmlFor="project-import-source-chip">
          Source chip
        </label>
        <select
          {...chip.field}
          id="project-import-source-chip"
          className={`select select-bordered w-full ${chipError ? "select-error" : ""}`}
          aria-invalid={Boolean(chipError)}
          aria-describedby={chipError ? "project-import-source-chip-error" : undefined}
          disabled={sourceProjectId === "" || chipsLoading}
          value={sourceChipId}
        >
          {(sourceChipId === "" || chipIds.length > 1) && (
            <option value="">{chipPlaceholder(source)}</option>
          )}
          {chipIds.map((chipId) => (
            <option key={chipId} value={chipId}>
              {chipId}
            </option>
          ))}
        </select>
        <FieldError id="project-import-source-chip-error" message={chipError} />
        {chipsError && (
          <p role="alert" className="mt-1 text-sm text-error">
            Could not load the source project's chips.
          </p>
        )}
      </div>
    </fieldset>
  );
}

type ImportSourceKind = ProjectImportFormValues["sourceKind"];

interface ProjectImportSourceKindFieldProps {
  value: ImportSourceKind;
  onChange: (kind: ImportSourceKind) => void;
  /** Whether the user can read another project to import from. */
  hasSourceProjects: boolean;
  disabled: boolean;
}

/** Whether the import reads from another project or from an uploaded ZIP file. */
export function ProjectImportSourceKindField({
  value,
  onChange,
  hasSourceProjects,
  disabled,
}: ProjectImportSourceKindFieldProps) {
  const options = [
    { kind: "project", label: "Another project", disabled: !hasSourceProjects },
    { kind: "archive", label: "ZIP file", disabled: false },
  ] as const;

  return (
    <fieldset
      className="flex flex-col gap-2"
      disabled={disabled}
      aria-describedby={hasSourceProjects ? undefined : "project-import-no-source-projects"}
    >
      <legend className="mb-2 text-sm font-medium">Source</legend>
      <div className="flex flex-wrap gap-x-6 gap-y-2">
        {options.map((option) => (
          <label key={option.kind} className="choice-field text-sm">
            <input
              type="radio"
              name="project-import-source-kind"
              className="radio radio-sm"
              value={option.kind}
              checked={value === option.kind}
              disabled={option.disabled}
              onChange={() => onChange(option.kind)}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
      {!hasSourceProjects && (
        <p id="project-import-no-source-projects" className="text-xs text-base-content/60">
          You have no other project to import from.
        </p>
      )}
    </fieldset>
  );
}
