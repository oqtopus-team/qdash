import { describe, expect, it } from "vite-plus/test";

import {
  defaultProjectImportValues,
  defaultProjectExportValues,
  hasAdvancedOptionError,
  hasExportOptionError,
  importSourceProjectName,
  projectExportSchema,
  projectImportSchema,
  resolveSourceSelection,
  sameImportSelection,
  splitList,
  summarizeAdvancedOptions,
  summarizeParameterSelection,
  toExportRequest,
  toImportSelection,
  type ImportSelection,
  type ProjectImportFormValues,
} from "@/features/project-import/projectImportForm";

const values = {
  ...defaultProjectImportValues,
  sourceProjectId: "src",
  sourceChipId: "chipA",
};

function selectionOf(formValues: ProjectImportFormValues): ImportSelection {
  const selection = toImportSelection(formValues);
  if (!selection) throw new Error("The form values are not valid");
  return selection;
}

function requestOf(formValues: ProjectImportFormValues) {
  const selection = selectionOf(formValues);
  if (selection.kind !== "project") throw new Error("Expected a project import");
  return selection.request;
}

function issues(formValues: ProjectImportFormValues) {
  const result = projectImportSchema.safeParse(formValues);
  return result.error?.issues.map((issue) => [issue.path.join("."), issue.message]) ?? [];
}

