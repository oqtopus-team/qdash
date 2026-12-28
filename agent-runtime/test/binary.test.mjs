/**
 * The compiled `qdash-agent-runtime` executable, run from a copy in an empty directory beside
 * the server from source: whatever it still read from `node_modules` or the checkout would be
 * missing, or show up as a difference between the two.
 */
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createConnection, createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { loadSkillResources } from "@oqtopus-team/qdash-mcp";
import { setDefaultTimeout } from "bun:test";

import {
  fakeModel,
  fakeQDash,
  killRuntimes,
  runtimeEnv,
  SERVER,
  spawnRuntime,
  USER_TOKEN,
} from "./helpers/runtime-process.mjs";

// Bun ignores a timeout given to `before`, whose build and two starts can take over 5 seconds.
setDefaultTimeout(180_000);

const BUILD = fileURLToPath(new URL("../scripts/build-binary.ts", import.meta.url));
// 1x1, so preparing it decodes a whole image without needing to scale it.
const PNG =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";

let directory;
let binary;
let qdash;
let model;
let compiled;
let source;

/** `runtime` with its own token, asked on `path`. */
async function ask(runtime, path, body, headers = {}) {
  return fetch(`${runtime.url}${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { Authorization: `Bearer ${runtime.token}`, ...headers },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

async function start(root, command, args, extra = {}) {
  mkdirSync(root);
  const env = runtimeEnv(root, {
    ...extra,
    QDASH_BASE_URL: `${qdash.url}/api`,
    OPENAI_COMPATIBLE_BASE_URL_CHAT: model.baseUrl,
    OPENAI_COMPATIBLE_API_KEY_CHAT: "fake-model-key",
  });
  const runtime = await spawnRuntime(command, args, { env, cwd: directory });
  return { ...runtime, env, token: readFileSync(env.AGENT_RUNTIME_TOKEN_FILE, "utf8") };
}

before(async () => {
  directory = realpathSync(mkdtempSync(join(tmpdir(), "qdash-agent-binary-")));
  binary = join(directory, "qdash-agent-runtime");
  const build = spawnSync(process.execPath, [BUILD, "--version", "1.2.3", "--outfile", binary], {
    encoding: "utf8",
    timeout: 90_000,
  });
  assert.equal(build.status, 0, build.stderr);
  qdash = await fakeQDash();
  model = await fakeModel([
    {
      tools: [
        { name: "codemode", args: { code: "text(`sum ${[1, 2, 3].reduce((a, b) => a + b)}`)" } },
        { name: "read_skill", args: { name: "qdash" } },
      ],
    },
    { content: "All done." },
  ]);
  [compiled, source] = await Promise.all([
    // No configuration of its own, so the embedded files must equal those of the checkout.
    start(join(directory, "compiled"), binary, [], {
      QDASH_CONFIG_DIR: join(directory, "no-config"),
    }),
    start(join(directory, "source"), process.execPath, [SERVER]),
  ]);
  // Neither file may configure the executable.
  writeFileSync(join(directory, ".env"), "AGENT_RUNTIME_HOST=planted host\n");
  writeFileSync(join(directory, "bunfig.toml"), 'preload = ["./missing.ts"]\n');
});

after(async () => {
  // Also the one of the two that started when the other failed.
  killRuntimes();
  await qdash?.close();
  await model?.close();
  if (directory) rmSync(directory, { recursive: true, force: true });
});

test("--version prints the baked version, and .env of the directory is not read", () => {
  const run = (...args) =>
    spawnSync(binary, args, { cwd: directory, env: { HOME: directory }, encoding: "utf8" });
  const version = run("--version");
  assert.deepEqual([version.status, version.stdout], [0, "1.2.3\n"]);
  const refused = run("--port", "none");
  assert.equal(refused.status, 2);
  assert.match(refused.stderr, /--port must be a port/);
});

test("it creates its secret, which every route but /health and /mcp requires", async () => {
  assert.match(compiled.token, /^[0-9a-f]{64}$/);
  assert.equal(statSync(compiled.env.AGENT_RUNTIME_TOKEN_FILE).mode & 0o777, 0o400);
  assert.ok(!compiled.output().includes(compiled.token));
  assert.equal((await fetch(`${compiled.url}/health`)).status, 200);
  for (const [method, path] of [
    ["GET", "/skills"],
    ["GET", "/chat-models"],
    ["POST", "/system-prompt"],
  ]) {
    assert.equal((await fetch(`${compiled.url}${path}`, { method })).status, 401, path);
  }
});

test("it offers the skills, models, tools, and prompt of the source tree", async () => {
  for (const [path, body] of [
    ["/skills"],
    ["/chat-models"],
    ["/system-prompt", { user_instructions: "Be brief." }],
  ]) {
    const [actual, expected] = await Promise.all(
      [compiled, source].map(async (runtime) => {
        const answer = await ask(runtime, path, body);
        assert.equal(answer.status, 200, path);
        return answer.json();
      }),
    );
    assert.deepEqual(actual, expected, path);
  }
  const packages = ({ output }) =>
    output()
      .split("\n")
      .filter((line) => line.includes("bundled extension"))
      .map((line) => line.replace(/ \(.+?, (trusted|allowlisted)\)/, " ($1)"));
  assert.equal(packages(compiled).length, 2);
  assert.deepEqual(packages(compiled), packages(source));
});

test("a chat runs Code Mode, reads a skill, and prepares an image", async () => {
  const answer = await ask(
    compiled,
    "/chat",
    {
      owner_id: "alice",
      conversation_id: "c1",
      request_id: "r1",
      message: "/skill:qcaleval go",
      model: { provider: "openai-compatible-chat", name: "qwen3.8-flash-next" },
      images: [{ data: PNG, mime_type: "image/png" }],
    },
    { "x-qdash-token": USER_TOKEN },
  );
  assert.equal(answer.status, 200);
  const events = await answer.text();
  assert.match(events, /All done\./, `${events}\n${compiled.output()}`);
  const [first, second] = model.requests.map(({ messages }) => JSON.stringify(messages));
  assert.match(first, /<skill name=\\"qcaleval\\">/);
  assert.ok(first.includes(PNG), "the image reaches the model");
  assert.match(second, /sum 6/);
  assert.match(second, /name: qdash\\n/);
});

/** One JSON-RPC request to /mcp as the user, over the stateless transport. */
async function mcp(method, params = {}) {
  const answer = await fetch(`${compiled.url}/mcp`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${USER_TOKEN}`,
      Accept: "application/json, text/event-stream",
      "Content-Type": "application/json",
      ...(mcp.session ? { "mcp-session-id": mcp.session } : {}),
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
  });
  assert.equal(answer.status, 200, method);
  mcp.session ??= answer.headers.get("mcp-session-id") ?? undefined;
  const text = await answer.text();
  const data = text.startsWith("{") ? text : /^data: (\{.*)$/m.exec(text)?.[1];
  return JSON.parse(data).result;
}

