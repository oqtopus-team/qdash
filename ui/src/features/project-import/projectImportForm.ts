import { z } from "zod";

import type { ProjectImportRequest } from "@/schemas";

// Mirrors ProjectImportRequest in src/qdash/api/schemas/project_import.py.
const CHIP_ID_PATTERN = /^[A-Za-z0-9_.-]+$/;
const CHIP_ID_MAX = 128;
const MAX_SELECTION = 2048;

const chipIdMessage = "Use letters, digits, dot, underscore, or hyphen.";

/** Splits a comma- or whitespace-separated list into unique, non-empty entries. */
export function splitList(value: string): string[] {
  return [...new Set(value.split(/[\s,]+/).filter(Boolean))];
}

const listField = z.string().refine((value) => splitList(value).length <= MAX_SELECTION, {
  message: `Select at most ${MAX_SELECTION} entries.`,
});

export const projectImportSchema = z
  .object({
    sourceProjectId: z.string().min(1, "Choose a source project."),
    sourceChipId: z.string().min(1, "Choose a source chip."),
    targetChipId: z
      .string()
      .trim()
      .max(CHIP_ID_MAX, `Use at most ${CHIP_ID_MAX} characters.`)
      .refine((value) => value === "" || CHIP_ID_PATTERN.test(value), chipIdMessage),
    includeChipMetadata: z.boolean(),
    includeParameters: z.boolean(),
    qids: listField,
    couplingIds: listField,
    parameterNames: listField,
    conflictPolicy: z.enum(["skip", "overwrite"]),
  })
  .refine((values) => values.includeChipMetadata || values.includeParameters, {
    path: ["includeParameters"],
    message: "Select chip metadata, calibration parameters, or both.",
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

/** The API request for validated form values. */
export function toImportRequest(values: ProjectImportFormValues): ProjectImportRequest {
  return {
    source_project_id: values.sourceProjectId,
    source_chip_id: values.sourceChipId,
    target_chip_id: values.targetChipId.trim() || null,
    include_chip_metadata: values.includeChipMetadata,
    include_parameters: values.includeParameters,
    qids: splitList(values.qids),
    coupling_ids: splitList(values.couplingIds),
    parameter_names: splitList(values.parameterNames),
    conflict_policy: values.conflictPolicy,
  };
}

/** Whether two requests select the same import, so a preview of one still describes the other. */
export function sameImportRequest(a: ProjectImportRequest, b: ProjectImportRequest): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
