import { z } from "zod";

import type {
  ProjectArchiveImportOptions,
  ProjectExportRequest,
  ProjectImportRequest,
} from "@/schemas";

// Mirrors ProjectImportRequest in src/qdash/api/schemas/project_import.py and
// validate_chip_id in src/qdash/common/utils/chip_id.py.
const CHIP_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const RESERVED_CHIP_IDS = new Set(["template", "archive", "schemas", "scripts"]);
const CHIP_ID_MAX = 128;
const MAX_SELECTION = 2048;
// MAX_ARCHIVE_BYTES in src/qdash/api/services/project_import/archive.py.
const MAX_ARCHIVE_BYTES = 20 * 1024 * 1024;

const chipIdMessage =
  "Start with a letter or digit, then use letters, digits, dot, underscore, or hyphen.";

/** Splits a comma- or whitespace-separated list into unique, non-empty entries. */
export function splitList(value: string): string[] {
  return [...new Set(value.split(/[\s,]+/).filter(Boolean))];
}

const LIST_FIELDS = ["qids", "couplingIds", "parameterNames"] as const;

const parameterSelectionShape = {
  includeParameters: z.boolean(),
  qids: z.string(),
  couplingIds: z.string(),
  parameterNames: z.string(),
};

/** Which calibration parameters of a chip an import or an export covers. */
export type ParameterSelectionValues = z.infer<z.ZodObject<typeof parameterSelectionShape>>;

const defaultParameterSelection: ParameterSelectionValues = {
  includeParameters: true,
  qids: "",
  couplingIds: "",
  parameterNames: "",
};

function checkParameterSelection(values: ParameterSelectionValues, ctx: z.RefinementCtx) {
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
}

/**
 * The selection part of an API request. Without parameters the lists are empty, so a list
 * left over from an earlier choice never changes the request.
 */
function toParameterSelection(values: ParameterSelectionValues) {
  const selected = (value: string) => (values.includeParameters ? splitList(value) : []);
  return {
    include_parameters: values.includeParameters,
    qids: selected(values.qids),
    coupling_ids: selected(values.couplingIds),
    parameter_names: selected(values.parameterNames),
  };
}

/** One label per option that narrows the default of every parameter. */
export function summarizeParameterSelection(values: ParameterSelectionValues): string[] {
  const selection = toParameterSelection(values);
  const labels: string[] = [];
  if (!values.includeParameters) labels.push("Calibration parameters excluded");
  const lists = [
    ["Qubit IDs", selection.qids],
    ["Coupling IDs", selection.coupling_ids],
    ["Parameter names", selection.parameter_names],
  ] as const;
  for (const [label, entries] of lists) {
    if (entries.length > 0) labels.push(`${label}: ${entries.length} selected`);
  }
  return labels;
}

export const projectImportSchema = z
  .object({
    sourceKind: z.enum(["project", "archive"]),
    sourceProjectId: z.string(),
    sourceChipId: z.string(),
    archiveFile: z.instanceof(File).nullable(),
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
    ...parameterSelectionShape,
    conflictPolicy: z.enum(["skip", "overwrite"]),
  })
  .superRefine((values, ctx) => {
    const requireSource = (path: keyof typeof values, message: string | null) => {
      if (message) ctx.addIssue({ code: "custom", path: [path], message });
    };
    if (values.sourceKind === "archive") {
      requireSource("archiveFile", archiveFileProblem(values.archiveFile));
    } else {
      requireSource("sourceProjectId", values.sourceProjectId ? null : "Choose a source project.");
      requireSource("sourceChipId", values.sourceChipId ? null : "Choose a source chip.");
    }
    if (!values.includeChipMetadata && !values.includeParameters) {
      ctx.addIssue({
        code: "custom",
        path: ["includeParameters"],
        message: "Select chip metadata, calibration parameters, or both.",
      });
    }
    checkParameterSelection(values, ctx);
  });

function archiveFileProblem(file: File | null): string | null {
  if (!file) return "Choose a ZIP file.";
  if (file.size > MAX_ARCHIVE_BYTES) return "Choose a ZIP file of at most 20 MB.";
  return null;
}

export type ProjectImportFormValues = z.infer<typeof projectImportSchema>;

export const defaultProjectImportValues: ProjectImportFormValues = {
  sourceKind: "project",
  sourceProjectId: "",
  sourceChipId: "",
  archiveFile: null,
  targetChipId: "",
  includeChipMetadata: true,
  ...defaultParameterSelection,
  conflictPolicy: "skip",
};