test("/mcp serves the tools and skills, with scripts in the embedded sandbox", async () => {
  const initialized = await mcp("initialize", {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "binary-test", version: "0" },
  });
  assert.ok(initialized.serverInfo.name);
  const tools = (await mcp("tools/list")).tools.map(({ name }) => name);
  assert.ok(tools.includes("qdash_search") && tools.includes("qdash_execute"));
  const { resources } = await mcp("resources/list");
  assert.ok(resources.some(({ uri }) => uri === "qdash://skills/qdash"));
  assert.deepEqual((await mcp("skills/list")).skills, loadSkillResources().skills);
  const found = await mcp("tools/call", {
    name: "qdash_search",
    arguments: { toolNames: ["qdash_list_chips"] },
  });
  assert.match(found.content[0].text, /## qdash_list_chips/);
  const executed = await mcp("tools/call", {
    name: "qdash_execute",
    arguments: {
      code: "return { chips: JSON.stringify(await tools.qdash_list_chips({})), host: typeof Bun };",
    },
  });
  const { ok, result } = JSON.parse(executed.content[0].text);
  assert.equal(ok, true);
  assert.match(result.chips, /chip-7/);
  assert.equal(result.host, "undefined");
});

test("it relays to an Agent workspace, for which source runs sandbox-relay.ts", async () => {
  const socketPath = join(directory, "sandbox.sock");
  const server = createServer((socket) => socket.once("data", (hello) => socket.end(hello)));
  server.listen(socketPath);
  await once(server, "listening");
  const relay = spawn(
    binary,
    ["sandbox-relay", "--socket", socketPath, "--owner", "alice", "serve", "--token", "ab"],
    { env: {}, stdio: ["pipe", "pipe", "inherit"] },
  );
  let echoed = "";
  relay.stdout.on("data", (chunk) => (echoed += chunk));
  assert.deepEqual(await once(relay, "close"), [0, null]);
  assert.deepEqual(JSON.parse(echoed), { owner: "alice", argv: ["serve", "--token", "ab"] });
  server.close();
});

test("SIGTERM stops it with status 0, also while a connection stays open", async () => {
  const { port, hostname } = new URL(compiled.url);
  const idle = createConnection({ port: Number(port), host: hostname });
  idle.on("error", () => undefined);
  idle.write("GET /health HTTP/1.1\r\nHost: qdash.test\r\n\r\n");
  await new Promise((resolve) => idle.once("data", resolve));
  const started = Date.now();
  compiled.child.kill("SIGTERM");
  assert.equal(await compiled.exited, 0, compiled.output());
  assert.ok(Date.now() - started < 5_000);
  idle.destroy();
});
