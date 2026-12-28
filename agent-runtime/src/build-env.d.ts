/** Bun's `file` loader: the path of the asset, inside the executable when compiled. */
declare module "quickjs-wasi/quickjs.wasm" {
  const path: string;
  export default path;
}
declare module "@earendil-works/pi-images/pi-images.wasm" {
  const path: string;
  export default path;
}

/** The version `scripts/build-binary.ts` bakes into the executable; undeclared from source. */
declare const QDASH_AGENT_RUNTIME_BUILD_VERSION: string | undefined;
/** The same version, for the MCP server the runtime embeds (packages/qdash-mcp/src/version.ts). */
declare const QDASH_MCP_BUILD_VERSION: string | undefined;
