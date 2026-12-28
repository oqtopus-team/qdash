import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { ElicitRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import {
  ApiError,
  ApiTimeoutError,
  QDash,
  QDashConfig,
  QDashTimeoutError,
  QDashTransportError,
} from "@oqtopus-team/qdash-sdk";

import {
  createQDashMcpHandler,
  createQDashStdioServer,
  isMcpRequestTarget,
  StdioDiagnostics,
  TELEMETRY_ENV,
  telemetryByEnv,
} from "../src/index.ts";
import {
  dataTruncated,
  errorCodeOf,
  MAX_SESSION_CALLS,
  resultTruncated,
  safeClientName,
} from "../src/telemetry.ts";

const TOKEN = "alice-opaque-value";
const FEEDBACK = "qdash_give_feedback";
const REPORT = {
  category: "bug",
  objective: "List the chips of a project",
  problem: "qdash_list_chips returned an empty list without a reason.",
};

let received = [];
/** The status and body of `GET /chips`. */
let chips;
let mode;
/** The status and body that answer a report, or null for the usual one. */
let feedbackAnswer;
let upstream;
let baseUrl;

async function fakeQDash(req, res) {
  let body = "";
  for await (const chunk of req) body += chunk;
  const json = (status, value) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  const url = new URL(req.url, "http://qdash.test");
  if (url.pathname === "/auth/me") return json(200, { username: "alice" });
  // null: no answer at all.
  if (url.pathname === "/chips") return chips === null ? undefined : json(...chips);
  if (url.pathname === "/task-results") {
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const skip = Number(url.searchParams.get("skip") ?? 0);
    const items = Array.from({ length: Math.min(limit, 60 - skip) }, (_, i) => ({
      task_id: `private-row-${skip + i}`,
      task_name: "CheckT1",
      qid: "0",
      chip_id: "C1",
      status: "completed",
      execution_id: "private-execution",
    }));
    return json(200, { items, total: 60, skip, limit, status_counts: {} });
  }
  if (url.pathname === "/forum/agent-feedback/policy") {
    return json(200, { mode, user_mode: mode, deployment_enabled: true });
  }
  if (url.pathname === "/forum/agent-feedback") {
    received.push(JSON.parse(body));
    if (feedbackAnswer) return json(...feedbackAnswer);
    return json(201, {
      post_id: "post-1",
      category: "bug",
      fingerprint: "0123456789abcdef",
      occurrence_count: received.length,
      status: "open",
      created_at: "2026-01-01T00:00:00Z",
      deduplicated: received.length > 1,
    });
  }
  return json(404, { detail: "Not Found" });
}

const listen = (server) =>
  new Promise((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve(`http://127.0.0.1:${server.address().port}`)),
  );

before(async () => {
  upstream = createServer((req, res) => void fakeQDash(req, res));
  baseUrl = await listen(upstream);
});

beforeEach(() => {
  received = [];
  chips = [200, { chips: [{ chip_id: "private-chip", size: 64 }], total: 1 }];
  mode = "auto";
  feedbackAnswer = null;
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

const textOf = (result) => result.content.map((block) => block.text ?? "").join("\n");
const eventsOf = (logs) =>
  logs.filter((line) => line.startsWith("{")).map((line) => JSON.parse(line));

/** Run `run(call, logs, client)` with a client connected in memory to a local server. */
async function withClient({ elicit, clientInfo, ...options }, run) {
  const logs = [];
  const config = new QDashConfig({ baseUrl, apiToken: TOKEN });
  const server = createQDashStdioServer(
    {
      connect: async () => new QDashConnection(new QDash(config, { env: {} })),
      secrets: new Set([TOKEN]),
      source: "test",
    },
    { log: (line) => logs.push(line), ...options },
  );
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client(
    clientInfo ?? { name: "test-client", version: "1.2" },
    elicit ? { capabilities: { elicitation: { form: {} } } } : {},
  );
  if (elicit) client.setRequestHandler(ElicitRequestSchema, async ({ params }) => elicit(params));
  await client.connect(clientTransport);
  try {
    const call = (name, args = {}, requestOptions) =>
      client.callTool({ name, arguments: args }, undefined, requestOptions);
    await run(call, logs, client);
  } finally {
    await client.close();
    await server.close();
  }
}

/** As `withClient`, over the remote endpoint. */
async function withRemote(options, run) {
  const logs = [];
  const handler = createQDashMcpHandler({ baseUrl, log: (line) => logs.push(line), ...options });
  const server = createServer((req, res) => {
    if (isMcpRequestTarget(req.url)) void handler.handle(req, res);
    else res.writeHead(404).end();
  });
  const url = await listen(server);
  const client = new Client({ name: "remote-client", version: "3" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${url}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}` } },
    }),
  );
  try {
    await run((name, args = {}) => client.callTool({ name, arguments: args }), logs);
  } finally {
    await client.close();
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
}

test("QDASH_MCP_TELEMETRY opts out with 0 or false only", () => {
  assert.equal(TELEMETRY_ENV, "QDASH_MCP_TELEMETRY");
  for (const value of [undefined, "", "1", "true", "no", "off"]) {
    assert.equal(telemetryByEnv({ QDASH_MCP_TELEMETRY: value }), true, String(value));
  }
  for (const value of ["0", "false", " FALSE "]) {
    assert.equal(telemetryByEnv({ QDASH_MCP_TELEMETRY: value }), false, value);
  }
});

test("every call logs one event with exactly the documented fields", async () => {
  await withClient({}, async (call, logs) => {
    const listed = await call("qdash_list_chips");
    assert.notEqual(listed.isError, true, textOf(listed));
    const [event, ...rest] = eventsOf(logs);
    assert.deepEqual(rest, []);
    const { timestamp, duration_ms: duration, ...facts } = event;
    assert.equal(new Date(timestamp).toISOString(), timestamp);
    assert.ok(Number.isInteger(duration) && duration >= 0);
    assert.deepEqual(facts, {
      event: "mcp.tool_call",
      mcp_version: "dev",
      client_name: "test-client",
      tool: "qdash_list_chips",
      outcome: "ok",
      response_bytes: Buffer.byteLength(JSON.stringify(listed.content)),
      truncated: false,
    });
    assert.ok(
      logs.some((line) => /^\[qdash-mcp\] tools\/call qdash_list_chips ok \d+ms$/.test(line)),
    );
  });
});

test("a failed call logs a category, never its arguments, answer, or error text", async () => {
  await withClient({}, async (call, logs) => {
    for (const [status, code] of [
      [400, "validation_error"],
      [401, "unauthorized"],
      [403, "forbidden"],
      [404, "not_found"],
      [409, "upstream_error"],
      [422, "validation_error"],
      [500, "upstream_error"],
    ]) {
      logs.length = 0;
      chips = [status, { detail: "private-detail" }];
      const failed = await call("qdash_list_chips", {});
      assert.equal(failed.isError, true);
      const [event] = eventsOf(logs);
      assert.deepEqual([event.outcome, event.error_code], ["error", code], String(status));
      assert.equal(event.truncated, null);
      assert.doesNotMatch(logs.join("\n"), /private/);
    }
    logs.length = 0;
    await call("private_tool_name", { secret: "private-argument" });
    await call("qdash_get_figure", { privateArgument: "private-argument" });
    await call("qdash_create_forum_post", { title: "private", content: "private" });
    const events = eventsOf(logs);
    assert.deepEqual(events.map(({ tool, error_code: code }) => [tool, code]).slice(0, 2), [
      ["(refused)", "unknown_tool"],
      ["qdash_get_figure", "validation_error"],
    ]);
    assert.equal(events.length, 3);
    assert.doesNotMatch(logs.join("\n"), /private/);
  });
});

test("a page that leaves rows out is truncated, and the last page is not", async () => {
  await withClient({}, async (call, logs) => {
    await call("qdash_list_task_results", { chipId: "C1", limit: 50 });
    await call("qdash_list_task_results", { chipId: "C1", limit: 50, skip: 50 });
    assert.deepEqual(
      eventsOf(logs).map((event) => event.truncated),
      [true, false],
    );
    assert.doesNotMatch(logs.join("\n"), /private-row|C1/);
  });
});

test("the client's name is scrubbed and bounded", async () => {
  await withClient(
    { clientInfo: { name: `c ${TOKEN} password=hunter2\n${"x".repeat(300)}`, version: "1" } },
    async (call, logs) => {
      await call("qdash_current_time");
      const [event] = eventsOf(logs);
      assert.ok(event.client_name.length <= 128);
      assert.doesNotMatch(logs.join("\n"), /alice-opaque|hunter2/);
      assert.equal(logs.length, 2);
    },
  );
});

test("no token survives in the name a client gave itself", () => {
  const x = "x".repeat(24);
  for (const token of [
    `glpat-${x}`,
    `AIza${x}${x}`,
    `npm_${x}`,
    `my_ghp_${x}`,
    `my_github_pat_${x}`,
    `sk-${x}`,
    `a1B2c3D4e5F6g7H8i9J0k1`,
    `12345678-1234-1234-1234-123456789abc`,
  ]) {
    const name = safeClientName(`client ${token} beta`, (text) => text);
    assert.match(name, /^client (my_)?\[redacted\] beta$/, token);
  }
  for (const name of [
    "claude-code",
    "Visual Studio Code",
    "codex-mcp-client/0.64.0",
    "@acme/agent",
  ]) {
    assert.equal(
      safeClientName(name, (text) => text),
      name,
    );
  }
  assert.equal(
    safeClientName("a\u001b[2Jb\n{c}", (text) => text),
    "a [2Jb c",
  );
  assert.equal(
    safeClientName("  ", (text) => text),
    undefined,
  );
});

test("every tool name the server records is one QDash accepts", async () => {
  await withClient({}, async (_call, _logs, client) => {
    const { tools } = await client.listTools();
    // The pattern of AgentFeedbackToolCall.tool.
    for (const { name } of tools) assert.match(name, /^qdash_[a-z][a-z0-9_]{0,57}$/);
  });
});

test("a malformed tools/call is one failed call, without its arguments", async () => {
  const logs = [];
  const handler = createQDashMcpHandler({
    baseUrl,
    log: (line) => logs.push(line),
    enableWrites: false,
  });
  const server = createServer((req, res) => void handler.handle(req, res));
  const url = await listen(server);
  try {
    for (const [params, tool, code = -32602] of [
      [{ name: "qdash_list_chips", arguments: ["private"] }, "qdash_list_chips"],
      [{ name: "private_tool", arguments: "private" }, "(refused)"],
      [{ name: ["private"] }, "(refused)"],
      [undefined, "(refused)"],
      [
        { name: "qdash_list_chips", arguments: ["private"], task: { ttl: 1000 } },
        "qdash_list_chips",
        -32603,
      ],
      [{ name: "qdash_list_chips", arguments: {}, task: {} }, "qdash_list_chips", -32603],
    ]) {
      logs.length = 0;
      const response = await fetch(`${url}/mcp`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${TOKEN}`,
          "Content-Type": "application/json",
          Accept: "application/json, text/event-stream",
        },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params }),
      });
      const { error } = await response.json();
      assert.equal(error.code, code);
      if (code === -32603) assert.match(error.message, /does not support task creation/);
      const [event, ...rest] = eventsOf(logs);
      assert.deepEqual(rest, []);
      assert.deepEqual(
        [event.event, event.tool, event.outcome, event.error_code, event.response_bytes],
        ["mcp.tool_call", tool, "error", "validation_error", 0],
      );
      assert.doesNotMatch(logs.join("\n"), /private/);
    }
  } finally {
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("feedback that was not recorded is a failed call to telemetry only", async () => {
  const last = (logs) => eventsOf(logs).at(-1);
  const accept = () => ({ action: "accept", content: { approve: true } });
  for (const [name, setup, elicit, code] of [
    ["declined", { mode: "ask" }, () => ({ action: "decline" }), "not_approved"],
    ["dismissed", { mode: "ask" }, () => ({ action: "cancel" }), "not_approved"],
    ["drafted", { mode: "ask" }, undefined, "not_approved"],
    ["429", { answer: [429, { detail: "limit" }] }, accept, "rate_limited"],
    ["off", { mode: "off" }, accept, "forbidden"],
    ["403", { answer: [403, { detail: "no" }] }, accept, "forbidden"],
    ["503", { answer: [503, { detail: "down" }] }, accept, "upstream_error"],
    ["recorded", { mode: "ask" }, accept, undefined],
  ]) {
    mode = setup.mode ?? "auto";
    feedbackAnswer = setup.answer ?? null;
    await withClient({ elicit }, async (call, logs) => {
      const result = await call(FEEDBACK, REPORT);
      assert.notEqual(result.isError, true, name);
      const event = last(logs);
      assert.deepEqual([event.outcome, event.error_code], [code ? "error" : "ok", code], name);
      assert.ok(
        logs.some((line) => line.includes(`${FEEDBACK} ${code ? "error" : "ok"} `)),
        name,
      );
    });
  }
  await withClient({}, async (call, logs) => {
    mode = "auto";
    for (let sent = 0; sent < 4; sent += 1) await call(FEEDBACK, REPORT);
    assert.equal(last(logs).error_code, "rate_limited");
  });
});

test("feedback cancelled while its user is asked is a cancelled call", async () => {
  mode = "ask";
  const controller = new AbortController();
  const elicit = () => {
    controller.abort();
    return new Promise(() => {});
  };
  await withClient({ elicit }, async (call, logs) => {
    await assert.rejects(call(FEEDBACK, REPORT, { signal: controller.signal }));
    for (let i = 0; i < 100 && eventsOf(logs).length === 0; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    assert.equal(eventsOf(logs)[0].error_code, "cancelled");
    assert.equal(received.length, 0);
  });
});

test("a short secret does not break the numbers of an event", async () => {
  const written = [];
  const diagnostics = new StdioDiagnostics(
    { write: (text) => written.push(text) },
    { QDASH_PASSWORD: "0" },
  );
  await withClient(
    {
      clientInfo: { name: "client 0", version: "1" },
      scrub: (text) => diagnostics.scrub(text),
      log: (line) => diagnostics.write(`${line}\n`),
      logEvent: (line) => diagnostics.writeEvent(line),
    },
    async (call) => {
      await call("not_a_tool");
      const [event] = eventsOf(written);
      assert.equal(event.duration_ms, Math.trunc(event.duration_ms));
      assert.equal(typeof event.response_bytes, "number");
      assert.equal(new Date(event.timestamp).toISOString(), event.timestamp);
      assert.equal(event.client_name, "client [redacted]");
      assert.ok(written.every((text) => text.endsWith("\n")));
    },
  );
});

test("a full heap is a memory limit, and only a hand-made InternalError passes for one", async () => {
  const codeMode = { memoryLimitBytes: 16 * 1024 * 1024 };
  await withClient({ codeMode }, async (call, logs) => {
    for (const [code, errorCode, kind, text] of [
      [
        "const a = []; while (true) a.push('x'.repeat(1e5) + a.length)",
        "code_mode_limit",
        "memory_limit",
      ],
      [
        "globalThis.kept = []; while (true) kept.push([kept.length])",
        "code_mode_limit",
        "memory_limit",
      ],
      // Too large to serialize, in the check of the value and in the sandbox after it.
      ...[64, 9, 7].map((count) => [
        `return Array(${count}).fill("a".repeat(1024 * 1024))`,
        "code_mode_limit",
        "memory_limit",
      ]),
      // Known limitation: QuickJS builds its own error with the same class and text.
      ["throw new InternalError('out of memory')", "code_mode_limit", "memory_limit"],
      ["throw new InternalError('other')", "script_error", "script", /other/],
      ["throw new Error('out of memory')", "script_error", "script"],
      ["throw 'out of memory'", "script_error", "script"],
      [
        "throw Object.assign(new Error('out of memory'), { name: 'InternalError' })",
        "script_error",
        "script",
      ],
    ]) {
      logs.length = 0;
      const result = await call("qdash_execute", { code });
      assert.equal(eventsOf(logs)[0].error_code, errorCode, code);
      const { error } = JSON.parse(textOf(result));
      assert.equal(error.kind, kind, code);
      assert.match(error.message, text ?? /out of memory/, code);
    }
  });
});

test("calls of a Code Mode script are events of their own", async () => {
  await withClient({}, async (call, logs) => {
    const result = await call("qdash_execute", {
      code: `
        await tools.qdash_list_task_results({ chipId: "C1", limit: 50 });
        try { await tools.qdash_get_forum_post({ postId: "private-post" }); } catch {}
        try { await tools.qdash_list_task_results({ limit: "private" }); } catch {}
        return "private-result";`,
    });
    assert.notEqual(result.isError, true, textOf(result));
    const events = eventsOf(logs);
    assert.deepEqual(
      events.map(({ event, tool, outcome, error_code: code, truncated }) => [
        event,
        tool,
        outcome,
        code,
        truncated,
      ]),
      [
        ["mcp.code_mode_nested_call", "qdash_list_task_results", "ok", undefined, true],
        ["mcp.code_mode_nested_call", "qdash_get_forum_post", "error", "not_found", null],
        ["mcp.code_mode_nested_call", "qdash_list_task_results", "error", "validation_error", null],
        ["mcp.tool_call", "qdash_execute", "ok", undefined, false],
      ],
    );
    assert.ok(events[0].response_bytes > 0);
    assert.doesNotMatch(logs.join("\n"), /private|tools\.|C1/);
  });
});

test("a call the script did not wait for is one cancelled event", async () => {
  chips = null;
  await withClient({}, async (call, logs) => {
    const result = await call("qdash_execute", {
      code: `
        void tools.qdash_list_chips({}).catch(() => {});
        await tools.qdash_current_time({});
        return 1;`,
    });
    assert.notEqual(result.isError, true, textOf(result));
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.deepEqual(
      eventsOf(logs).map(({ tool, error_code: code }) => [tool, code]),
      [
        ["qdash_current_time", undefined],
        ["qdash_list_chips", "cancelled"],
        ["qdash_execute", undefined],
      ],
    );
  });
});

test("a script's failure is told apart from the server's limits", async () => {
  const codeMode = { maxToolCalls: 1, maxOutputBytes: 1024, defaultTimeoutMs: 2_000 };
  await withClient({ codeMode }, async (call, logs) => {
    for (const [code, errorCode, nested = []] of [
      ["throw new Error('private')", "script_error"],
      ["return NaN", "script_error"],
      ["while (true) {}", "timeout"],
      ["return 'x'.repeat(5000)", "code_mode_limit"],
      [
        "await tools.qdash_list_chips({}); await tools.qdash_list_chips({});",
        "code_mode_limit",
        [undefined, "code_mode_limit"],
      ],
    ]) {
      logs.length = 0;
      const result = await call("qdash_execute", { code });
      assert.equal(result.isError, true, code);
      const events = eventsOf(logs);
      assert.deepEqual(
        events.map((event) => event.error_code),
        [...nested, errorCode],
        code,
      );
      assert.doesNotMatch(logs.join("\n"), /private/);
    }
    logs.length = 0;
    await call("qdash_execute", { timeoutMs: -1, code: "return 1" });
    assert.equal(eventsOf(logs)[0].error_code, "validation_error");
  });
});

test("a call refused for its size reports the size QDash returned", async () => {
  await withClient({ codeMode: { maxCallResultBytes: 20 } }, async (call, logs) => {
    const result = await call("qdash_execute", { code: "await tools.qdash_list_chips({})" });
    const [nested] = eventsOf(logs);
    assert.equal(nested.error_code, "code_mode_limit");
    assert.ok(nested.response_bytes > 20);
    // The answer's trace counts what the script received.
    assert.equal(JSON.parse(textOf(result)).calls[0].bytes, 0);
  });
});

test("a declined or unavailable approval is not an internal error", async () => {
  const post = { request: { category: "system", title: "Title", content: "Content" } };
  for (const elicit of [undefined, () => ({ action: "decline" })]) {
    await withClient({ elicit }, async (call, logs) => {
      const refused = await call("qdash_create_forum_post", post);
      assert.equal(refused.isError, true);
      assert.equal(eventsOf(logs)[0].error_code, "not_approved", textOf(refused));
    });
  }
});

test("turned off, nothing is recorded or attached, and the plain log line stays", async () => {
  await withClient({ enableTelemetry: false }, async (call, logs) => {
    await call("qdash_list_chips");
    await call("qdash_execute", { code: "return await tools.qdash_list_chips({})" });
    await call(FEEDBACK, REPORT);
    assert.deepEqual(eventsOf(logs), []);
    assert.equal(logs.filter((line) => /tools\/call/.test(line)).length, 3);
    assert.equal(received.length, 1);
    assert.equal("session_context" in received[0], false);
  });
});

test("a report carries the session's earlier calls, without itself", async () => {
  await withClient({}, async (call, logs) => {
    await call(FEEDBACK, REPORT);
    assert.equal("session_context" in received[0], false);
    chips = [500, { detail: "private-detail" }];
    await call("qdash_list_chips");
    await call("qdash_list_chips");
    chips = [200, { chips: [], total: 0 }];
    await call("qdash_list_chips");
    await call("qdash_list_chips");
    await call("qdash_execute", { code: "return await tools.qdash_list_chips({})" });

    const recorded = await call(FEEDBACK, REPORT);

    assert.match(
      textOf(recorded),
      /Feedback recorded: .*post-1 \(a known problem, now reported 2 times\)/,
    );
    const calls = received[1].session_context.recent_calls;
    assert.deepEqual(
      calls.map((entry) => [entry.tool, entry.source, entry.outcome, entry.retry_count]),
      [
        ["qdash_list_chips", "mcp", "error", 0],
        ["qdash_list_chips", "mcp", "error", 1],
        ["qdash_list_chips", "mcp", "ok", 2],
        ["qdash_list_chips", "mcp", "ok", 0],
        ["qdash_list_chips", "code_mode", "ok", 0],
        ["qdash_execute", "mcp", "ok", 0],
      ],
    );
    assert.equal(calls[0].error_code, "upstream_error");
    assert.deepEqual(Object.keys(calls[2]).sort(), [
      "duration_ms",
      "outcome",
      "response_bytes",
      "retry_count",
      "source",
      "tool",
      "truncated",
    ]);
    assert.doesNotMatch(JSON.stringify(received[1].session_context), /private/);
    // Its own calls are logged like any other.
    assert.equal(eventsOf(logs).filter(({ tool }) => tool === FEEDBACK).length, 2);
  });
});

test("a session remembers a bounded number of calls, and another session none of them", async () => {
  await withClient({}, async (call) => {
    await call("qdash_list_chips");
    for (let i = 0; i < MAX_SESSION_CALLS; i += 1) await call("qdash_current_time");
    await call(FEEDBACK, REPORT);
    const calls = received[0].session_context.recent_calls;
    assert.equal(calls.length, MAX_SESSION_CALLS);
    assert.ok(calls.every(({ tool }) => tool === "qdash_current_time"));
  });
  await withClient({}, async (call) => {
    await call(FEEDBACK, REPORT);
    assert.equal("session_context" in received[1], false);
  });
});

test("two calls refused in a row are no retry: their names may differ", async () => {
  await withClient({}, async (call) => {
    for (const name of ["one_tool", "another_tool", "another_tool"]) await call(name);
    await call(FEEDBACK, REPORT);
    const calls = received[0].session_context.recent_calls;
    assert.deepEqual(
      calls.map(({ tool, retry_count: retries }) => [tool, retries]),
      Array(3).fill(["(refused)", 0]),
    );
  });
});

test("the user sees the session's calls before they approve them", async () => {
  mode = "ask";
  let shown = "";
  const elicit = ({ message }) => {
    shown = message;
    return { action: "accept", content: { approve: true } };
  };
  await withClient({ elicit }, async (call) => {
    await call("qdash_execute", { code: "return await tools.qdash_list_chips({})" });
    chips = [500, { detail: "down" }];
    await call("qdash_list_chips");
    await call("qdash_list_chips");
    await call("not_a_tool");
    await call(FEEDBACK, REPORT);
    const lines = shown.split("\n").filter((line) => line.startsWith("- "));
    for (const [index, line] of [
      /^- qdash_list_chips \(from a Code Mode script\): ok, \d+ ms, \d+ bytes, not truncated$/,
      /^- qdash_execute: ok, \d+ ms, \d+ bytes, not truncated$/,
      /^- qdash_list_chips: error \(upstream_error\), \d+ ms, \d+ bytes$/,
      /^- qdash_list_chips: error \(upstream_error\), \d+ ms, \d+ bytes, after 1 failed$/,
      /^- \(refused\): error \(unknown_tool\), \d+ ms, \d+ bytes$/,
    ].entries()) {
      assert.match(lines[index], line);
    }
    assert.match(shown, /latest QDash tool calls, sent without arguments or results:/);
    assert.equal(received[0].session_context.recent_calls.length, lines.length);
  });
});

test("over HTTP only a stateful server knows the client and its earlier calls", async () => {
  for (const enableWrites of [true, false]) {
    received = [];
    await withRemote({ enableWrites }, async (call, logs) => {
      await call("qdash_list_chips");
      await call(FEEDBACK, REPORT);
      const events = eventsOf(logs);
      assert.deepEqual(
        events.map(({ tool }) => tool),
        ["qdash_list_chips", FEEDBACK],
      );
      for (const event of events) {
        assert.equal(event.client_name, enableWrites ? "remote-client" : undefined);
      }
      assert.equal(received[0].session_context?.recent_calls.length, enableWrites ? 1 : undefined);
    });
  }
});

test("a server that answers single requests never builds a session from a batch", async () => {
  const handler = createQDashMcpHandler({ baseUrl, log: () => undefined, enableWrites: false });
  const server = createServer((req, res) => void handler.handle(req, res));
  const url = await listen(server);
  try {
    const request = (id, name, args) => ({
      jsonrpc: "2.0",
      id,
      method: "tools/call",
      params: { name, arguments: args },
    });
    await fetch(`${url}/mcp`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${TOKEN}`,
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      },
      body: JSON.stringify([request(1, "qdash_current_time", {}), request(2, FEEDBACK, REPORT)]),
    });
    for (const report of received) assert.equal("session_context" in report, false);
  } finally {
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("a log that fails never fails the call", async () => {
  let plain = 0;
  const log = (line) => {
    if (line.startsWith("{")) throw new Error("disk full");
    plain += 1;
  };
  await withClient({ log }, async (call) => {
    assert.notEqual((await call("qdash_list_chips")).isError, true);
    assert.equal(plain, 1);
  });
});

test("dataTruncated reads what a result says about its completeness", () => {
  for (const [data, expected] of [
    [null, null],
    ["text", null],
    [[1, 2], null],
    [{}, null],
    [{ chips: [1] }, null],
    [{ truncated: true }, true],
    [{ truncated: false }, false],
    [{ has_more: true, items: [] }, true],
    [{ has_more: false, items: [], total: 9 }, false],
    [{ next_cursor: "abc", items: [1], total: 1 }, true],
    [{ next_cursor: null, items: [1], total: 1 }, false],
    [{ omitted_for_size: "Detailed evidence omitted" }, true],
    [{ task_id: "t", result: { omitted_for_size: ["invocation"] }, links: {} }, true],
    [{ result: {}, execution: { status: "ok", omitted_for_size: true } }, true],
    [{ result: { omitted_for_size: [] } }, null],
    [{ items: [1, 2], total: 5, skip: 0, limit: 2 }, true],
    [{ items: [1], total: 5, skip: 4, limit: 2 }, false],
    [{ items: [1], others: [], total: 5 }, null],
  ]) {
    assert.equal(dataTruncated(data), expected, JSON.stringify(data));
  }
  const cut = { content: [{ type: "text", text: "[1, 2\n... [truncated]" }], details: {} };
  assert.equal(resultTruncated(cut), true);
  assert.equal(
    resultTruncated({ content: [{ type: "text", text: "[truncated] is a word" }] }),
    null,
  );
});

test("errorCodeOf reads types and statuses, through causes, and never a message", () => {
  const aborted = AbortSignal.abort();
  const timedOut = new ApiTimeoutError("slow");
  for (const [error, code, signal] of [
    [new ApiError({ statusCode: 429 }), "rate_limited"],
    [new ApiError({ statusCode: 408 }), "timeout"],
    [new ApiError({ statusCode: 504 }), "timeout"],
    [new QDashTransportError("no answer"), "upstream_error"],
    [new QDashTransportError("slow", { cause: timedOut }), "timeout"],
    [new QDashTimeoutError("gave up"), "timeout"],
    [new DOMException("stop", "AbortError"), "cancelled"],
    [new Error("wrapped", { cause: new ApiError({ statusCode: 404 }) }), "not_found"],
    [new Error("404 not found, forbidden, timeout"), "internal_error"],
    ["thrown text", "internal_error"],
    [new ApiError({ statusCode: 500 }), "cancelled", aborted],
  ]) {
    assert.equal(errorCodeOf(error, signal), code, String(error));
  }
});
