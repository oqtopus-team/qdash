import { describe, expect, it } from "vite-plus/test";

import { readRuntimeConfig } from "@/lib/runtimeConfig";

describe("readRuntimeConfig", () => {
  it("reads the settings /runtime-config.js provides", () => {
    expect(
      readRuntimeConfig(
        { env: "lab-01", defaultTheme: "dark", apiUrl: "https://api.example", timezone: "UTC" },
        {},
      ),
    ).toEqual({
      env: "lab-01",
      defaultTheme: "dark",
      apiUrl: "https://api.example",
      timezone: "UTC",
    });
  });

  it("prefers the runtime settings over the build-time VITE_* values", () => {
    expect(
      readRuntimeConfig(
        { env: "lab-01", defaultTheme: "dark" },
        { VITE_ENV: "build", VITE_DEFAULT_THEME: "synthwave", VITE_API_URL: "/backend" },
      ),
    ).toEqual({ env: "lab-01", defaultTheme: "dark", apiUrl: "/backend", timezone: "Asia/Tokyo" });
  });

  it("falls back to the VITE_* values without a runtime config", () => {
    expect(
      readRuntimeConfig(undefined, {
        VITE_ENV: "build",
        VITE_DEFAULT_THEME: "synthwave",
        VITE_API_URL: "/backend",
        VITE_TIMEZONE: "UTC",
      }),
    ).toEqual({ env: "build", defaultTheme: "synthwave", apiUrl: "/backend", timezone: "UTC" });
  });

  it("treats empty runtime values as unset", () => {
    expect(readRuntimeConfig({ env: "", defaultTheme: "", apiUrl: "", timezone: "" }, {})).toEqual({
      env: "",
      defaultTheme: "light",
      apiUrl: "/api",
      timezone: "Asia/Tokyo",
    });
  });

  it("defaults to no environment, the light theme, /api and Tokyo time", () => {
    expect(readRuntimeConfig(undefined, {})).toEqual({
      env: "",
      defaultTheme: "light",
      apiUrl: "/api",
      timezone: "Asia/Tokyo",
    });
  });
});
