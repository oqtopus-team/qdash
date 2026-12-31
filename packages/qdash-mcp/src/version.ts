import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

/** A checkout has no release number. Eight hex digits also fit the usage metadata rules. */
export function revisionVersion(revision: string, dirty = false): string {
  return /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(revision)
    ? `0.0.0+g${revision.slice(0, 8)}${dirty ? ".dirty" : ""}`
    : "dev";
}

/** Only inspect the server checkout, never the repository in the caller's working directory. */
function sourceVersion(): string {
  if (process.env.QDASH_BUILD_REVISION !== undefined)
    return revisionVersion(process.env.QDASH_BUILD_REVISION);
  const root = new URL("../../../", import.meta.url);
  if (!existsSync(new URL(".git", root))) return "dev";
  const git = (...args: string[]) =>
    execFileSync("git", args, {
      cwd: fileURLToPath(root),
      env: { PATH: process.env.PATH, GIT_OPTIONAL_LOCKS: "0" },
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 1500,
      encoding: "utf8",
    }).trim();
  try {
    const head = git("rev-parse", "HEAD");
    return revisionVersion(head, git("status", "--porcelain", "--untracked-files=no") !== "");
  } catch {
    return "dev";
  }
}

// Resolve once. Compiled binaries always use their own embedded version.
export const QDASH_MCP_VERSION: string =
  typeof QDASH_MCP_BUILD_VERSION === "string" ? QDASH_MCP_BUILD_VERSION : sourceVersion();

// `dev`, or a semantic version (semver.org), perhaps after a `v`.
const VERSION =
  /^(?:dev|v?(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)$/;
/** The API's limit (`McpUsageEventsCreate.mcp_version`, `AgentFeedbackCreate.mcp_version`). */
const MAX_VERSION_CHARS = 64;

/** Whether `text` is a version a binary may be built with: `dev`, or a release such as `1.13.0`. */
export function isVersion(text: string): boolean {
  return text.length <= MAX_VERSION_CHARS && VERSION.test(text);
}
