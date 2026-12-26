/**
 * The `qdash-mcp` command: the local stdio MCP server (stdio.ts) by default, the Streamable HTTP
 * server with `serve` (serve.ts), and the version with `--version`. Standard output belongs to
 * the MCP protocol, so the console, including what dependencies print, goes to standard error,
 * with the same secrets scrubbed as the server's own messages.
 */
import type { ServerAssets } from "./assets.ts";
import { redirectConsole, StdioDiagnostics } from "./diagnostics.ts";
import { runServe } from "./serve.ts";
import { runStdio } from "./stdio.ts";
import { QDASH_MCP_VERSION } from "./version.ts";

/** Run the command line of this process with `assets`. */
export async function main(assets: ServerAssets = {}): Promise<void> {
  const argv = process.argv.slice(2);
  if (argv.length === 1 && (argv[0] === "--version" || argv[0] === "version")) {
    process.stdout.write(`${QDASH_MCP_VERSION}\n`);
    return;
  }
  const diagnostics = new StdioDiagnostics(process.stderr, process.env);
  redirectConsole(diagnostics);
  if (argv[0] === "serve") {
    // An explicit exit: on Bun, a sandbox worker still terminating can hold the process.
    process.exit(await runServe(argv.slice(1), { env: process.env, diagnostics, assets }));
  }
  process.exitCode = await runStdio(argv, {
    env: process.env,
    stdin: process.stdin,
    stdout: process.stdout,
    stderr: process.stderr,
    diagnostics,
    assets,
  });
}
