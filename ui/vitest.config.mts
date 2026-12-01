import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { fastForks } from "vitest-pool-fastforks";

export default defineConfig({
  plugins: [react()],
  resolve: {
    tsconfigPaths: true,
  },
  test: {
    // CI must run the fast pool; local runs on an older Node.js fall back to forks.
    pool: fastForks({ fallback: process.env.CI ? "error" : "forks" }),
    setupFiles: ["./vitest.setup.ts"],
    // Node 25+ enables Web Storage by default, which shadows happy-dom's localStorage.
    execArgv: ["--no-experimental-webstorage"],
    // A followed link would make happy-dom fetch the page from localhost and move the URL;
    // tests stay on the page they rendered, as they did in jsdom.
    environmentOptions: {
      happyDOM: {
        settings: {
          navigation: { disableMainFrameNavigation: true, disableFallbackToSetURL: true },
        },
      },
    },
    projects: [
      {
        extends: true,
        test: {
          name: "dom",
          environment: "happy-dom",
          include: ["src/**/*.test.tsx"],
        },
      },
      {
        // Logic tests skip the happy-dom startup; a .test.ts that needs the DOM starts with
        // `// @vitest-environment happy-dom`.
        extends: true,
        test: {
          name: "node",
          environment: "node",
          include: ["src/**/*.test.ts"],
        },
      },
    ],
  },
});
