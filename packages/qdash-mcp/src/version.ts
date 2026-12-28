/** What `qdash-mcp --version` prints: the QDash release of a compiled binary, else `dev`. */
export const QDASH_MCP_VERSION: string =
  typeof QDASH_MCP_BUILD_VERSION === "string" ? QDASH_MCP_BUILD_VERSION : "dev";

// `dev`, or a semantic version (semver.org), perhaps after a `v`.
const VERSION =
  /^(?:dev|v?(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)$/;
/** The API's limit (`McpUsageEventsCreate.mcp_version`, `AgentFeedbackCreate.mcp_version`). */
const MAX_VERSION_CHARS = 64;

/** Whether `text` is a version a binary may be built with: `dev`, or a release such as `1.13.0`. */
export function isVersion(text: string): boolean {
  return text.length <= MAX_VERSION_CHARS && VERSION.test(text);
}
