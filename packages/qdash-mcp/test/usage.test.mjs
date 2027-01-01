import { QDASH_MCP_VERSION } from "../src/version.ts";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { PassThrough } from "node:stream";
import { after, before, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { runWithQDashAbortSignal } from "@oqtopus-team/pi-qdash/extensions/lib/connection/request-signal.ts";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import {
  createRuntimeMcpHandler,
  createUsageReporter,
  resolveLocalQDash,
  runStdio,
} from "../src/index.ts";
import { MAX_BUFFERED_EVENTS, MAX_REPORT_EVENTS } from "../src/usage.ts";

const TOKEN = "alice-opaque-value";
const EVENT = {
  tool: "qdash_list_chips",
  source: "mcp",
  outcome: "ok",
  duration_ms: 1,
  response_bytes: 2,
  truncated: false,
  retry_count: 0,
};

const ORIGIN = { projectId: "p-a", clientName: "codex" };

/** The usage reports QDash received: their headers of interest and their body. */
let reports;
/** Answers a report; a promise that never settles is a QDash that hangs. */
let answer;
/** The user's default project: a value, or a promise that keeps QDash from answering. */
let defaultProject;
/** Requests whose client went away before their answer, by path, with the time it did. */
let abandoned;
let upstream;
let baseUrl;

async function fakeQDash(req, res) {
  let body = "";
  for await (const chunk of req) body += chunk;
  const json = (status, value) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  const { pathname } = new URL(req.url, "http://qdash.test");
  res.once("close", () => {
    if (!res.writableEnded) abandoned.push([pathname, Date.now()]);
  });
  if (pathname === "/mcp-usage/events") {
    const { authorization, "x-project-id": project } = req.headers;
    reports.push({ authorization, project, body: JSON.parse(body) });
    const status = await answer();
    return status === 204 ? void res.writeHead(204).end() : json(status, { detail: "private" });
  }
  if (pathname === "/auth/me") {
    const project = await defaultProject;
    return json(200, { user_id: "u", username: "alice", default_project_id: project });
  }
  if (pathname === "/auth/login") return undefined;
  if (pathname === "/projects/p-a") return json(200, { project_id: "p-a", name: "p-a" });
  if (pathname === "/chips") return json(200, { chips: [{ chip_id: "private-chip", size: 64 }] });
  return json(404, { detail: "Not Found" });
}

const listen = (server) =>
  new Promise((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve(`http://127.0.0.1:${server.address().port}`)),
  );
const never = () => new Promise(() => {});
const until = async (condition, tries = 300) => {
  for (let i = 0; i < tries && !condition(); i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  assert.ok(condition(), "the condition was not met in time");
};

before(async () => {
  upstream = createServer((req, res) => void fakeQDash(req, res));
  baseUrl = await listen(upstream);
});

beforeEach(() => {
  reports = [];
  abandoned = [];
  defaultProject = "p-default";
  answer = async () => 204;
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

const connect = async () =>
  new QDashConnection(new QDash(new QDashConfig({ baseUrl, apiToken: TOKEN }), { env: {} }));

/** Run `run(call, logs, handler)` with a client of a remote endpoint built with `options`. */
async function withRemote(
  { access = false, headers = { "X-Project-Id": "p-a" }, ...options },
  run,
) {
  const logs = [];
  const handler = createRuntimeMcpHandler({
    baseUrl,
    enableAccess: access,
    webUrl: "https://lab.example.org",
    log: (line) => logs.push(line),
    ...options,
  });
  const server = createServer((req, res) => {
    if (access) {
      req.headers.host = "lab.example.org";
      req.headers["cf-access-jwt-assertion"] = "test.only.fixture";
    }
    void handler.handle(req, res);
  });
  const url = await listen(server);
  const client = new Client({ name: "remote-client", version: "3" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(access ? `${url}/mcp/p-a` : `${url}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}`, ...headers } },
    }),
  );
  try {
    await run((name, args = {}) => client.callTool({ name, arguments: args }), logs, handler);
  } finally {
    await client.close();
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
}

for (const enableWrites of [true, false]) {
  test(`OAuth reports tool usage by default and respects opt-out (writes: ${enableWrites})`, async () => {
    const options = { access: true, enableWrites, headers: { "X-Project-Id": "spoofed" } };
    await withRemote(options, async (call) => {
      assert.notEqual((await call("qdash_list_chips")).isError, true);
    });
    assert.equal(reports.length, 1);
    const [report] = reports;
    assert.equal(report.project, "p-a");
    assert.equal(report.authorization, "Bearer cfmcp.test.only.fixture");
    assert.deepEqual(
      report.body.events.map((event) => event.tool),
      ["qdash_list_chips"],
    );
    assert.doesNotMatch(JSON.stringify(report.body), /fixture|alice|private-chip|spoofed/);

    reports = [];
    await withRemote({ ...options, enableTelemetry: false }, async (call) => {
      assert.notEqual((await call("qdash_list_chips")).isError, true);
    });
    assert.deepEqual(reports, []);
  });
}

test("a session's calls are reported together as its caller, when the server closes", async () => {
  await withRemote({}, async (call, _logs, handler) => {
    await call("qdash_list_chips");
    await call("private_tool", { secret: "private-argument" });
    await call("qdash_get_figure", { privateArgument: "private" });
    await call("qdash_get_figure", {});
    const executed = await call("qdash_execute", {
      code: "return (await tools.qdash_list_chips({})).chips.length; // private-script",
    });
    assert.notEqual(executed.isError, true, JSON.stringify(executed));
    assert.deepEqual(reports, []);

    await handler.close();
    const [report, ...rest] = reports;
    assert.deepEqual(rest, []);
    assert.equal(report.authorization, `Bearer ${TOKEN}`);
    assert.equal(report.project, "p-a");
    const { events, ...source } = report.body;
    assert.deepEqual(source, { mcp_version: QDASH_MCP_VERSION, client_name: "remote-client" });
    for (const event of events) {
      assert.ok(Number.isInteger(event.duration_ms) && Number.isInteger(event.response_bytes));
    }
    assert.deepEqual(
      events.map(({ duration_ms: _duration, response_bytes: _bytes, ...facts }) => facts),
      [
        ["qdash_list_chips", "mcp", undefined, null, 0],
        ["(refused)", "mcp", "unknown_tool", null, 0],
        ["qdash_get_figure", "mcp", "validation_error", null, 0],
        ["qdash_get_figure", "mcp", "validation_error", null, 1],
        ["qdash_list_chips", "code_mode", undefined, null, 0],
        ["qdash_execute", "mcp", undefined, false, 0],
      ].map(([tool, source, code, truncated, retries]) => ({
        tool,
        source,
        outcome: code ? "error" : "ok",
        ...(code ? { error_code: code } : {}),
        truncated,
        retry_count: retries,
      })),
    );
    assert.doesNotMatch(JSON.stringify(report.body), /private|alice/);
  });
});

test("a long session reports at intervals", async () => {
  await withRemote({ usageReportIntervalMs: 20 }, async (call) => {
    await call("qdash_list_chips");
    await until(() => reports.length === 1);
    await call("qdash_current_time");
    await until(() => reports.length === 2);
    assert.deepEqual(
      reports.map(({ body }) => body.events.map(({ tool }) => tool)),
      [["qdash_list_chips"], ["qdash_current_time"]],
    );
  });
});

test("a stateless server reports each call after its response", async () => {
  await withRemote({ enableWrites: false }, async (call) => {
    await call("qdash_list_chips");
    await until(() => reports.length === 1);
    const { body, project } = reports[0];
    assert.equal(project, "p-a");
    assert.equal("client_name" in body, false);
    assert.deepEqual(
      body.events.map(({ tool }) => tool),
      ["qdash_list_chips"],
    );
  });
});

test("turned off, nothing is reported", async () => {
  await withRemote({ enableTelemetry: false, usageReportIntervalMs: 0 }, async (call) => {
    await call("qdash_list_chips");
    await call("qdash_current_time");
  });
  assert.deepEqual(reports, []);
});

for (const [name, respond] of [
  ["fails", async () => 500],
  ["refuses", async () => 403],
  ["hangs", never],
]) {
  for (const enableWrites of [true, false]) {
    test(`a QDash that ${name} fails and delays no call (writes ${enableWrites})`, async () => {
      answer = respond;
      await withRemote({ enableWrites, usageReportIntervalMs: 0 }, async (call, logs) => {
        for (let i = 0; i < 3; i += 1) {
          const started = Date.now();
          const result = await call("qdash_list_chips");
          assert.notEqual(result.isError, true);
          assert.ok(Date.now() - started < 900);
        }
        await until(() => reports.length > 0);
        // The calls are logged as ever; the failed report is not.
        assert.equal(logs.filter((line) => line.startsWith("{")).length, 3);
        assert.doesNotMatch(logs.join("\n"), /usage|private/);
      });
    });
  }
}

test("a refused report is the instance's last one, and a failed one is not", async () => {
  for (const [status, sent] of [
    [401, 2],
    [403, 1],
    [404, 1],
    [500, 2],
    [429, 2],
  ]) {
    reports = [];
    answer = async () => status;
    const reporter = createUsageReporter({ connect, flushIntervalMs: 0 });
    reporter.record(EVENT, ORIGIN);
    await until(() => reports.length === 1);
    await new Promise((resolve) => setTimeout(resolve, 50));
    reporter.record(EVENT, ORIGIN);
    await reporter.close();
    assert.equal(reports.length, sent, String(status));
  }
});

test("reports and the buffer are bounded", async () => {
  let release;
  answer = () => new Promise((resolve) => (release = () => resolve(204)));
  const reporter = createUsageReporter({ connect });
  // The first full report leaves at once, and waits; then the buffer fills.
  for (let i = 0; i < MAX_REPORT_EVENTS; i += 1) reporter.record(EVENT, ORIGIN);
  await until(() => reports.length === 1);
  for (let i = 0; i < MAX_BUFFERED_EVENTS + 50; i += 1) reporter.record(EVENT, ORIGIN);
  answer = async () => 204;
  release();
  await reporter.close();

  const sizes = reports.map(({ body }) => body.events.length);
  assert.ok(sizes.every((size) => size <= MAX_REPORT_EVENTS));
  assert.equal(
    sizes.reduce((sum, size) => sum + size, 0),
    MAX_REPORT_EVENTS + MAX_BUFFERED_EVENTS,
  );
});

test("closing does not wait for a QDash that hangs, and ends the reports", async () => {
  answer = never;
  const reporter = createUsageReporter({ connect });
  reporter.record(EVENT, ORIGIN);
  const started = Date.now();
  await reporter.close();
  assert.ok(Date.now() - started < 2_000);
  reporter.record(EVENT, ORIGIN);
  await reporter.close();
  assert.equal(reports.length, 1);
});

test("a connection that cannot be made is no error", async () => {
  const reporter = createUsageReporter({ connect: () => Promise.reject(new Error("no config")) });
  reporter.record(EVENT, ORIGIN);
  await reporter.close();
  assert.deepEqual(reports, []);
});

test("cancelling the call that started the timer does not cancel the report", async () => {
  const reporter = createUsageReporter({ connect, flushIntervalMs: 0 });
  const cancelled = new AbortController();
  runWithQDashAbortSignal(cancelled.signal, () => reporter.record(EVENT, ORIGIN));
  cancelled.abort();
  await until(() => reports.length === 1);
  await reporter.close();
});

for (const [telemetry, expected] of [
  [undefined, 1],
  ["0", 0],
]) {
  test(`the stdio server reports before it exits (QDASH_MCP_TELEMETRY=${telemetry})`, async () => {
    const stdin = new PassThrough();
    const stdout = new PassThrough();
    let output = "";
    stdout.on("data", (chunk) => (output += chunk));
    const env = {
      QDASH_BASE_URL: baseUrl,
      QDASH_API_TOKEN: TOKEN,
      ...(telemetry ? { QDASH_MCP_TELEMETRY: telemetry } : {}),
    };
    const exited = runStdio(["--use-env"], { env, stdin, stdout, stderr: new PassThrough() });
    const send = (message) => stdin.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
    const clientInfo = { name: "stdio-client", version: "1" };
    const params = { protocolVersion: "2025-06-18", capabilities: {}, clientInfo };
    send({ id: 1, method: "initialize", params });
    await until(() => output.includes('"id":1'));
    send({ method: "notifications/initialized" });
    send({ id: 2, method: "tools/call", params: { name: "qdash_current_time", arguments: {} } });
    await until(() => output.includes('"id":2'));
    stdin.end();

    assert.equal(await exited, 0);
    assert.equal(reports.length, expected);
    if (expected) {
      assert.equal(reports[0].body.client_name, "stdio-client");
      assert.equal(reports[0].body.events[0].tool, "qdash_current_time");
    }
  });
}

/** What was reported, as the project and the tools of its calls. */
const toolsByProject = () =>
  reports.map(({ project, body }) => [project, body.events.map(({ tool }) => tool)]);

for (const enableWrites of [true, false]) {
  test(`a call stays in the default project it was made in (writes ${enableWrites})`, async () => {
    await withRemote({ headers: {}, enableWrites }, async (call, _logs, handler) => {
      await call("qdash_list_chips");
      // Chosen before the session reports, in which case the default would now be another one.
      defaultProject = "p-other";
      await call("qdash_current_time");
      await handler.close();
      await until(() => reports.length === 2);
      assert.deepEqual(toolsByProject().sort(), [
        ["p-default", ["qdash_list_chips"]],
        ["p-other", ["qdash_current_time"]],
      ]);
    });
  });
}

test("a project the client names wins over the user's default", async () => {
  await withRemote({}, async (call) => {
    await call("qdash_current_time");
  });
  assert.deepEqual(toolsByProject(), [["p-a", ["qdash_current_time"]]]);
});

test("a script's calls belong to the project in effect when the script began", async () => {
  await withRemote({ headers: {} }, async (call) => {
    const running = call("qdash_execute", {
      code: "await tools.qdash_list_chips({}); return (await tools.qdash_current_time({})).utc;",
    });
    await running;
    defaultProject = "p-other";
  });
  assert.deepEqual(toolsByProject(), [
    ["p-default", ["qdash_list_chips", "qdash_current_time", "qdash_execute"]],
  ]);
});

test("the reporter drops a call without a project", async () => {
  const reporter = createUsageReporter({ connect });
  reporter.record({ ...EVENT, tool: "qdash_lost" }, { ...ORIGIN, projectId: undefined });
  reporter.record(EVENT, ORIGIN);
  await reporter.close();
  assert.deepEqual(toolsByProject(), [["p-a", ["qdash_list_chips"]]]);
});

test("a project that refuses reports does not stop those of another", async () => {
  answer = async () => (reports.at(-1).project === "p-a" ? 403 : 204);
  const reporter = createUsageReporter({ connect, flushIntervalMs: 0 });
  reporter.record(EVENT, ORIGIN);
  await until(() => reports.length === 1);
  await new Promise((resolve) => setTimeout(resolve, 50));
  reporter.record(EVENT, ORIGIN);
  reporter.record(EVENT, { ...ORIGIN, projectId: "p-other" });
  await reporter.close();
  assert.deepEqual(
    reports.map(({ project }) => project),
    ["p-a", "p-other"],
  );
});

test("closing cancels the request still open at its deadline", async () => {
  answer = never;
  const reporter = createUsageReporter({ connect });
  reporter.record(EVENT, ORIGIN);
  const started = Date.now();
  await reporter.close();
  assert.ok(Date.now() - started < 1_500);
  await until(() => abandoned.length === 1);
  assert.equal(abandoned[0][0], "/mcp-usage/events");
  const lasted = abandoned[0][1] - started;
  assert.ok(lasted >= 900 && lasted < 1_500, `${lasted} ms`);
});

test("closing cancels a sign-in that hangs", async () => {
  const env = { QDASH_BASE_URL: baseUrl, QDASH_USERNAME: "alice", QDASH_PASSWORD: "pw" };
  const local = await resolveLocalQDash({ useEnv: true }, env);
  const reporter = createUsageReporter({ connect: local.connect });
  reporter.record(EVENT, ORIGIN);
  const started = Date.now();
  await reporter.close();
  await until(() => abandoned.length > 0);
  assert.equal(abandoned[0][0], "/auth/login");
  assert.ok(abandoned[0][1] - started < 1_500);
});

test("a profile with a password signs in once for all of a session's reports", async () => {
  const env = { QDASH_BASE_URL: baseUrl, QDASH_USERNAME: "alice", QDASH_PASSWORD: "pw" };
  const logins = [];
  const counting = (input, init) => {
    if (!new URL(input.url ?? input).pathname.endsWith("/auth/login")) return fetch(input, init);
    logins.push(input);
    return Promise.resolve(Response.json({ access_token: TOKEN, token_type: "bearer" }));
  };
  const local = await resolveLocalQDash({ useEnv: true }, env, { fetch: counting });
  const reporter = createUsageReporter({ connect: local.connect, flushIntervalMs: 0 });
  for (const count of [1, 2]) {
    reporter.record(EVENT, ORIGIN);
    await until(() => reports.length === count);
  }
  await reporter.close();
  assert.equal(logins.length, 1);
});

test("the stdio command exits at the deadline while QDash hangs", async () => {
  answer = never;
  const cli = fileURLToPath(new URL("../src/cli.ts", import.meta.url));
  const child = spawn(process.execPath, [cli, "--use-env"], {
    env: {
      PATH: process.env.PATH,
      HOME: "/nonexistent",
      QDASH_BASE_URL: baseUrl,
      QDASH_API_TOKEN: TOKEN,
    },
    stdio: ["pipe", "pipe", "ignore"],
  });
  const exited = once(child, "exit");
  let output = "";
  child.stdout.setEncoding("utf8").on("data", (chunk) => (output += chunk));
  const send = (message) =>
    child.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", ...message })}\n`);
  const clientInfo = { name: "stdio-client", version: "1" };
  const params = { protocolVersion: "2025-06-18", capabilities: {}, clientInfo };
  send({ id: 1, method: "initialize", params });
  await until(() => output.includes('"id":1'), 1_000);
  send({ method: "notifications/initialized" });
  send({ id: 2, method: "tools/call", params: { name: "qdash_current_time", arguments: {} } });
  await until(() => output.includes('"id":2'));

  const started = Date.now();
  child.stdin.end();
  const [code] = await exited;
  assert.equal(code, 0);
  assert.equal(reports.length, 1);
  assert.ok(Date.now() - started < 2_000, `${Date.now() - started} ms`);
});
