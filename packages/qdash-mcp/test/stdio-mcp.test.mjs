import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { PassThrough, Writable } from "node:stream";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import {
  CONNECTION_ARGUMENT_NAMES,
  FEEDBACK_TOOL_NAMES,
  REMOTE_READ_TOOL_NAMES,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";

import {
  CODE_MODE_TOOL_NAMES,
  createQDashStdioServer,
  parseStdioArgs,
  redirectConsole,
  resolveLocalQDash,
  runStdio,
  StdioDiagnostics,
} from "../src/index.ts";

const CLI = fileURLToPath(new URL("../src/cli.ts", import.meta.url));
const DEFAULT = {
  token: "default-token-0123",
  cfId: "cf-default-id.access",
  cfSecret: "cf-default-secret-4567",
};
const STAGING = {
  token: "staging-token-89ab",
  cfId: "cf-staging-id.access",
  cfSecret: "cf-staging-secret-cdef",
};
const ENV_TOKEN = "env-token-7777";
/** A username/password profile; QDash issues `issued` at sign-in. The quote tests JSON escaping. */
const LOGIN = {
  username: "alice",
  passwordEnv: "QDASH_MCP_TEST_PASSWORD",
  password: 'pass"word-5150',
  issued: "issued-token-4242",
};

/** Every request the fake QDash API received: its prefix (deployment) and credentials. */
const requests = [];
let upstream;
let baseUrl;
let home;
let configPath;

function fakeQDash(req, res) {
  const url = new URL(req.url, "http://qdash.test");
  const [, deployment, ...rest] = url.pathname.split("/");
  const path = `/${rest.join("/")}`;
  // Usage reports, and the user's default project they ask for, are no tool's request
  // (usage.test.mjs).
  if (path === "/mcp-usage/events") return void res.writeHead(204).end();
  if (path === "/auth/me") {
    return void res.writeHead(200, { "Content-Type": "application/json" }).end("{}");
  }
  const seen = {
    deployment,
    path,
    authorization: req.headers.authorization ?? null,
    cfId: req.headers["cf-access-client-id"] ?? null,
    cfSecret: req.headers["cf-access-client-secret"] ?? null,
  };
  requests.push(seen);
  const json = (status, body) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(body));
  };
  if (path === "/auth/login") {
    return json(200, { access_token: LOGIN.issued, token_type: "bearer" });
  }
  if (path === "/chips") {
    return json(200, {
      chips: [{ chip_id: `${deployment}-chip`, size: 64, activity_status: "active" }],
    });
  }
  // A QDash error that quotes every credential of the request back.
  if (path.startsWith("/executions/")) {
    return json(500, {
      detail: `boom ${seen.authorization} ${seen.cfId} ${seen.cfSecret}${
        deployment === "login" ? ` password=${LOGIN.password}` : ""
      }`,
    });
  }
  return json(404, { detail: "Not Found" });
}

before(async () => {
  upstream = createServer(fakeQDash);
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  baseUrl = `http://127.0.0.1:${upstream.address().port}`;
  home = mkdtempSync(join(tmpdir(), "qdash-mcp-stdio-"));
  mkdirSync(join(home, "qdash"));
  configPath = join(home, "qdash", "config.toml");
  writeFileSync(
    configPath,
    [
      'default_profile = "default"',
      "",
      "[default]",
      `base_url = "${baseUrl}/prod"`,
      `api_token = "${DEFAULT.token}"`,
      `cf_access_client_id = "${DEFAULT.cfId}"`,
      `cf_access_client_secret = "${DEFAULT.cfSecret}"`,
      "",
      "[staging]",
      `base_url = "${baseUrl}/staging"`,
      `api_token = "${STAGING.token}"`,
      `cf_access_client_id = "${STAGING.cfId}"`,
      `cf_access_client_secret = "${STAGING.cfSecret}"`,
      "",
      "[login]",
      `base_url = "${baseUrl}/login"`,
      `username = "${LOGIN.username}"`,
      `password_env = "${LOGIN.passwordEnv}"`,
      "",
    ].join("\n"),
    { mode: 0o600 },
  );
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

/** The environment of a CLI run: the temp config directory as XDG_CONFIG_HOME, nothing else. */
const cliEnv = (extra = {}) => ({
  PATH: process.env.PATH,
  HOME: home,
  XDG_CONFIG_HOME: home,
  ...extra,
});

/** An MCP SDK client connected to the CLI over stdio, with its stderr collected. */
async function connectCli(args, env = cliEnv()) {
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [CLI, ...args],
    env,
    stderr: "pipe",
  });
  const stderr = [];
  transport.stderr.on("data", (chunk) => stderr.push(chunk.toString()));
  const client = new Client({ name: "stdio-test", version: "0.0.0" });
  await client.connect(transport);
  return { client, stderr };
}

