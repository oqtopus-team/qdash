import { describe, expect, it } from "vite-plus/test";

import { artifactExtension, isNetcdfArtifact } from "../executionFiles";

describe("artifactExtension", () => {
  it("returns the lowercase extension of the file name", () => {
    expect(artifactExtension("/data/raw/CheckRabi_0_raw_0.H5")).toBe("h5");
    expect(artifactExtension("/data/raw/archive.tar.gz")).toBe("gz");
  });

  it("returns an empty string without an extension", () => {
    expect(artifactExtension("/data/raw/README")).toBe("");
    expect(artifactExtension("/data/raw/.hidden")).toBe("");
    expect(artifactExtension("/data.d/raw")).toBe("");
  });
});

describe("isNetcdfArtifact", () => {
  it("accepts only .nc files", () => {
    expect(isNetcdfArtifact("/data/raw.NC")).toBe(true);
    expect(isNetcdfArtifact("/data/raw.h5")).toBe(false);
    expect(isNetcdfArtifact("/data/raw.nc.json")).toBe(false);
  });
});
