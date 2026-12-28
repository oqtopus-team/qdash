/**
 * Compile the standalone `qdash-agent-runtime` executable with `bun build --compile`:
 *
 *   bun scripts/build-binary.ts [--target <bun target>] [--version <version>] [--outfile <path>]
 *
 * The target defaults to this host, the version to `dev`, and the file to `dist/qdash-agent-runtime`.
 * macOS refuses to run an executable without a valid signature, and Bun's own does not cover
 * what it embeds, so a macOS target is signed ad hoc, which only a macOS host can do.
 */
import { spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { isVersion } from "@oqtopus-team/qdash-mcp/version";

const PACKAGE_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
const TARGETS = ["bun-linux-x64", "bun-linux-arm64", "bun-darwin-x64", "bun-darwin-arm64"];

function fail(message: string): never {
  console.error(`build-binary: ${message}`);
  process.exit(1);
}

function run(command: string, args: readonly string[]): void {
  const result = spawnSync(command, args, { cwd: PACKAGE_DIR, stdio: "inherit" });
  if (result.error) fail(`could not run ${command}: ${result.error.message}`);
  if (result.status !== 0) fail(`${command} exited with status ${result.status}`);
}

const { values } = parseArgs({
  options: {
    target: { type: "string", default: `bun-${process.platform}-${process.arch}` },
    version: { type: "string", default: "dev" },
    outfile: { type: "string", default: resolve(PACKAGE_DIR, "dist/qdash-agent-runtime") },
  },
});
if (!TARGETS.includes(values.target)) {
  fail(`unsupported target ${values.target}; choose one of ${TARGETS.join(", ")}`);
}
if (!isVersion(values.version)) fail(`invalid version ${JSON.stringify(values.version)}`);
const forMacOS = values.target.startsWith("bun-darwin-");
if (forMacOS && process.platform !== "darwin") {
  fail(`${values.target} must be built on macOS, which signs the executable`);
}

const outfile = resolve(values.outfile);
mkdirSync(dirname(outfile), { recursive: true });
run(process.execPath, [
  "build",
  "--compile",
  `--target=${values.target}`,
  // src/binary.ts names the embedded worker by its path under this root.
  "--root=src",
  "--define",
  `QDASH_AGENT_RUNTIME_BUILD_VERSION=${JSON.stringify(values.version)}`,
  "--define",
  `QDASH_MCP_BUILD_VERSION=${JSON.stringify(values.version)}`,
  // The executable must not read a .env or bunfig.toml of the directory it is started in.
  "--no-compile-autoload-dotenv",
  "--no-compile-autoload-bunfig",
  `--outfile=${outfile}`,
  "src/binary.ts",
  "src/codemode-worker.ts",
]);
if (forMacOS) run("codesign", ["--force", "--sign", "-", outfile]);
console.log(`built ${outfile} (${values.target}, version ${values.version})`);
