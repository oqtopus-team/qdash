import { describe, expect, it } from "vite-plus/test";

import { parseParamsFilePath } from "@/features/config/paramsFilePath";

describe("parseParamsFilePath", () => {
  it.each([
    ["config/qubex/64Qv1/params/qubit_frequency.yaml", "64Qv1", "qubit_frequency"],
    ["config/my_backend/chip-a/params/t1.yml", "chip-a", "t1"],
  ])("reads the chip and parameter of %s", (path, chipId, paramName) => {
    expect(parseParamsFilePath(path)).toEqual({ chipId, paramName });
  });

  it.each([
    "config/qubex/64Qv1/params/qubit_frequency.json",
    "config/qubex/64Qv1/config/chip.yaml",
    "config/64Qv1/params/qubit_frequency.yaml",
    "config/qubex/64Qv1/params/nested/t1.yaml",
    "knowledge/qubex/64Qv1/params/t1.yaml",
  ])("ignores %s", (path) => {
    expect(parseParamsFilePath(path)).toBeNull();
  });
});
