import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { parseServerCommand } from "../src/server/command.ts";
import { killRuntimes, runtimeEnv, SERVER, spawnRuntime } from "./helpers/runtime-process.mjs";

// Bun honors a timeout only as the second argument.
const STARTS_PROCESSES = { timeout: 60_000 };

const address = (argv, env = {}) => parseServerCommand(argv, env).address;

test("options win over AGENT_RUNTIME_HOST and PORT, which win over the defaults", () => {
  assert.deepEqual(address([]), { port: 8002 });
  assert.deepEqual(address([], { PORT: " ", AGENT_RUNTIME_HOST: "" }), { port: 8002 });
  const env = { PORT: "9000", AGENT_RUNTIME_HOST: "0.0.0.0" };
  assert.deepEqual(address([], env), { host: "0.0.0.0", port: 9000 });
  assert.deepEqual(address(["--host", "127.0.0.1", "--port=0"], env), {
    host: "127.0.0.1",
    port: 0,
  });
  // Shells and conda set HOST to the machine's name or its build triple; it is not read.
  assert.deepEqual(address([], { HOST: "arm64-apple-darwin20.0.0" }), { port: 8002 });
});

test("a refused command line never repeats a value, which may be a credential", () => {
  const secret = "https://user:s3cret@qdash.test";
  for (const [argv, env, pattern] of [
    [["--host", secret], {}, /^--host must be an IP address or a host name/],
    [["--port", secret], {}, /^--port must be a port/],
    [["--port", "65536"], {}, /^--port must be a port/],
    [[], { AGENT_RUNTIME_HOST: secret }, /^AGENT_RUNTIME_HOST must be/],
    [[], { PORT: secret }, /^PORT must be a port/],
    [[secret], {}, /^unexpected argument$/],
    [[`--token=${secret}`], {}, /^unknown option: --token$/],
    [["--port", "1", "--port", "2"], {}, /^--port is given more than once$/],
    [["--host"], {}, /^--host needs a value$/],
    [["--version", secret], {}, /^unknown option: --version$/],
  ]) {
    const command = parseServerCommand(argv, env);
    assert.equal(command.kind, "error");
    assert.match(command.message, pattern);
    assert.ok(!command.message.includes("s3cret"));
  }
});

test(
  "--version, --help, and a refused option end the process before it starts anything",
  STARTS_PROCESSES,
  async () => {
    const root = mkdtempSync(join(tmpdir(), "qdash-agent-command-"));
    try {
      const run = async (...args) => {
        const child = spawn(process.execPath, [SERVER, ...args], {
          env: runtimeEnv(root),
          stdio: ["ignore", "pipe", "pipe"],
          timeout: 45_000,
          killSignal: "SIGKILL",
        });
        const result = { stdout: "", stderr: "" };
        for (const name of ["stdout", "stderr"]) {
          child[name].setEncoding("utf8").on("data", (chunk) => (result[name] += chunk));
        }
        const [status] = await once(child, "close");
        return { ...result, status };
      };
      const [version, help, refused] = await Promise.all([
        run("--version"),
        run("--help"),
        run("--port", "s3cret"),
      ]);
      assert.deepEqual([version.status, version.stdout], [0, "dev\n"]);
      assert.equal(help.status, 0);
      assert.match(help.stdout, /^Usage: qdash-agent-runtime/);
      assert.equal(refused.status, 2);
      assert.match(refused.stderr, /--port must be a port/);
      assert.ok(!refused.stderr.includes("s3cret"));
      assert.ok(!existsSync(join(root, "config")));
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  },
);

test(
  "QDASH_CONFIG_DIR is the configuration tree, and missing directories are created",
  STARTS_PROCESSES,
  async () => {
    const root = mkdtempSync(join(tmpdir(), "qdash-agent-command-"));
    const write = (path, text) => {
      mkdirSync(join(root, path, ".."), { recursive: true });
      writeFileSync(join(root, path), text);
    };
    const models = (key, name) => `${key}:\n  - provider: openai\n    name: ${name}\n`;
    write("tree/agent/config.yaml", "response_language: en\n");
    write("tree/agent/chat.yaml", models("chat_models", "gpt-6-sol"));
    write("tree/agent/evaluation.yaml", models("evaluation_models", "gpt-6-sol"));
    write("site/agent/evaluation.yaml", models("evaluation_models", "gpt-6-astra"));
    const env = runtimeEnv(root, {
      QDASH_CONFIG_DIR: join(root, "tree"),
      QDASH_CONFIG_OVERRIDE_DIR: join(root, "site"),
    });
    try {
      const runtime = await spawnRuntime(process.execPath, [SERVER], { env, cwd: root });
      const token = readFileSync(env.AGENT_RUNTIME_TOKEN_FILE, "utf8");
      assert.equal(statSync(env.AGENT_RUNTIME_TOKEN_FILE).mode & 0o777, 0o400);
      assert.ok(!runtime.output().includes(token));
      for (const name of ["AGENT_STATE_DIR", "PI_CODING_AGENT_DIR", "AGENT_WORK_DIR"]) {
        assert.ok(statSync(env[name]).isDirectory(), name);
      }
      const answer = await fetch(`${runtime.url}/chat-models`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const names = (list) => list.map(({ name }) => name);
      const { chat_models: chat, evaluation_models: evaluation } = await answer.json();
      assert.deepEqual([names(chat), names(evaluation)], [["gpt-6-sol"], ["gpt-6-astra"]]);
    } finally {
      killRuntimes();
      rmSync(root, { recursive: true, force: true });
    }
  },
);
