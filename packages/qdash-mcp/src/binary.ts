/**
 * The entry point of the standalone `qdash-mcp` executable (scripts/build-binary.ts). It runs
 * the same command as cli.ts, but with what that one reads from `node_modules` embedded: the
 * pi-qdash skills, the QuickJS WebAssembly module, and Code Mode's sandbox worker.
 */
import { loadQuickJSWasm } from "@earendil-works/pi-codemode";
import quickJSWasmPath from "quickjs-wasi/quickjs.wasm" with { type: "file" };

import { embeddedSkillFiles } from "./embedded-skills.ts" with { type: "macro" };
import { main } from "./main.ts";
import { skillResources } from "./resources.ts";

await main({
  skills: skillResources(embeddedSkillFiles()),
  codeMode: {
    loadWasm: () => loadQuickJSWasm(quickJSWasmPath),
    // Bun finds an embedded worker by its source path relative to the build's root, src/.
    workerUrl: "./codemode-worker.ts",
  },
});
