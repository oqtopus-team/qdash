import { describe, expect, it } from "vite-plus/test";

import { artifactExtension, formatByteSize, isNetcdfArtifact } from "../executionFiles";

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

describe("formatByteSize", () => {
  it("uses binary units with one decimal below ten", () => {
    expect(formatByteSize(0)).toBe("0 B");
    expect(formatByteSize(1023)).toBe("1023 B");
    expect(formatByteSize(1536)).toBe("1.5 KB");
    expect(formatByteSize(20 * 1024 * 1024)).toBe("20 MB");
    expect(formatByteSize(3 * 1024 ** 5)).toBe("3072 TB");
  });

  it("returns an empty string for an invalid size", () => {
    expect(formatByteSize(-1)).toBe("");
    expect(formatByteSize(Number.NaN)).toBe("");
  });
});
