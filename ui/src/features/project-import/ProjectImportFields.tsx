import type { UseFormReturn } from "react-hook-form";
import { useWatch } from "react-hook-form";

import { useListChips } from "@/client/chip/chip";
import type { ProjectResponse } from "@/schemas";

import type { ProjectImportFormValues } from "./projectImportForm";

interface ProjectImportFieldsProps {
  form: UseFormReturn<ProjectImportFormValues>;
  /** Projects the user can read, other than the destination. */
  sourceProjects: ProjectResponse[];
  disabled: boolean;
}

function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) return null;
  return (
    <p id={id} className="mt-1 text-sm text-error">
      {message}
    </p>
  );
}

/** Source, selection, and conflict-policy fields of the project import form. */
export function ProjectImportFields({ form, sourceProjects, disabled }: ProjectImportFieldsProps) {
  const {
    register,
    setValue,
    control,
    formState: { errors },
  } = form;
  const sourceProjectId = useWatch({ control, name: "sourceProjectId" });
  const includeParameters = useWatch({ control, name: "includeParameters" });

  // /chips reads the project from X-Project-Id, so the key must carry the source project.
  const chipsQuery = useListChips({
    query: {
      queryKey: ["/chips", "project-import-source", sourceProjectId],
      enabled: sourceProjectId !== "",
      retry: false,
    },
    request: { headers: { "X-Project-Id": sourceProjectId } },
  });
  const sourceChips = chipsQuery.data?.data.chips ?? [];
  const sourceProject = register("sourceProjectId");

  return (
    <fieldset className="grid gap-4 md:grid-cols-2" disabled={disabled}>
      <legend className="sr-only">Import source and selection</legend>
      <div>
        <label className="label text-sm font-medium" htmlFor="project-import-source-project">
          Source project
        </label>
        <select
          id="project-import-source-project"
          className={`select select-bordered w-full ${errors.sourceProjectId ? "select-error" : ""}`}
          aria-invalid={Boolean(errors.sourceProjectId)}
          aria-describedby={
            errors.sourceProjectId ? "project-import-source-project-error" : undefined
          }
          {...sourceProject}
          onChange={(event) => {
            void sourceProject.onChange(event);
            setValue("sourceChipId", "");
          }}
        >
          <option value="">Select a project</option>
          {sourceProjects.map((project) => (
            <option key={project.project_id} value={project.project_id}>
              {project.name}
            </option>
          ))}
        </select>
        <FieldError
          id="project-import-source-project-error"
          message={errors.sourceProjectId?.message}
        />
      </div>

      <div>
        <label className="label text-sm font-medium" htmlFor="project-import-source-chip">
          Source chip
        </label>
        <select
          id="project-import-source-chip"
          className={`select select-bordered w-full ${errors.sourceChipId ? "select-error" : ""}`}
          aria-invalid={Boolean(errors.sourceChipId)}
          aria-describedby={errors.sourceChipId ? "project-import-source-chip-error" : undefined}
          disabled={sourceProjectId === "" || chipsQuery.isLoading}
          {...register("sourceChipId")}
        >
          <option value="">{chipsQuery.isLoading ? "Loading chips…" : "Select a chip"}</option>
          {sourceChips.map((chip) => (
            <option key={chip.chip_id} value={chip.chip_id}>
              {chip.chip_id}
            </option>
          ))}
        </select>
        <FieldError id="project-import-source-chip-error" message={errors.sourceChipId?.message} />
        {chipsQuery.isError && (
          <p className="mt-1 text-sm text-error">Could not load the source project's chips.</p>
        )}
      </div>

      <div>
        <label className="label text-sm font-medium" htmlFor="project-import-target-chip">
          Destination chip
        </label>
        <input
          id="project-import-target-chip"
          className={`input input-bordered w-full ${errors.targetChipId ? "input-error" : ""}`}
          placeholder="Same as the source chip"
          autoComplete="off"
          aria-invalid={Boolean(errors.targetChipId)}
          aria-describedby={errors.targetChipId ? "project-import-target-chip-error" : undefined}
          {...register("targetChipId")}
        />
        <FieldError id="project-import-target-chip-error" message={errors.targetChipId?.message} />
      </div>

      <div>
        <label className="label text-sm font-medium" htmlFor="project-import-conflict-policy">
          When the destination differs
        </label>
        <select
          id="project-import-conflict-policy"
          className="select select-bordered w-full"
          {...register("conflictPolicy")}
        >
          <option value="skip">Skip conflicting values</option>
          <option value="overwrite">Overwrite with the source</option>
        </select>
      </div>

      <div className="flex flex-col gap-2 md:col-span-2">
        <label className="choice-field text-sm">
          <input
            type="checkbox"
            className="checkbox checkbox-sm"
            {...register("includeChipMetadata")}
          />
          Chip metadata (size and topology)
        </label>
        <label className="choice-field text-sm">
          <input
            type="checkbox"
            className="checkbox checkbox-sm"
            aria-describedby={errors.includeParameters ? "project-import-include-error" : undefined}
            {...register("includeParameters")}
          />
          Calibration parameters
        </label>
        <FieldError id="project-import-include-error" message={errors.includeParameters?.message} />
      </div>

      {includeParameters && (
        <div className="grid gap-4 md:col-span-2 md:grid-cols-3">
          <div>
            <label className="label text-sm font-medium" htmlFor="project-import-qids">
              Qubit IDs
            </label>
            <input
              id="project-import-qids"
              className={`input input-bordered w-full font-mono ${errors.qids ? "input-error" : ""}`}
              placeholder="All qubits"
              autoComplete="off"
              aria-invalid={Boolean(errors.qids)}
              aria-describedby={
                errors.qids
                  ? "project-import-qids-error project-import-selection-help"
                  : "project-import-selection-help"
              }
              {...register("qids")}
            />
            <FieldError id="project-import-qids-error" message={errors.qids?.message} />
          </div>
          <div>
            <label className="label text-sm font-medium" htmlFor="project-import-couplings">
              Coupling IDs
            </label>
            <input
              id="project-import-couplings"
              className={`input input-bordered w-full font-mono ${errors.couplingIds ? "input-error" : ""}`}
              placeholder="All couplings"
              autoComplete="off"
              aria-invalid={Boolean(errors.couplingIds)}
              aria-describedby={
                errors.couplingIds
                  ? "project-import-couplings-error project-import-selection-help"
                  : "project-import-selection-help"
              }
              {...register("couplingIds")}
            />
            <FieldError id="project-import-couplings-error" message={errors.couplingIds?.message} />
          </div>
          <div>
            <label className="label text-sm font-medium" htmlFor="project-import-parameters">
              Parameter names
            </label>
            <input
              id="project-import-parameters"
              className={`input input-bordered w-full font-mono ${errors.parameterNames ? "input-error" : ""}`}
              placeholder="All parameters"
              autoComplete="off"
              aria-invalid={Boolean(errors.parameterNames)}
              aria-describedby={
                errors.parameterNames
                  ? "project-import-parameters-error project-import-selection-help"
                  : "project-import-selection-help"
              }
              {...register("parameterNames")}
            />
            <FieldError
              id="project-import-parameters-error"
              message={errors.parameterNames?.message}
            />
          </div>
          <p
            id="project-import-selection-help"
            className="text-sm text-base-content/60 md:col-span-3"
          >
            Separate entries with commas or spaces. Leave qubit and coupling IDs empty to select
            every qubit and coupling; naming either selects only those.
          </p>
        </div>
      )}
    </fieldset>
  );
}
