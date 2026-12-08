import { describe, expect, it } from "vitest";

import { readRuntimeConfig } from "@/lib/runtimeConfig";

describe("readRuntimeConfig", () => {
  it("reads ENV and DEFAULT_THEME", () => {
    expect(readRuntimeConfig({ ENV: "lab-01", DEFAULT_THEME: "dark" })).toEqual({
      env: "lab-01",
      defaultTheme: "dark",
    });
  });

  it("prefers the unprefixed names over the NEXT_PUBLIC_* names", () => {
    expect(
      readRuntimeConfig({
        ENV: "lab-01",
        NEXT_PUBLIC_ENV: "legacy",
        DEFAULT_THEME: "dark",
        NEXT_PUBLIC_DEFAULT_THEME: "synthwave",
      }),
    ).toEqual({ env: "lab-01", defaultTheme: "dark" });
  });

  it("accepts the NEXT_PUBLIC_* names of existing .env files", () => {
    expect(
      readRuntimeConfig({
        NEXT_PUBLIC_ENV: "legacy",
        NEXT_PUBLIC_DEFAULT_THEME: "synthwave",
      }),
    ).toEqual({ env: "legacy", defaultTheme: "synthwave" });
  });

  it("defaults to no environment and the light theme", () => {
    expect(readRuntimeConfig({})).toEqual({ env: "", defaultTheme: "light" });
  });
});
