#!/usr/bin/env bun
/**
 * `qdash-mcp`: the local stdio MCP server (see stdio.ts). Standard output belongs to the MCP
 * protocol, so the console, including what dependencies print, goes to standard error, with
 * the same secrets scrubbed as the server's own messages.
 */
import { redirectConsole, StdioDiagnostics } from "./diagnostics.ts";
import { runStdio } from "./stdio.ts";

const diagnostics = new StdioDiagnostics(process.stderr, process.env);
redirectConsole(diagnostics);

process.exitCode = await runStdio(process.argv.slice(2), {
  env: process.env,
  stdin: process.stdin,
  stdout: process.stdout,
  stderr: process.stderr,
  diagnostics,
});
