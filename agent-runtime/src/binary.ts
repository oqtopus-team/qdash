/**
 * The entry point of the standalone `qdash-agent-runtime` executable (scripts/build-binary.ts).
 * It runs the same server as server.ts, but with what that one reads from `packages/` and
 * `node_modules` embedded: the pi packages with their skills, the default Agent
 * configuration, the WebAssembly modules of QuickJS and pi-images, and Code Mode's sandbox worker.
 */
import { readFile } from "node:fs/promises";

import { bedrockProviderModule } from "@earendil-works/pi-ai/bedrock-provider";
import { registerBunOAuthFlows } from "@earendil-works/pi-ai/bun-oauth";
import { setBedrockProviderModule } from "@earendil-works/pi-ai/compat";
import { loadQuickJSWasm } from "@earendil-works/pi-codemode";
import { createPiImages } from "@earendil-works/pi-durable/images/pi-images";
import { compileImages } from "@earendil-works/pi-images";
import piImagesWasmPath from "@earendil-works/pi-images/pi-images.wasm" with { type: "file" };
import qcalevalExtension from "@oqtopus-team/pi-qcaleval/extensions/qcaleval.ts";
import qdashExtension from "@oqtopus-team/pi-qdash/extensions/qdash.ts";
import { skillResources } from "@oqtopus-team/qdash-mcp";
import { embeddedSkillFiles } from "@oqtopus-team/qdash-mcp/embedded-skills" with { type: "macro" };
import quickJSWasmPath from "quickjs-wasi/quickjs.wasm" with { type: "file" };

import { embeddedExtensions } from "./config/bundled-extensions.ts";
import { embeddedAgentConfig } from "./config/embedded-config.ts" with { type: "macro" };
import { embeddedPackages } from "./config/embedded-packages.ts" with { type: "macro" };
import { installRuntimeAssets } from "./config/runtime-assets.ts";
import { listenAddressOrExit } from "./server/command.ts";

/** The hidden command that stands in for `bun sandbox-relay.ts` (workspace/sandbox-env.ts). */
const RELAY_COMMAND = "sandbox-relay";

const argv = process.argv.slice(2);
if (argv[0] === RELAY_COMMAND) {
  await import("./workspace/sandbox-relay.ts");
} else {
  // Checked before the runtime loads, so `--version` answers at once.
  listenAddressOrExit(argv);

  // pi-ai imports these by a computed path, which the bundler cannot follow.
  registerBunOAuthFlows();
  setBedrockProviderModule(bedrockProviderModule);

  const codeMode = {
    loadWasm: () => loadQuickJSWasm(quickJSWasmPath),
    // Bun finds an embedded worker by its source path relative to the build's root, src/.
    workerUrl: "./codemode-worker.ts",
  };
  installRuntimeAssets({
    executable: true,
    bundled: embeddedExtensions(embeddedPackages(), {
      "@oqtopus-team/pi-qdash": qdashExtension,
      "@oqtopus-team/pi-qcaleval": qcalevalExtension,
    }),
    agentConfig: embeddedAgentConfig(),
    codeMode,
    mcp: { skills: skillResources(embeddedSkillFiles()), codeMode },
    // On the calling thread: pi-durable's own image worker is not exported to embed.
    createImages: () =>
      createPiImages(
        readFile(piImagesWasmPath).then((bytes) => compileImages(new Uint8Array(bytes))),
      ),
    relayCommand: [process.execPath, RELAY_COMMAND],
  });
  await import("./server.ts");
}
