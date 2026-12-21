import { describe, expect, it } from "vite-plus/test";

import {
  defaultProjectImportValues,
  projectImportSchema,
  sameImportRequest,
  splitList,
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
});
