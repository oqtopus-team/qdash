import { defineConfig } from "vite-plus";

export default defineConfig({
  pack: {
    entry: ["src/index.ts", "src/models.ts", "src/generated/api.ts"],
    format: "esm",
    // The package is `"type": "module"`, and its exports name `.js` and `.d.ts` files.
    fixedExtension: false,
    dts: true,
    sourcemap: true,
    clean: true,
    outDir: "dist",
  },
});
