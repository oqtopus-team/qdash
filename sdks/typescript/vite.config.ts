import { defineConfig } from "vite-plus";

// The package entries; the tests check that each export and the bin is built from one.
export const entry = ["src/index.ts", "src/cli.ts", "src/calibration.ts"];

export default defineConfig({
  pack: {
    entry,
    format: "esm",
    // The package is `"type": "module"`, and its exports and bin name `.js` files.
    fixedExtension: false,
    // `tsc -p tsconfig.build.json` emits the declarations per source file after the bundle:
    // bundling them would rewrite the generated client's type-only namespaces into invalid
    // value references.
    dts: false,
    sourcemap: true,
    clean: true,
    outDir: "dist",
  },
});
