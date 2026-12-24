import { defineConfig } from "vite-plus";

// Lint and format settings for the TypeScript packages outside ui/. The UI keeps its own
// ui/vite.config.ts, whose lint and fmt blocks apply when vp runs in ui/.
export default defineConfig({
  lint: {
    ignorePatterns: [
      "**/node_modules/**",
      "**/dist/**",
      "clients/typescript/src/generated/**",
      "sdks/typescript/src/_generated/**",
      "docs/**",
      "ui/**",
    ],
    options: {
      maxWarnings: 0,
    },
    plugins: ["typescript"],
    rules: {
      "typescript/no-unused-vars": [
        "warn",
        // A rest sibling names the properties an object is taken without.
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", ignoreRestSiblings: true },
      ],
    },
  },
  fmt: {
    ignorePatterns: [
      "**/node_modules/**",
      "**/dist/**",
      "**/*.md",
      // Package manifests keep their key order, and JSON fixtures are test data.
      "**/*.json",
      "clients/typescript/src/generated/**",
      "sdks/typescript/src/_generated/**",
      "docs/**",
      "ui/**",
    ],
    printWidth: 100,
    overrides: [
      {
        // pi-qdash was written to long lines; at 100 columns three of its modules would pass
        // the line limit in tests/infra/test_code_quality_guardrails.py.
        files: ["packages/pi-qdash/**"],
        options: { printWidth: 120 },
      },
    ],
  },
});
