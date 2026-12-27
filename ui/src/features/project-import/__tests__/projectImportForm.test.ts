import { describe, expect, it } from "vite-plus/test";

import {
  defaultProjectImportValues,
  hasAdvancedOptionError,
  projectImportSchema,
  resolveSourceSelection,
  sameImportRequest,
  splitList,
  summarizeAdvancedOptions,
  toImportRequest,
} from "@/features/project-import/projectImportForm";

const values = {
  ...defaultProjectImportValues,
  sourceProjectId: "src",
  sourceChipId: "chipA",
};

describe("projectImportForm", () => {
  it("splits comma and whitespace lists into unique entries", () => {
    expect(splitList(" 0, 1\n1 ,, 10 ")).toEqual(["0", "1", "10"]);
    expect(splitList("")).toEqual([]);
  });

  it("builds a request that defaults the destination chip to the source chip", () => {
    const request = toImportRequest({ ...values, parameterNames: "t1 t2_echo" });

    expect(request.target_chip_id).toBeNull();
    expect(request.parameter_names).toEqual(["t1", "t2_echo"]);
    expect(sameImportRequest(request, toImportRequest(values))).toBe(false);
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
    const request = toImportRequest(withoutParameters);
    expect([request.qids, request.coupling_ids, request.parameter_names]).toEqual([[], [], []]);
    expect(sameImportRequest(request, toImportRequest({ ...withoutParameters, qids: "" }))).toBe(
      true,
    );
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
});