const textOf = (result) =>
  result.content
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");

/** Run the CLI with raw stdin lines; its stdout, stderr, and exit code. */
function runCli(args, lines = [], env = cliEnv()) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [CLI, ...args], { env, stdio: ["pipe", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    // Hang up once every request has its response, however slow the runner.
    const pending = new Set(lines.filter((line) => line.id !== undefined).map((line) => line.id));
    const hangUpWhenAnswered = () => {
      for (const frame of stdout.split("\n")) {
        try {
          pending.delete(JSON.parse(frame).id);
        } catch {
          // A partial line: its response is still arriving.
        }
      }
      if (pending.size === 0) child.stdin.end();
    };
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
      hangUpWhenAnswered();
    });
    child.stderr.on("data", (chunk) => (stderr += chunk));
    child.on("close", (code) => resolve({ code, stdout, stderr }));
    for (const line of lines) child.stdin.write(`${JSON.stringify(line)}\n`);
    hangUpWhenAnswered();
  });
}

/** A Writable that keeps what is written to it. */
function capture() {
  const chunks = [];
  const stream = new Writable({
    write(chunk, _encoding, done) {
      chunks.push(chunk.toString());
      done();
    },
  });
  return { stream, text: () => chunks.join("") };
}

/**
 * Run `runStdio` in this process, as cli.ts does but without spawning Bun: for runs that end
 * before serving (help, usage and configuration errors). Standard input is already closed.
 */
async function runInProcess(args, env = cliEnv()) {
  const stdout = capture();
  const stderr = capture();
  const stdin = new PassThrough();
  stdin.end();
  const code = await runStdio(args, { env, stdin, stdout: stdout.stream, stderr: stderr.stream });
  return { code, stdout: stdout.text(), stderr: stderr.text() };
}

const INITIALIZE = {
  jsonrpc: "2.0",
  id: 1,
  method: "initialize",
  params: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "raw", version: "0" },
  },
};

test("parseStdioArgs: --profile, --config, --use-env, --no-code-mode, --help, and refused options", () => {
  assert.deepEqual(parseStdioArgs([]), {
    kind: "run",
    params: {},
    readOnly: false,
    noCodeMode: false,
  });
  assert.deepEqual(parseStdioArgs(["--profile", "staging"]), {
    kind: "run",
    params: { profile: "staging", useEnv: false },
    readOnly: false,
    noCodeMode: false,
  });
  assert.deepEqual(parseStdioArgs(["--profile=lab", "--config", "/x/config.toml"]), {
    kind: "run",
    params: { profile: "lab", configPath: "/x/config.toml", useEnv: false },
    readOnly: false,
    noCodeMode: false,
  });
  assert.deepEqual(parseStdioArgs(["--use-env"]), {
    kind: "run",
    params: { useEnv: true },
    readOnly: false,
    noCodeMode: false,
  });
  assert.deepEqual(parseStdioArgs(["--read-only", "--profile", "lab"]), {
    kind: "run",
    params: { profile: "lab", useEnv: false },
    readOnly: true,
    noCodeMode: false,
  });
  assert.deepEqual(parseStdioArgs(["--no-code-mode", "--read-only"]), {
    kind: "run",
    params: {},
    readOnly: true,
    noCodeMode: true,
  });
  assert.deepEqual(parseStdioArgs(["--help"]), { kind: "help" });
  assert.deepEqual(parseStdioArgs(["-h", "--bogus"]), { kind: "help" });
  for (const [argv, message] of [
    [["--bogus"], /unknown option: --bogus/],
    [["staging"], /unknown option: staging/],
    [["--profile"], /--profile needs a value/],
    [["--profile", "--use-env"], /--profile needs a value/],
    [["--config="], /--config needs a value/],
    [["--profile", "a", "--profile", "b"], /more than once/],
    [["--use-env=1"], /takes no value/],
    [["--read-only=1"], /takes no value/],
    [["--read-only", "--read-only"], /more than once/],
    [["--no-code-mode=1"], /takes no value/],
    [["--no-code-mode", "--no-code-mode"], /more than once/],
    [["--code-mode"], /unknown option: --code-mode/],
    [["--enable-writes"], /unknown option: --enable-writes/],
    [["--use-env", "--profile", "a"], /cannot be combined/],
  ]) {
    const parsed = parseStdioArgs(argv);
    assert.equal(parsed.kind, "error", argv.join(" "));
    assert.match(parsed.message, message, argv.join(" "));
  }
});

