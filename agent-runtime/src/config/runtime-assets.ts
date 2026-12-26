/**
 * What the standalone executable (binary.ts) embeds in place of the files a source tree reads
 * from `packages/` and `node_modules`. It installs them once, before any other module of the
 * runtime runs; from source nothing is installed and every reader uses its files.
 */
import type { CodemodeSandboxOptions, CodemodeWasmModule } from "@earendil-works/pi-codemode";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import type { ServerAssets } from "@oqtopus-team/qdash-mcp";

import type { BundledExtension } from "./bundled-extensions.ts";

export interface RuntimeAssets {
  /** Whether this process is the executable, so server.ts owns it though binary.ts is its entry. */
  readonly executable?: boolean;
  /** The pi packages with their extension, skills, and version. */
  readonly bundled?: readonly BundledExtension[];
  /** The default files of `config/agent`, for a configuration root without any. */
  readonly agentConfig?: Readonly<Record<string, string>>;
  /** QuickJS and Code Mode's sandbox worker. */
  readonly codeMode?: {
    loadWasm(): Promise<CodemodeWasmModule>;
    workerUrl: NonNullable<CodemodeSandboxOptions["workerUrl"]>;
  };
  /** What the mounted remote MCP endpoint embeds. */
  readonly mcp?: ServerAssets;
  readonly createImages?: () => ImageProcessor;
  /** The command that relays to the Agent workspace; sandbox-relay.ts from source. */
  readonly relayCommand?: readonly string[];
}

let installed: RuntimeAssets = {};

export function installRuntimeAssets(assets: RuntimeAssets): void {
  installed = assets;
}

export function runtimeAssets(): RuntimeAssets {
  return installed;
}
