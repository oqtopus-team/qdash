#!/usr/bin/env bun
/**
 * Run the runtime's test files over several `bun test` processes.
 *
 * Most suites wait on child processes, servers, and timers rather than the CPU, so one
 * sequential `bun test` leaves the machine idle. Each worker is its own `bun test` process,
 * so tests in different files never share module state. A worker's output is held until it
 * exits so logs from different workers do not interleave.
 *
 * Usage:
 *   bun scripts/run-tests.mjs [--workers=N]   all of test/*.test.mjs over N workers
 *   bun scripts/run-tests.mjs <bun test args>  one plain `bun test` with those arguments
 *
 * N defaults to QDASH_AGENT_RUNTIME_WORKERS, then to a quarter of the CPUs (at most 6).
 */

import { spawn } from "node:child_process";
import { readdirSync } from "node:fs";
import { availableParallelism } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const TEST_DIR = join(ROOT, "test");

// Seconds each suite took alone on a 32-core host. A missing file only falls back to
// DEFAULT_SECONDS, so the list guides the split without having to stay complete.
const MEASURED_SECONDS = {
  "chat-steer-server.test.mjs": 6.4,
  "metric-runner.test.mjs": 4.9,
  "durable-waits.test.mjs": 3.5,
  "chat-reattach-server.test.mjs": 3.4,
  "chat-control.test.mjs": 3.2,
  "binary.test.mjs": 3.0,
  "cli-chat-parity.test.mjs": 3.1,
  "chat-recovery-server.test.mjs": 3.1,
  "agent-loop-parity.test.mjs": 2.3,
  "chat-skill-command-server.test.mjs": 1.6,
  "chat-drain.test.mjs": 1.2,
  "branch-server.test.mjs": 1.2,
  "branch.test.mjs": 1.2,
  "chat-steer-crash.test.mjs": 1.1,
  "fake-loop-validation.test.mjs": 1.0,
};
const DEFAULT_SECONDS = 0.3;

// Bun's default of 5 seconds fails suites that start processes when the machine is busy, as in
// `scripts/ci.sh check`. A timeout of the caller, a test, or a file still wins.
const TIMEOUT = "--timeout=30000";

function fail(message, code) {
  console.error(`run-tests: ${message}`);
  process.exit(code);
}

function parseArgs(argv) {
  let workers;
  const rest = [];
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg.startsWith("--workers=")) {
      workers = arg.slice("--workers=".length);
    } else if (arg === "--workers") {
      const value = argv[i + 1];
      if (value === undefined || value.startsWith("-")) fail("--workers needs a value", 2);
      workers = value;
      i += 1;
    } else {
      rest.push(arg);
    }
  }
  return { workers, rest };
}

function parseWorkers(raw, source) {
  const value = /^\d+$/.test(raw) ? Number(raw) : Number.NaN;
  if (!Number.isInteger(value) || value < 1) {
    fail(`${source} must be an integer >= 1, got ${JSON.stringify(raw)}`, 2);
  }
  return value;
}

function workerCount(flag) {
  if (flag !== undefined) return parseWorkers(flag, "--workers");
  const env = process.env.QDASH_AGENT_RUNTIME_WORKERS;
  if (env !== undefined && env !== "") return parseWorkers(env, "QDASH_AGENT_RUNTIME_WORKERS");
  return Math.max(1, Math.min(6, Math.floor(availableParallelism() / 4)));
}

/** Longest-first greedy split: each file goes to the worker with the least estimated time. */
function splitFiles(files, workers) {
  const estimate = (file) => MEASURED_SECONDS[file] ?? DEFAULT_SECONDS;
  const ordered = [...files].sort((a, b) => estimate(b) - estimate(a) || a.localeCompare(b));
  const batches = Array.from({ length: Math.min(workers, files.length) }, () => ({
    files: [],
    load: 0,
  }));
  for (const file of ordered) {
    const lightest = batches.reduce((min, batch) => (batch.load < min.load ? batch : min));
    lightest.files.push(file);
    lightest.load += estimate(file);
  }
  return batches.map((batch) => batch.files.sort());
}

function bunTest(args, stdio) {
  return spawn(process.execPath, ["test", TIMEOUT, ...args], {
    cwd: ROOT,
    stdio,
    env: process.env,
  });
}

function runBatch(index, files) {
  return new Promise((resolve) => {
    const started = performance.now();
    const child = bunTest(
      files.map((file) => `./test/${file}`),
      ["ignore", "pipe", "pipe"],
    );
    const chunks = [];
    child.stdout.on("data", (chunk) => chunks.push(chunk));
    child.stderr.on("data", (chunk) => chunks.push(chunk));
    child.on("close", (code, signal) => {
      resolve({
        index,
        files,
        code: code ?? 1,
        signal,
        seconds: (performance.now() - started) / 1000,
        output: Buffer.concat(chunks).toString(),
      });
    });
  });
}

function count(output, label) {
  const match = output.match(new RegExp(`^\\s*(\\d+) ${label}$`, "m"));
  return match ? Number(match[1]) : 0;
}

async function main() {
  const { workers: flag, rest } = parseArgs(process.argv.slice(2));
  const workers = workerCount(flag);

  // Filters, file paths, or bun flags select a focused run, which needs no splitting.
  if (rest.length > 0 || workers === 1) {
    const child = bunTest(rest, "inherit");
    child.on("close", (code) => process.exit(code ?? 1));
    return;
  }

  const files = readdirSync(TEST_DIR)
    .filter((name) => name.endsWith(".test.mjs"))
    .sort();
  if (files.length === 0) fail(`no *.test.mjs files in ${TEST_DIR}`, 1);
  const batches = splitFiles(files, workers);
  const started = performance.now();
  const results = await Promise.all(batches.map((batch, index) => runBatch(index, batch)));

  const totals = { pass: 0, skip: 0, fail: 0 };
  for (const result of results) {
    const status = result.code === 0 ? "ok" : `FAILED (${result.signal ?? `exit ${result.code}`})`;
    console.log(
      `\n=== worker ${result.index + 1}/${results.length}: ${result.files.length} files, ${result.seconds.toFixed(1)}s, ${status}`,
    );
    process.stdout.write(result.output);
    for (const label of Object.keys(totals)) totals[label] += count(result.output, label);
  }

  const failed = results.filter((result) => result.code !== 0);
  console.log(
    `\nagent-runtime tests: ${totals.pass} pass, ${totals.skip} skip, ${totals.fail} fail across ` +
      `${files.length} files in ${results.length} workers [${((performance.now() - started) / 1000).toFixed(1)}s]`,
  );
  if (failed.length > 0) {
    console.error(`Failed workers: ${failed.map((result) => result.index + 1).join(", ")}`);
    // Repeat each failure after the totals: a caller that keeps only the tail of a long,
    // grouped log (scripts/ci.sh check) still sees which test failed and in which files.
    for (const result of failed) {
      const status = result.signal ?? `exit ${result.code}`;
      console.error(`worker ${result.index + 1} (${status}): ${result.files.join(" ")}`);
      const failures = result.output.split("\n").filter((line) => line.startsWith("(fail) "));
      if (failures.length === 0) console.error("  no (fail) line; see the worker's output above");
      for (const line of failures) console.error(`  ${line}`);
    }
    process.exit(1);
  }
}

if (import.meta.main) await main();