test("the CLI prints help and usage errors on stderr only, with their exit codes", async () => {
  // Separate processes, run at once: each Bun start-up takes a while on a slow CI runner.
  const [help, unknown, missing] = await Promise.all([
    runCli(["--help"]),
    runCli(["--bogus"]),
    runCli(["--profile", "nope"]),
  ]);
  assert.equal(help.code, 0);
  assert.equal(help.stdout, "");
  assert.match(help.stderr, /Usage: qdash-mcp/);
  assert.match(help.stderr, /--no-code-mode .*QDASH_MCP_CODE_MODE=0/s);

  assert.equal(unknown.code, 2);
  assert.equal(unknown.stdout, "");
  assert.match(unknown.stderr, /unknown option: --bogus/);

  assert.equal(missing.code, 1);
  assert.equal(missing.stdout, "");
  assert.match(missing.stderr, /nope/);
  assert.doesNotMatch(missing.stderr, new RegExp(`${DEFAULT.token}|${DEFAULT.cfSecret}`));
});

test("default config.toml: tools, calls with the profile's bearer and Cloudflare Access headers, and resources", async () => {
  const { client, stderr } = await connectCli([]);
  try {
    assert.equal(client.getServerVersion().name, "qdash");
    const { tools } = await client.listTools();
    // Writes are offered by default; every read is there, annotated read-only.
    const byName = new Map(tools.map((tool) => [tool.name, tool]));
    for (const name of REMOTE_READ_TOOL_NAMES) {
      assert.equal(byName.get(name)?.annotations.readOnlyHint, true, name);
    }
    assert.equal(byName.get("qdash_run_calibration")?.annotations.destructiveHint, true);
    assert.equal(byName.has("qdash_raw_get"), false);
    for (const tool of tools) {
      for (const hidden of CONNECTION_ARGUMENT_NAMES)
        assert.ok(!(hidden in (tool.inputSchema.properties ?? {})));
    }

    const before = requests.length;
    const chips = await client.callTool({ name: "qdash_list_chips", arguments: {} });
    assert.notEqual(chips.isError, true, textOf(chips));
    assert.match(textOf(chips), /prod-chip/);
    assert.deepEqual(requests.slice(before), [
      {
        deployment: "prod",
        path: "/chips",
        authorization: `Bearer ${DEFAULT.token}`,
        cfId: DEFAULT.cfId,
        cfSecret: DEFAULT.cfSecret,
      },
    ]);

    const { resources } = await client.listResources();
    assert.ok(resources.some((resource) => resource.uri === "qdash://skills/qdash"));
    const skill = await client.readResource({ uri: "qdash://skills/qdash" });
    assert.match(skill.contents[0].text, /^---/);
    await assert.rejects(
      client.readResource({ uri: "qdash://skills/../package.json" }),
      /Resource not found/,
    );
  } finally {
    await client.close();
  }
  const log = stderr.join("");
  assert.match(log, /profile:default/);
  assert.match(log, /tools\/call qdash_list_chips ok/);
  assert.doesNotMatch(log, new RegExp(`${DEFAULT.token}|${DEFAULT.cfSecret}`));
});

test("--profile staging selects the staging profile's base URL and headers; arguments cannot switch it", async () => {
  const { client } = await connectCli(["--profile", "staging", "--config", configPath]);
  try {
    const before = requests.length;
    const chips = await client.callTool({
      name: "qdash_list_chips",
      arguments: { profile: "default", configPath: "/etc/qdash/config.toml", useEnv: true },
    });
    assert.notEqual(chips.isError, true, textOf(chips));
    assert.match(textOf(chips), /staging-chip/);
    assert.deepEqual(requests.slice(before), [
      {
        deployment: "staging",
        path: "/chips",
        authorization: `Bearer ${STAGING.token}`,
        cfId: STAGING.cfId,
        cfSecret: STAGING.cfSecret,
      },
    ]);
  } finally {
    await client.close();
  }
});