describe("projectImportForm", () => {
  it("splits comma and whitespace lists into unique entries", () => {
    expect(splitList(" 0, 1\n1 ,, 10 ")).toEqual(["0", "1", "10"]);
    expect(splitList("")).toEqual([]);
  });

  it("builds a request that defaults the destination chip to the source chip", () => {
    const request = requestOf({ ...values, parameterNames: "t1 t2_echo" });

    expect(request.target_chip_id).toBeNull();
    expect(request.parameter_names).toEqual(["t1", "t2_echo"]);
    expect(
      sameImportSelection(selectionOf({ ...values, parameterNames: "t1" }), selectionOf(values)),
    ).toBe(false);
  });

  it("rejects an import that selects nothing and an invalid destination chip", () => {
    const result = projectImportSchema.safeParse({
      ...values,
      targetChipId: "../chip",
      includeChipMetadata: false,
      includeParameters: false,
    });

    expect(result.success).toBe(false);
    const paths = result.error?.issues.map((issue) => issue.path.join("."));
    expect(paths).toEqual(expect.arrayContaining(["targetChipId", "includeParameters"]));
  });

  it.each([".", "..", "-chip", "template", "archive", "schemas", "scripts"])(
    "rejects the unsafe destination chip ID %s",
    (targetChipId) => {
      const result = projectImportSchema.safeParse({ ...values, targetChipId });

      expect(result.success).toBe(false);
      expect(result.error?.issues.map((issue) => issue.path.join("."))).toEqual(["targetChipId"]);
    },
  );

  it("ignores hidden selection lists when parameters are not imported", () => {
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");
    const withoutParameters = {
      ...values,
      includeParameters: false,
      qids: tooMany,
      couplingIds: "0-1",
      parameterNames: "t1",
    };

    expect(projectImportSchema.safeParse(withoutParameters).success).toBe(true);
    const request = requestOf(withoutParameters);
    expect([request.qids, request.coupling_ids, request.parameter_names]).toEqual([[], [], []]);
    expect(
      sameImportSelection(
        selectionOf(withoutParameters),
        selectionOf({ ...withoutParameters, qids: "" }),
      ),
    ).toBe(true);
  });

  it("selects the only source option, keeps a valid choice, and never replaces one", () => {
    expect(resolveSourceSelection("", ["a"])).toBe("a");
    expect(resolveSourceSelection("", ["a", "b"])).toBe("");
    expect(resolveSourceSelection("", [])).toBe("");
    expect(resolveSourceSelection("b", ["a", "b"])).toBe("b");
    expect(resolveSourceSelection("gone", ["a"])).toBe("");
  });

  it("summarizes only the advanced options that change the request", () => {
    expect(summarizeAdvancedOptions(values)).toEqual([]);
    expect(summarizeAdvancedOptions({ ...values, targetChipId: "  ", qids: " , " })).toEqual([]);
    expect(
      summarizeAdvancedOptions({
        ...values,
        targetChipId: "chipB",
        conflictPolicy: "overwrite",
        includeChipMetadata: false,
        qids: "0, 1 0",
        couplingIds: "0-1",
        parameterNames: "t1 t2_echo",
      }),
    ).toEqual([
      "Destination chip: chipB",
      "Overwrite conflicting values",
      "Chip metadata: new chip only",
      "Qubit IDs: 2 selected",
      "Coupling IDs: 1 selected",
      "Parameter names: 2 selected",
    ]);
    // Leftover selection lists have no effect without parameters, so they are not listed.
    expect(summarizeAdvancedOptions({ ...values, includeParameters: false, qids: "0" })).toEqual([
      "Calibration parameters excluded",
    ]);
  });

  it("tells errors inside the advanced options from source errors", () => {
    expect(hasAdvancedOptionError({ sourceChipId: { message: "Choose a source chip." } })).toBe(
      false,
    );
    expect(hasAdvancedOptionError({ qids: { message: "Too many" } })).toBe(true);
  });

  it("reports an over-long list in each selection field", () => {
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");
    const result = projectImportSchema.safeParse({
      ...values,
      qids: tooMany,
      couplingIds: tooMany,
      parameterNames: tooMany,
    });

    expect(result.error?.issues.map((issue) => issue.path.join("."))).toEqual([
      "qids",
      "couplingIds",
      "parameterNames",
    ]);
  });

  it("requires only the source that the chosen kind reads", () => {
    const file = new File(["zip"], "chipA.qdash.zip");
    const archive = { ...defaultProjectImportValues, sourceKind: "archive" as const };

    expect(issues(defaultProjectImportValues)).toEqual([
      ["sourceProjectId", "Choose a source project."],
      ["sourceChipId", "Choose a source chip."],
    ]);
    expect(issues(archive)).toEqual([["archiveFile", "Choose a ZIP file."]]);
    expect(issues({ ...archive, archiveFile: file })).toEqual([]);
    expect(toImportSelection(archive)).toBeNull();
  });

  it("accepts a ZIP file of exactly 20 MB and rejects a larger one", () => {
    const sized = (size: number) => ({
      ...defaultProjectImportValues,
      sourceKind: "archive" as const,
      archiveFile: new File([new Uint8Array(size)], "chipA.qdash.zip"),
    });

    expect(issues(sized(20 * 1024 * 1024))).toEqual([]);
    expect(issues(sized(20 * 1024 * 1024 + 1))).toEqual([
      ["archiveFile", "Choose a ZIP file of at most 20 MB."],
    ]);
  });

  it("tells archive imports apart by file and options", () => {
    const base = {
      ...values,
      sourceKind: "archive" as const,
      archiveFile: new File(["zip"], "chipA.qdash.zip"),
    };
    const selection = selectionOf(base);

    expect(selection).toMatchObject({ kind: "archive", file: base.archiveFile });
    expect(selection).not.toHaveProperty("options.source_project_id");
    expect(sameImportSelection(selection, selectionOf(base))).toBe(true);
    expect(sameImportSelection(selection, selectionOf({ ...base, qids: "0" }))).toBe(false);
    const sameName = new File(["zip"], "chipA.qdash.zip");
    expect(sameImportSelection(selection, selectionOf({ ...base, archiveFile: sameName }))).toBe(
      false,
    );
    expect(sameImportSelection(selection, selectionOf(values))).toBe(false);
  });

  it("never names an archive's project after a local one with the same ID", () => {
    const projectName = () => "Local lab";

    expect(importSourceProjectName({ source_project_id: "p1" }, projectName)).toBe("Local lab");
    expect(
      importSourceProjectName({ source_kind: "archive", source_project_id: "p1" }, projectName),
    ).toBe("p1");
  });

  it("always exports chip metadata and filters only the parameters", () => {
    const exported = { ...defaultProjectExportValues, chipId: "chipA" };
    const metadataOnly = { ...exported, includeParameters: false, qids: "0" };
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");

    expect(toExportRequest({ ...exported, qids: "0, 1 0" })).toEqual({
      chip_id: "chipA",
      include_chip_metadata: true,
      include_parameters: true,
      qids: ["0", "1"],
      coupling_ids: [],
      parameter_names: [],
    });
    expect(projectExportSchema.safeParse(metadataOnly).success).toBe(true);
    expect(toExportRequest(metadataOnly)).toEqual({
      chip_id: "chipA",
      include_chip_metadata: true,
      include_parameters: false,
      qids: [],
      coupling_ids: [],
      parameter_names: [],
    });
    expect(projectExportSchema.safeParse({ ...exported, qids: tooMany }).success).toBe(false);
    expect(summarizeParameterSelection(exported)).toEqual([]);
    expect(summarizeParameterSelection(metadataOnly)).toEqual(["Calibration parameters excluded"]);
    expect(hasExportOptionError({ chipId: { message: "Choose a chip." } })).toBe(false);
    expect(hasExportOptionError({ qids: { message: "Too many" } })).toBe(true);
  });
});
