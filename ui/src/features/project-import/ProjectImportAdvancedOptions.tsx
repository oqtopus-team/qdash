import type { UseFormReturn } from "react-hook-form";
import { useWatch } from "react-hook-form";

import { AdvancedOptionsSection } from "./AdvancedOptionsSection";
import { CalibrationSelectionFields } from "./CalibrationSelectionFields";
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
    const { sourceKind, sourceProjectId, sourceChipId, archiveFile } = form.getValues();
    form.reset({
      ...defaultProjectImportValues,
      sourceKind,
      sourceProjectId,
      sourceChipId,
      archiveFile,
    });
  };

  return (
    <AdvancedOptionsSection
      id="project-import-advanced-options"
      expanded={expanded}
      onToggle={onToggle}
      disabled={disabled}
      invalid={hasAdvancedOptionError(errors)}
      customized={customized}
      onReset={resetToDefaults}
    >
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

      <CalibrationSelectionFields
        idPrefix="project-import"
        fields={{
          includeChipMetadata: register("includeChipMetadata", { deps: ["includeParameters"] }),
          includeParameters: register("includeParameters", {
            deps: ["qids", "couplingIds", "parameterNames"],
          }),
          qids: register("qids"),
          couplingIds: register("couplingIds"),
          parameterNames: register("parameterNames"),
        }}
        errors={errors}
        includeParameters={includeParameters}
      />
    </AdvancedOptionsSection>
  );
}