test("--use-env connects with the QDASH_* environment", async () => {
  const env = cliEnv({ QDASH_BASE_URL: `${baseUrl}/envdeploy`, QDASH_API_TOKEN: ENV_TOKEN });
  const { client } = await connectCli(["--use-env"], env);
  try {
    const before = requests.length;
    const chips = await client.callTool({ name: "qdash_list_chips", arguments: {} });
    assert.match(textOf(chips), /envdeploy-chip/);
    assert.equal(requests.slice(before)[0].authorization, `Bearer ${ENV_TOKEN}`);
    assert.equal(requests.slice(before)[0].cfSecret, null);
  } finally {
    await client.close();
  }
});

test("writes fail closed, and the token and Cloudflare Access secret are scrubbed from refusals and errors", async () => {
  const { client, stderr } = await connectCli(["--profile", "staging"]);
  const secrets = new RegExp(`${STAGING.token}|${STAGING.cfSecret}`);
  try {
    const before = requests.length;
    for (const name of [
      ...REVIEWED_WRITE_TOOL_NAMES,
      ...SESSION_GRANTED_WRITE_TOOL_NAMES,
      "qdash_create_calibration_plan",
      "qdash_raw_get",
      "qdash_config_info",
      `qdash_raw_get ${STAGING.token}`,
      `leak_${STAGING.cfSecret}`,
    ]) {
      const result = await client.callTool({ name, arguments: { chipId: "C1" } });
      assert.equal(result.isError, true, name);
      assert.doesNotMatch(textOf(result), secrets, name);
    }
    assert.deepEqual(requests.slice(before), []);

    // QDash's own error quotes the credentials; the tool error keeps none of them.
    const failed = await client.callTool({
      name: "qdash_get_execution",
      arguments: { executionId: "e1" },
    });
    assert.equal(failed.isError, true);
    assert.match(textOf(failed), /boom Bearer \[redacted\]/);
    assert.doesNotMatch(textOf(failed), secrets);
  } finally {
    await client.close();
  }
  assert.doesNotMatch(stderr.join(""), secrets);
});

test("stdout carries only JSON-RPC frames", async () => {
  const run = await runCli(
    ["--profile", "staging"],
    [
      INITIALIZE,
      { jsonrpc: "2.0", method: "notifications/initialized" },
      { jsonrpc: "2.0", id: 2, method: "tools/list" },
      {
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: { name: "qdash_list_chips", arguments: {} },
      },
      {
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: { name: "qdash_run_calibration", arguments: {} },
      },
    ],
  );
  assert.equal(run.code, 0, run.stderr);
  const lines = run.stdout.split("\n").filter((line) => line !== "");
  assert.deepEqual(
    // Answers may arrive in any order: a refusal does not wait for QDash.
    lines
      .map((line) => JSON.parse(line))
      .map((frame) => [frame.jsonrpc, frame.id])
      .sort((a, b) => a[1] - b[1]),
    [
      ["2.0", 1],
      ["2.0", 2],
      ["2.0", 3],
      ["2.0", 4],
    ],
  );
  assert.match(run.stderr, /serving QDash tools with writes/);
});

test("the stdio server factory works over any MCP transport", async () => {
  const local = await resolveLocalQDash({ profile: "staging", configPath }, { HOME: home });
  assert.deepEqual([...local.secrets].sort(), [STAGING.cfSecret, STAGING.token].sort());
  assert.equal(local.source, "profile:staging");
  const server = createQDashStdioServer(local);
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client({ name: "memory", version: "0.0.0" });
  await client.connect(clientTransport);
  try {
    const result = await client.callTool({ name: "qdash_list_chips", arguments: {} });
    assert.match(textOf(result), /staging-chip/);
    const refused = await client.callTool({ name: "qdash_save_flow", arguments: {} });
    assert.equal(refused.isError, true);
    // The same self-documentation as the remote endpoint: routing guide, prompts.
    assert.match(client.getInstructions(), /Tool routing/);
    const { prompts } = await client.listPrompts();
    assert.ok(prompts.some((prompt) => prompt.name === "chip-health"));
  } finally {
    await client.close();
    await server.close();
  }
});