/** The chosen option while it is still offered; with no choice, the only option if there is one. */
export function resolveSourceSelection(chosen: string, options: string[]): string {
  if (chosen !== "") return options.includes(chosen) ? chosen : "";
  return options.length === 1 ? options[0] : "";
}

const PARAMETER_FIELDS = ["includeParameters", ...LIST_FIELDS] as const;
const ADVANCED_FIELDS = [
  "targetChipId",
  "conflictPolicy",
  "includeChipMetadata",
  ...PARAMETER_FIELDS,
] as const;

/** Values of the advanced import options, without the source. */
export type ProjectImportOptionValues = Pick<
  ProjectImportFormValues,
  (typeof ADVANCED_FIELDS)[number]
>;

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
export function summarizeAdvancedOptions(values: ProjectImportOptionValues): string[] {
  const labels: string[] = [];
  const targetChipId = values.targetChipId.trim();
  if (targetChipId) labels.push(`Destination chip: ${targetChipId}`);
  if (values.conflictPolicy === "overwrite") labels.push("Overwrite conflicting values");
  // The API always writes metadata for a destination chip it has to create.
  if (!values.includeChipMetadata) labels.push("Chip metadata: new chip only");
  return [...labels, ...summarizeParameterSelection(values)];
}

/** The advanced options of an import, which an archive import sends without a source. */
function toImportOptions(values: ProjectImportOptionValues): ProjectArchiveImportOptions {
  return {
    target_chip_id: values.targetChipId.trim() || null,
    include_chip_metadata: values.includeChipMetadata,
    ...toParameterSelection(values),
    conflict_policy: values.conflictPolicy,
  };
}

/** An import the user selected: what to read and how, ready to preview. */
export type ImportSelection =
  | { kind: "project"; request: ProjectImportRequest }
  | { kind: "archive"; file: File; options: ProjectArchiveImportOptions };

/** The import that form values describe, or null while they are not valid. */
export function toImportSelection(values: unknown): ImportSelection | null {
  const parsed = projectImportSchema.safeParse(values);
  if (!parsed.success) return null;
  const { sourceKind, sourceProjectId, sourceChipId, archiveFile } = parsed.data;
  const options = toImportOptions(parsed.data);
  if (sourceKind === "archive") {
    return archiveFile && { kind: "archive", file: archiveFile, options };
  }
  return {
    kind: "project",
    request: { source_project_id: sourceProjectId, source_chip_id: sourceChipId, ...options },
  };
}

/** Whether two selections are the same import, so a preview of one still describes the other. */
export function sameImportSelection(a: ImportSelection, b: ImportSelection): boolean {
  if (a.kind === "archive") {
    return (
      b.kind === "archive" &&
      a.file === b.file &&
      JSON.stringify(a.options) === JSON.stringify(b.options)
    );
  }
  return b.kind === "project" && JSON.stringify(a.request) === JSON.stringify(b.request);
}

/**
 * Name of the project a preview or an import record read from. The project ID of an archive
 * belongs to the deployment that exported it, so it is never looked up among local projects,
 * where the same ID can name an unrelated one.
 */
export function importSourceProjectName(
  source: { source_kind?: "project" | "archive"; source_project_id: string },
  projectName: (projectId: string) => string,
): string {
  return source.source_kind === "archive"
    ? source.source_project_id
    : projectName(source.source_project_id);
}

export const projectExportSchema = z
  .object({ chipId: z.string().min(1, "Choose a chip."), ...parameterSelectionShape })
  .superRefine(checkParameterSelection);

export type ProjectExportFormValues = z.infer<typeof projectExportSchema>;

export const defaultProjectExportValues: ProjectExportFormValues = {
  chipId: "",
  ...defaultParameterSelection,
};

/** Whether any field inside the export's Advanced options failed validation. */
export function hasExportOptionError(
  errors: Partial<Record<keyof ProjectExportFormValues, unknown>>,
): boolean {
  return PARAMETER_FIELDS.some((field) => errors[field] !== undefined);
}

/**
 * The API request for validated export form values. An archive always holds the chip's size
 * and topology, which an import needs to check compatibility, so they are not an option.
 */
export function toExportRequest(values: ProjectExportFormValues): ProjectExportRequest {
  return {
    chip_id: values.chipId,
    include_chip_metadata: true,
    ...toParameterSelection(values),
  };
}
