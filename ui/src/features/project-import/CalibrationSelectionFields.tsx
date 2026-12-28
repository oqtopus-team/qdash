import type { UseFormRegisterReturn } from "react-hook-form";

import { FieldError } from "./FieldError";
import type { ParameterSelectionValues } from "./projectImportForm";

type ParameterField = keyof ParameterSelectionValues;

interface CalibrationSelectionFieldsProps {
  /** Prefix of the element IDs, unique to the form on the page. */
  idPrefix: string;
  /** `includeChipMetadata` is left out where chip metadata is always covered. */
  fields: Record<ParameterField, UseFormRegisterReturn> & {
    includeChipMetadata?: UseFormRegisterReturn;
  };
  errors: Partial<Record<ParameterField, { message?: string }>>;
  /** Whether parameters are selected, and with them the lists that narrow them. */
  includeParameters: boolean;
}

const LISTS = [
  { field: "qids", id: "qids", label: "Qubit IDs", placeholder: "All qubits" },
  { field: "couplingIds", id: "couplings", label: "Coupling IDs", placeholder: "All couplings" },
  {
    field: "parameterNames",
    id: "parameters",
    label: "Parameter names",
    placeholder: "All parameters",
  },
] as const;

/** Which calibration data to import or export: metadata, parameters, and filters on them. */
export function CalibrationSelectionFields({
  idPrefix,
  fields,
  errors,
  includeParameters,
}: CalibrationSelectionFieldsProps) {
  const includeErrorId = `${idPrefix}-include-error`;
  const helpId = `${idPrefix}-selection-help`;

  return (
    <>
      <div className="flex flex-col gap-2 md:col-span-2">
        {fields.includeChipMetadata && (
          <label className="choice-field text-sm">
            <input
              type="checkbox"
              className="checkbox checkbox-sm"
              {...fields.includeChipMetadata}
            />
            Chip metadata (size and topology)
          </label>
        )}
        <label className="choice-field text-sm">
          <input
            type="checkbox"
            className="checkbox checkbox-sm"
            aria-invalid={Boolean(errors.includeParameters)}
            aria-describedby={errors.includeParameters ? includeErrorId : undefined}
            {...fields.includeParameters}
          />
          Calibration parameters
        </label>
        <FieldError id={includeErrorId} message={errors.includeParameters?.message} />
      </div>

      {includeParameters && (
        <div className="grid gap-4 md:col-span-2 md:grid-cols-3">
          {LISTS.map(({ field, id, label, placeholder }) => {
            const inputId = `${idPrefix}-${id}`;
            const errorId = `${inputId}-error`;
            const error = errors[field];
            return (
              <div key={field}>
                <label className="label text-sm font-medium" htmlFor={inputId}>
                  {label}
                </label>
                <input
                  id={inputId}
                  className={`input input-bordered w-full font-mono ${error ? "input-error" : ""}`}
                  placeholder={placeholder}
                  autoComplete="off"
                  aria-invalid={Boolean(error)}
                  aria-describedby={error ? `${errorId} ${helpId}` : helpId}
                  {...fields[field]}
                />
                <FieldError id={errorId} message={error?.message} />
              </div>
            );
          })}
          <p id={helpId} className="text-sm text-base-content/60 md:col-span-3">
            Separate entries with commas or spaces. Leave qubit and coupling IDs empty to select
            every qubit and coupling; naming either selects only those.
          </p>
        </div>
      )}
    </>
  );
}