test("a password sign-in's password and issued token are scrubbed from tool errors and stderr", async () => {
  const env = cliEnv({ [LOGIN.passwordEnv]: LOGIN.password });
  const { client, stderr } = await connectCli(["--profile", "login"], env);
  const leaked = (text) =>
    [LOGIN.password, LOGIN.issued, JSON.stringify(LOGIN.password).slice(1, -1)].filter((secret) =>
      text.includes(secret),
    );
  try {
    const before = requests.length;
    const failed = await client.callTool({
      name: "qdash_get_execution",
      arguments: { executionId: "e1" },
    });
    assert.equal(failed.isError, true);
    const seen = requests.slice(before);
    // One sign-in, then the call (retried by the SDK on the 500).
    assert.equal(seen[0].path, "/auth/login");
    assert.ok(seen.slice(1).every((request) => request.path === "/executions/e1"));
    // The upstream really echoed both: the scrubbing below is what kept them out.
    assert.equal(seen.at(-1).authorization, `Bearer ${LOGIN.issued}`);
    assert.match(textOf(failed), /boom Bearer \[redacted\]/);
    assert.match(textOf(failed), /password=\[redacted\]/);
    assert.deepEqual(leaked(textOf(failed)), []);
  } finally {
    await client.close();
  }
  assert.deepEqual(leaked(stderr.join("")), []);
});

const ENV_SECRETS = {
  QDASH_TOKEN: "envsecret-qdash-token",
  QDASH_API_TOKEN: "envsecret-api-token",
  QDASH_PASSWORD: "envsecret-password",
  QDASH_CF_ACCESS_CLIENT_SECRET: "envsecret-cf",
  QDASH_PASSWORD_ENV: "OTHER_PASSWORD",
  OTHER_PASSWORD: "envsecret-other",
};
const ENV_SECRET_VALUES = Object.entries(ENV_SECRETS)
  .filter(([name]) => name !== "QDASH_PASSWORD_ENV")
  .map(([, value]) => value);

test("usage and configuration errors have every environment secret scrubbed", async () => {
  const env = cliEnv(ENV_SECRETS);
  for (const value of ENV_SECRET_VALUES) {
    const usage = await runInProcess([`--${value}`], env);
    assert.equal(usage.code, 2, value);
    assert.equal(usage.stdout, "");
    assert.match(usage.stderr, /unknown option: --\[redacted\]/);
    assert.ok(!usage.stderr.includes(value), value);

    const config = await runInProcess(["--config", join(home, `${value}.toml`)], env);
    assert.equal(config.code, 1, value);
    assert.equal(config.stdout, "");
    assert.match(config.stderr, /\[redacted\]/);
    assert.ok(!config.stderr.includes(value), config.stderr);
  }
});

test("the CLI process scrubs environment secrets from usage and configuration errors", async () => {
  const env = cliEnv(ENV_SECRETS);
  const [usage, config] = await Promise.all([
    runCli([`--${ENV_SECRETS.QDASH_API_TOKEN}`], [], env),
    runCli(["--config", join(home, `${ENV_SECRETS.OTHER_PASSWORD}.toml`)], [], env),
  ]);
  assert.equal(usage.code, 2);
  assert.match(usage.stderr, /unknown option: --\[redacted\]/);
  assert.equal(config.code, 1);
  for (const run of [usage, config]) {
    assert.equal(run.stdout, "");
    for (const value of ENV_SECRET_VALUES) assert.ok(!run.stderr.includes(value), run.stderr);
  }
});

test("the redirected console writes to stderr, scrubbed, never to stdout", () => {
  const chunks = [];
  const stderr = new Writable({
    write(chunk, _encoding, done) {
      chunks.push(chunk.toString());
      done();
    },
  });
  const diagnostics = new StdioDiagnostics(stderr, { QDASH_API_TOKEN: "console-token-1" });
  const learned = new Set();
  diagnostics.watch(learned);
  const target = {};
  redirectConsole(diagnostics, target);
  // A secret learned after the redirect, like an issued token, is scrubbed too.
  learned.add("late-token-2");
  target.log("log %s", "console-token-1");
  target.info({ token: "late-token-2" });
  target.debug("debug", "late-token-2");
  target.warn("warn console-token-1");
  target.error(new Error("error late-token-2").message);
  const output = chunks.join("");
  assert.equal(chunks.length, 5);
  assert.doesNotMatch(output, /console-token-1|late-token-2/);
  assert.match(output, /^log \[redacted\]\n/);
  assert.match(output, /token: '\[redacted\]'/);
});

