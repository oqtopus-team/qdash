import { z } from "zod";

import type { ProjectImportRequest } from "@/schemas";

// Mirrors ProjectImportRequest in src/qdash/api/schemas/project_import.py and
// validate_chip_id in src/qdash/common/utils/chip_id.py.
const CHIP_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const RESERVED_CHIP_IDS = new Set(["template", "archive", "schemas", "scripts"]);
const CHIP_ID_MAX = 128;
const MAX_SELECTION = 2048;

const chipIdMessage =
  "Start with a letter or digit, then use letters, digits, dot, underscore, or hyphen.";

/** Splits a comma- or whitespace-separated list into unique, non-empty entries. */
export function splitList(value: string): string[] {
  return [...new Set(value.split(/[\s,]+/).filter(Boolean))];
}

const LIST_FIELDS = ["qids", "couplingIds", "parameterNames"] as const;

export const projectImportSchema = z
  .object({
    sourceProjectId: z.string().min(1, "Choose a source project."),
    sourceChipId: z.string().min(1, "Choose a source chip."),
    targetChipId: z
      .string()
      .trim()
      .max(CHIP_ID_MAX, `Use at most ${CHIP_ID_MAX} characters.`)
      .refine((value) => value === "" || CHIP_ID_PATTERN.test(value), chipIdMessage)
      .refine(
        (value) => !RESERVED_CHIP_IDS.has(value),
        "This name is reserved for configuration directories.",
      ),
    includeChipMetadata: z.boolean(),
    includeParameters: z.boolean(),
    qids: z.string(),
    couplingIds: z.string(),
    parameterNames: z.string(),
    conflictPolicy: z.enum(["skip", "overwrite"]),
  })
  .superRefine((values, ctx) => {
    if (!values.includeChipMetadata && !values.includeParameters) {
      ctx.addIssue({
        code: "custom",
        path: ["includeParameters"],
        message: "Select chip metadata, calibration parameters, or both.",
      });
    }
    // The selection lists apply only to parameters; hidden lists never block the form.
    if (!values.includeParameters) return;
    for (const field of LIST_FIELDS) {
      if (splitList(values[field]).length > MAX_SELECTION) {
        ctx.addIssue({
          code: "custom",
          path: [field],
          message: `Select at most ${MAX_SELECTION} entries.`,
        });
      }
    }
  });

export type ProjectImportFormValues = z.infer<typeof projectImportSchema>;

export const defaultProjectImportValues: ProjectImportFormValues = {
  sourceProjectId: "",
  sourceChipId: "",
  targetChipId: "",
  includeChipMetadata: true,
  includeParameters: true,
  qids: "",
  couplingIds: "",
  parameterNames: "",
  conflictPolicy: "skip",
};

/** The chosen option while it is still offered; with no choice, the only option if there is one. */
export function resolveSourceSelection(chosen: string, options: string[]): string {
  if (chosen !== "") return options.includes(chosen) ? chosen : "";
  return options.length === 1 ? options[0] : "";
}

const ADVANCED_FIELDS = [
  "targetChipId",
  "conflictPolicy",
  "includeChipMetadata",
  "includeParameters",
  ...LIST_FIELDS,
] as const satisfies readonly (keyof ProjectImportFormValues)[];

/** Whether any field inside Advanced options failed validation. */
export function hasAdvancedOptionError(
  errors: Partial<Record<keyof ProjectImportFormValues, unknown>>,
): boolean {
  return ADVANCED_FIELDS.some((field) => errors[field] !== undefined);
}

/**
 * One label per advanced option that changes the request from its default; empty when the
 * import is the default one. Selection lists count only while parameters are imported.
 */
export function summarizeAdvancedOptions(values: ProjectImportFormValues): string[] {
  const request = toImportRequest(values);
  const labels: string[] = [];
  if (request.target_chip_id) labels.push(`Destination chip: ${request.target_chip_id}`);
  if (values.conflictPolicy === "overwrite") labels.push("Overwrite conflicting values");
  // The API always writes metadata for a destination chip it has to create.
  if (!values.includeChipMetadata) labels.push("Chip metadata: new chip only");
  if (!values.includeParameters) labels.push("Calibration parameters excluded");
  const lists = [
    ["Qubit IDs", request.qids],
    ["Coupling IDs", request.coupling_ids],
    ["Parameter names", request.parameter_names],
  ] as const;
  for (const [label, entries] of lists) {
    if (entries && entries.length > 0) labels.push(`${label}: ${entries.length} selected`);
  }
  return labels;
}

/**
 * The API request for validated form values. Without parameters the selection lists are
 * empty, so a list left over from an earlier choice never changes the request.
 */
export function toImportRequest(values: ProjectImportFormValues): ProjectImportRequest {
  const selected = (value: string) => (values.includeParameters ? splitList(value) : []);
  return {
    source_project_id: values.sourceProjectId,
    source_chip_id: values.sourceChipId,
    target_chip_id: values.targetChipId.trim() || null,
    include_chip_metadata: values.includeChipMetadata,
    include_parameters: values.includeParameters,
    qids: selected(values.qids),
    coupling_ids: selected(values.couplingIds),
    parameter_names: selected(values.parameterNames),
    conflict_policy: values.conflictPolicy,
  };
}

/** Whether two requests select the same import, so a preview of one still describes the other. */
export function sameImportRequest(a: ProjectImportRequest, b: ProjectImportRequest): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
