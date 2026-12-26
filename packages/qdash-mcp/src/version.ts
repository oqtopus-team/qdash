/** What `qdash-mcp --version` prints: the QDash release of a compiled binary, else `dev`. */
export const QDASH_MCP_VERSION: string =
  typeof QDASH_MCP_BUILD_VERSION === "string" ? QDASH_MCP_BUILD_VERSION : "dev";