test("proxy and verify_tls = false are refused without a custom fetch, as the SDK refuses them", async () => {
  const unsafe = join(home, "unsafe.toml");
  writeFileSync(
    unsafe,
    [
      "[proxied]",
      `base_url = "${baseUrl}/prod"`,
      `api_token = "${DEFAULT.token}"`,
      'proxy = "http://proxy.invalid:3128"',
      "",
      "[insecure]",
      `base_url = "${baseUrl}/prod"`,
      `api_token = "${DEFAULT.token}"`,
      "verify_tls = false",
      "",
    ].join("\n"),
    { mode: 0o600 },
  );
  const profiles = ["proxied", "insecure"];
  for (const profile of profiles) {
    await assert.rejects(
      resolveLocalQDash({ profile, configPath: unsafe }, { HOME: home }),
      (error) => {
        assert.equal(error.name, "QDashConfigError", profile);
        assert.match(error.message, /proxy and verifyTls=false need a custom fetch/);
        return true;
      },
    );
    // A caller's own fetch is trusted to apply them, as with the SDK.
    const local = await resolveLocalQDash(
      { profile, configPath: unsafe },
      { HOME: home },
      { fetch: (input, init) => globalThis.fetch(input, init) },
    );
    assert.equal(local.source, `profile:${profile}`);
  }
  // The CLI, which passes no fetch, refuses both; the processes run at once.
  const runs = await Promise.all(
    profiles.map((profile) => runCli(["--config", unsafe, "--profile", profile])),
  );
  for (const run of runs) {
    assert.equal(run.code, 1);
    assert.equal(run.stdout, "");
    assert.match(run.stderr, /proxy and verifyTls=false need a custom fetch/);
    assert.ok(!run.stderr.includes(DEFAULT.token));
  }
});

test("--read-only and QDASH_MCP_READ_ONLY serve the read-only tools only", async () => {
  const runs = await Promise.all([
    connectCli(["--read-only"]),
    connectCli([], cliEnv({ QDASH_MCP_READ_ONLY: "true" })),
  ]);
  try {
    for (const { client, stderr } of runs) {
      const { tools } = await client.listTools();
      // Code Mode stays on with read-only: its scripts only read.
      assert.deepEqual(
        new Set(tools.map((tool) => tool.name)),
        new Set([...REMOTE_READ_TOOL_NAMES, ...CODE_MODE_TOOL_NAMES, ...FEEDBACK_TOOL_NAMES]),
      );
      for (const tool of tools) {
        const feedback = FEEDBACK_TOOL_NAMES.includes(tool.name);
        assert.equal(tool.annotations.readOnlyHint, !feedback, tool.name);
      }
      const refused = await client.callTool({ name: "qdash_run_calibration", arguments: {} });
      assert.match(textOf(refused), /started read-only/);
      assert.match(stderr.join(""), /serving QDash read-only tools/);
    }
  } finally {
    await Promise.all(runs.map(({ client }) => client.close()));
  }
});

test("Code Mode is on by default; --no-code-mode and QDASH_MCP_CODE_MODE=0 or false turn it off", async () => {
  const runs = await Promise.all([
    connectCli([]),
    connectCli(["--no-code-mode"]),
    connectCli([], cliEnv({ QDASH_MCP_CODE_MODE: "0" })),
    connectCli([], cliEnv({ QDASH_MCP_CODE_MODE: " FALSE " })),
    connectCli([], cliEnv({ QDASH_MCP_CODE_MODE: "no" })),
  ]);
  const expectOn = [true, false, false, false, true];
  try {
    for (const [index, { client, stderr }] of runs.entries()) {
      const on = expectOn[index];
      const names = (await client.listTools()).tools.map((tool) => tool.name);
      for (const name of CODE_MODE_TOOL_NAMES)
        assert.equal(names.includes(name), on, `${index} ${name}`);
      assert.ok(names.includes("qdash_list_chips"), String(index));
      assert.equal(/\bqdash_execute\b/.test(client.getInstructions()), on, String(index));
      const result = await client.callTool({ name: "qdash_search", arguments: {} });
      assert.equal(result.isError === true, !on, String(index));
      assert.match(stderr.join(""), on ? /Code Mode on/ : /Code Mode off/);
    }
  } finally {
    await Promise.all(runs.map(({ client }) => client.close()));
  }
});
