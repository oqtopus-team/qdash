import type { UseFormReturn } from "react-hook-form";
import { RotateCcw } from "lucide-react";
import { useWatch } from "react-hook-form";

import { DisclosureButton } from "./DisclosureButton";
import { FieldError } from "./FieldError";
import {
  defaultProjectImportValues,
  hasAdvancedOptionError,
  summarizeAdvancedOptions,
  type ProjectImportFormValues,
} from "./projectImportForm";

interface ProjectImportAdvancedOptionsProps {
  form: UseFormReturn<ProjectImportFormValues>;
  expanded: boolean;
  onToggle: () => void;
  disabled: boolean;
}

/**
 * Destination chip, conflict policy, and selection filters. While collapsed, every option
 * that differs from its default is still listed.
 */
export function ProjectImportAdvancedOptions({
  form,
  expanded,
  onToggle,
  disabled,
}: ProjectImportAdvancedOptionsProps) {
  const {
    register,
    control,
    formState: { errors },
  } = form;
  const values = { ...defaultProjectImportValues, ...useWatch({ control }) };
  const { includeParameters } = values;
  const customized = summarizeAdvancedOptions(values);

  const resetToDefaults = () => {
    const { sourceProjectId, sourceChipId } = form.getValues();
    form.reset({ ...defaultProjectImportValues, sourceProjectId, sourceChipId });
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <DisclosureButton
          flush
          expanded={expanded}
          controls="project-import-advanced-options"
          onToggle={onToggle}
        >
          Advanced options
        </DisclosureButton>
        {!expanded && hasAdvancedOptionError(errors) && (
          <span className="badge badge-error badge-soft badge-sm">Needs attention</span>
        )}
        {!expanded && customized.length > 0 && (
          <ul aria-label="Customized options" className="flex min-w-0 flex-wrap gap-2">
            {customized.map((option) => (
              <li
                key={option}
                className="badge badge-info badge-soft badge-sm h-auto max-w-full wrap-anywhere"
              >
                {option}
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Kept mounted so aria-controls resolves and a failed submit can focus a field here. */}
      <div id="project-import-advanced-options" hidden={!expanded}>
        <fieldset
          className="grid gap-4 rounded-box border border-base-300 p-4 md:grid-cols-2"
          disabled={disabled}
        >
          <legend className="sr-only">Advanced options</legend>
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
              aria-describedby={
                errors.targetChipId ? "project-import-target-chip-error" : undefined
              }
              {...register("targetChipId")}
            />
            <FieldError
              id="project-import-target-chip-error"
              message={errors.targetChipId?.message}
            />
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
                {...register("includeChipMetadata", { deps: ["includeParameters"] })}
              />
              Chip metadata (size and topology)
            </label>
            <label className="choice-field text-sm">
              <input
                type="checkbox"
                className="checkbox checkbox-sm"
                aria-invalid={Boolean(errors.includeParameters)}
                aria-describedby={
                  errors.includeParameters ? "project-import-include-error" : undefined
                }
                {...register("includeParameters", {
                  deps: ["qids", "couplingIds", "parameterNames"],
                })}
              />
              Calibration parameters
            </label>
            <FieldError
              id="project-import-include-error"
              message={errors.includeParameters?.message}
            />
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
                <FieldError
                  id="project-import-couplings-error"
                  message={errors.couplingIds?.message}
                />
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
          <div className="flex justify-end md:col-span-2">
            <button type="button" className="btn btn-ghost btn-sm" onClick={resetToDefaults}>
              <RotateCcw data-icon="inline-start" aria-hidden="true" />
              Reset to defaults
            </button>
          </div>
        </fieldset>
      </div>
    </div>
  );
}
