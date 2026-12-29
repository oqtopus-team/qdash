import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { ElicitRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import {
  FEEDBACK_TOOL_NAMES,
  NESTED_PROPOSAL_TOOL_NAMES,
  REMOTE_READ_TOOL_NAMES,
  REMOTE_REFUSED_WRITE_TOOL_NAMES,
  REMOTE_WAIT_TOOL_NAMES,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";
import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";

import {
  CODE_MODE_TOOL_NAMES,
  createRuntimeMcpHandler,
  createQDashStdioServer,
  readOnlyByEnv,
  REMOTE_TOOL_ANNOTATIONS,
} from "../src/index.ts";

const USERS = {
  "cfmcp.a.one.signature": "alice",
  "cfmcp.a.two.signature": "alice",
  "cfmcp.a.three.signature": "alice",
  "cfmcp.b.one.signature": "bob",
  "token-alice": "alice",
  "token-bob": "bob",
};
const PROJECTS = { "p-a": ["alice"], "p-b": ["alice", "bob"] };
const PLAN = "plan-ok";

/** Every request the fake QDash received. */
const requests = [];
const writes = () => requests.filter((request) => request.method !== "GET");
let upstream;
let baseUrl;

function planBody() {
  return {
    plan_id: PLAN,
    review_digest: "digest-1",
    chip_id: "C1",
    backend_name: "qubex",
    expires_at: new Date(Date.now() + 3_600_000).toISOString(),
    target_qids: ["0", "1"],
    steps: [{ index: 1, type: "OneQubit", calls: [{ name: "CheckRabi", on_failure: "stop" }] }],
    spec: {
      name: "rabi-check",
      spec_version: 3,
      steps: [{ type: "OneQubit", tasks: ["CheckRabi"] }],
    },
  };
}

async function fakeQDash(req, res) {
  const url = new URL(req.url, "http://qdash.test");
  // Usage reports arrive whenever they are flushed (usage.test.mjs); they are no tool's request.
  if (url.pathname === "/mcp-usage/events") return void res.writeHead(204).end();
  const authorization = req.headers.authorization ?? null;
  let body = "";
  for await (const chunk of req) body += chunk;
  requests.push({ method: req.method, path: url.pathname, authorization, body });
  const json = (status, value) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  const user = USERS[(authorization ?? "").replace(/^Bearer /, "")];
  if (!user) return json(401, { detail: "Not authenticated" });
  const path = url.pathname;
  if (path === "/auth/me") return json(200, { username: user, user_id: user });
  const project = /^\/projects\/([^/]+)$/.exec(path);
  if (project) {
    const members = PROJECTS[project[1]];
    if (!members) return json(404, { detail: "not found" });
    if (!members.includes(user)) return json(403, { detail: "forbidden" });
    return json(200, { project_id: project[1], name: project[1] });
  }
  if (path === "/forum/labels")
    return json(200, {
      labels: [
        {
          key: "research-insight",
          name: "Lab insights",
          description: "Analysis choices",
          color: "#0d9488",
        },
      ],
    });
  if (path === "/forum/categories")
    return json(200, {
      categories: [
        { key: "qubit", name: "Qubit" },
        { key: "other", name: "Other" },
        { key: "general", name: "Retired", is_archived: true },
      ],
    });
  if (path === "/forum/posts/p1") return json(200, { category: "qubit" });
  if (path === "/forum/posts" && req.method === "POST") {
    const post = JSON.parse(body);
    // A QDash error that quotes the caller's credential back.
    if (post.title === "echo") return json(500, { detail: `rejected ${authorization}` });
    return json(200, { post_id: "post-1", ...post });
  }
  if (path === "/calibration-runs/plans" && req.method === "POST") return json(200, planBody());
  if (path.startsWith("/calibration-runs") && req.method === "POST") {
    return json(200, {
      execution_id: "exec-1",
      chip_id: "C1",
      status: "scheduled",
      calibration_run_id: "run-1",
      calibration_session_id: "cs-1",
      plan_id: PLAN,
      review_digest: "digest-1",
    });
  }
  if (path === `/calibration-runs/plans/${PLAN}`) return json(200, planBody());
  if (path.startsWith("/calibration-runs/plans/")) return json(404, { detail: "Plan not found" });
  if (path === "/agent-sessions") return json(200, { items: [] });
  if (path === "/agent-sessions/s1") {
    return json(200, { session_id: "s1", created_by: user, chip_id: "C1", status: "active" });
  }
  if (path === "/agent-sessions/s1/decisions" && req.method === "GET")
    return json(200, { items: [] });
  if (path === "/agent-sessions/s1/decisions") {
    return json(200, {
      decision_id: "d1",
      session_id: "s1",
      next_action: "next_task",
      evidence_snapshot: { actions: [], evaluations: [] },
    });
  }
  if (path === "/executions/e-done")
    return json(200, { execution_id: "e-done", status: "completed" });
  if (path === "/executions/e-running")
    return json(200, { execution_id: "e-running", status: "running" });
  return json(404, { detail: "Not Found" });
}

before(async () => {
  upstream = createServer((req, res) => void fakeQDash(req, res));
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  baseUrl = `http://127.0.0.1:${upstream.address().port}`;
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

const textOf = (result) =>
  result.content
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");

/**
 * An elicitation answer for the next approval: `respond(request)` returns the client's result.
 * Every request asked is recorded.
 */
function elicitations(respond) {
  const asked = [];
  return {
    asked,
    install(client) {
      client.setRequestHandler(ElicitRequestSchema, async (request, extra) => {
        asked.push(request.params);
        return respond(request.params, extra);
      });
    },
  };
}

const ACCEPT = () => ({ action: "accept", content: { approve: true } });

/**
 * A server connected in memory as alice, with a client that may elicit. Writes are the
 * server's own default unless `enableWrites` is given.
 */
async function connectInMemory({ elicit, enableWrites, waitProgressMs, approvalTimeoutMs } = {}) {
  const config = new QDashConfig({ baseUrl, apiToken: "token-alice" });
  const local = {
    connect: async () => new QDashConnection(new QDash(config)),
    secrets: new Set(["token-alice"]),
    source: "test",
  };
  const server = createQDashStdioServer(local, {
    ...(enableWrites !== undefined ? { enableWrites } : {}),
    ...(waitProgressMs ? { waitProgressMs } : {}),
    ...(approvalTimeoutMs ? { approvalTimeoutMs } : {}),
  });
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client(
    { name: "writes-test", version: "0" },
    elicit ? { capabilities: { elicitation: { form: {} } } } : {},
  );
  elicit?.install(client);
  await client.connect(clientTransport);
  return {
    client,
    async close() {
      await client.close();
      await server.close();
    },
  };
}

test("QDASH_MCP_READ_ONLY opts out of writes with 1 or true only", () => {
  for (const value of ["1", "true", "TRUE", " True "]) {
    assert.equal(readOnlyByEnv({ QDASH_MCP_READ_ONLY: value }), true, value);
  }
  for (const value of [undefined, "", "0", "false", "yes", "on", "2"]) {
    assert.equal(readOnlyByEnv({ QDASH_MCP_READ_ONLY: value }), false, String(value));
  }
});

test("read-only when asked: no write, wait, or proposal is listed or runs", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit, enableWrites: false });
  const readOnlyTools = new Set([
    ...REMOTE_READ_TOOL_NAMES,
    ...CODE_MODE_TOOL_NAMES,
    ...FEEDBACK_TOOL_NAMES,
  ]);
  try {
    const { tools } = await client.listTools();
    assert.deepEqual(new Set(tools.map((tool) => tool.name)), readOnlyTools);
    for (const tool of tools) {
      const feedback = FEEDBACK_TOOL_NAMES.includes(tool.name);
      assert.equal(tool.annotations.readOnlyHint, !feedback, tool.name);
    }
    const before = writes().length;
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "t", content: "c" } },
    });
    assert.equal(result.isError, true);
    assert.match(textOf(result), /started read-only/);
    assert.equal(elicit.asked.length, 0);
    assert.equal(writes().length, before);
  } finally {
    await close();
  }
});

test("by default: the listing with writes, its annotations, and the tools that stay refused", async () => {
  const { client, close } = await connectInMemory({ elicit: elicitations(ACCEPT) });
  try {
    const { tools } = await client.listTools();
    const byName = new Map(tools.map((tool) => [tool.name, tool]));
    const expect = (names, kind) => {
      for (const name of names) {
        if (REMOTE_REFUSED_WRITE_TOOL_NAMES.includes(name)) continue;
        const { title: _title, ...hints } = byName.get(name)?.annotations ?? {};
        assert.deepEqual(hints, REMOTE_TOOL_ANNOTATIONS[kind], name);
      }
    };
    expect(REMOTE_READ_TOOL_NAMES, "read");
    expect(REMOTE_WAIT_TOOL_NAMES, "wait");
    expect(NESTED_PROPOSAL_TOOL_NAMES, "proposal");
    expect(FEEDBACK_TOOL_NAMES, "feedback");
    expect(SESSION_GRANTED_WRITE_TOOL_NAMES, "session_granted_write");
    expect(REVIEWED_WRITE_TOOL_NAMES, "reviewed_write");
    assert.equal(byName.get("qdash_run_calibration").annotations.destructiveHint, true);
    // Each call stores a new plan under a fresh tool call ID, so a repeat is not a no-op.
    assert.equal(byName.get("qdash_create_calibration_plan").annotations.idempotentHint, false);
    for (const name of ["qdash_raw_get", "qdash_config_info", ...REMOTE_REFUSED_WRITE_TOOL_NAMES]) {
      assert.equal(byName.has(name), false, name);
    }
    const before = requests.length;
    for (const name of [
      "qdash_raw_get",
      "qdash_config_info",
      "qdash_create_forum_image_reply",
      "x",
    ]) {
      const result = await client.callTool({ name, arguments: { path: "/auth/me" } });
      assert.equal(result.isError, true, name);
    }
    assert.equal(requests.length, before);
    assert.match(client.getInstructions(), /Writes are available/);
    assert.match(client.getInstructions(), /`qdash_run_calibration`/);
  } finally {
    await close();
  }
});

test("forum discovery and validation use active keys before asking for approval", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    const before = writes().length;
    const list = await client.callTool({ name: "qdash_list_forum_categories", arguments: {} });
    assert.match(textOf(list), /qubit/);
    assert.doesNotMatch(textOf(list), /general/);
    const post = (request) =>
      client.callTool({ name: "qdash_create_forum_post", arguments: { request } });
    const invalid = await post({ title: "t", content: "c", category: "general" });
    assert.equal(invalid.isError, true);
    assert.match(textOf(invalid), /Active category keys: qubit, other/);
    assert.equal((await post({ content: "missing title" })).isError, true);
    assert.equal((await post({ title: "missing body" })).isError, true);
    assert.equal(elicit.asked.length, 0);
    assert.equal(writes().length, before);
  } finally {
    await close();
  }
});

test("a project label is discoverable and the reviewed key reaches the new thread", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    const before = writes().length;
    const list = await client.callTool({ name: "qdash_list_forum_labels", arguments: {} });
    assert.match(textOf(list), /research-insight/);
    assert.match(textOf(list), /Lab insights/);
    assert.equal(elicit.asked.length, 0);
    assert.equal(writes().length, before);
    const request = {
      category: "qubit",
      title: "[Research Insight] Weekly comparisons",
      content: "Weight each qubit equally.",
      labels: ["research-insight"],
    };
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request },
    });
    assert.equal(result.isError, undefined, textOf(result));
    assert.equal(elicit.asked.length, 1);
    assert.ok(elicit.asked[0].message.includes('Labels: ["research-insight"]'));
    assert.deepEqual(
      writes()
        .slice(before)
        .map((call) => JSON.parse(call.body)),
      [request],
    );
  } finally {
    await close();
  }
});

test("a reviewed write runs once, only after the user approves it through elicitation", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    const before = writes().length;
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "Rabi drift", content: "Q0 drifted" } },
    });
    assert.equal(result.isError, undefined, textOf(result));
    assert.equal(elicit.asked.length, 1);
    const [asked] = elicit.asked;
    assert.match(asked.message, /Publish a forum post/);
    assert.match(asked.message, /Title: Rabi drift\n\nContent\nQ0 drifted/);
    assert.deepEqual(asked.requestedSchema.required, ["approve"]);
    assert.equal(asked.requestedSchema.properties.approve.default, true);
    const sent = writes().slice(before);
    assert.deepEqual(
      sent.map((request) => [request.method, request.path]),
      [["POST", "/forum/posts"]],
    );
    assert.match(asked.message, /Category: other/);
    assert.deepEqual(JSON.parse(sent[0].body), {
      category: "other",
      title: "Rabi drift",
      content: "Q0 drifted",
    });
  } finally {
    await close();
  }
});

test("forum approval preserves multiline replies and extra fields, and leaves edits unchecked", async () => {
  const elicit = elicitations(() => ({ action: "decline" }));
  const { client, close } = await connectInMemory({ elicit });
  try {
    const before = writes().length;
    const content = "Q7 の測定結果\n2nd line";
    await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { parent_id: "p1", chip_id: "C1", content, labels: ["test"] } },
    });
    await client.callTool({
      name: "qdash_create_forum_evidence_reply",
      arguments: {
        parentPostId: "p1",
        taskId: "t1",
        interpretation: content,
        includeFigures: false,
      },
    });
    await client.callTool({
      name: "qdash_update_forum_post",
      arguments: { postId: "p1", request: { content } },
    });
    const [reply, evidence] = elicit.asked;
    assert.match(reply.message, /Category: qubit/);
    assert.deepEqual(
      elicit.asked.map((form) => form.requestedSchema.properties.approve.default),
      [true, true, false],
    );
    assert.match(
      reply.message,
      /Publish a forum reply.*Chip: C1.*Labels: .*"test".*Parent post: p1/s,
    );
    assert.match(evidence.message, /Parent post: p1.*Task: t1.*Include figures: false/s);
    for (const form of [reply, evidence]) assert.ok(form.message.endsWith(content));
    assert.equal(writes().length, before);
  } finally {
    await close();
  }
});

test("a declined, cancelled, unchecked, failed, or timed-out approval sends no write", async () => {
  const answers = [
    () => ({ action: "decline" }),
    () => ({ action: "cancel" }),
    () => ({ action: "accept", content: { approve: false } }),
    () => ({ action: "accept", content: {} }),
    () => {
      throw new Error("client UI crashed");
    },
  ];
  for (const answer of answers) {
    const elicit = elicitations(answer);
    const { client, close } = await connectInMemory({ elicit });
    try {
      const before = writes().length;
      const result = await client.callTool({
        name: "qdash_create_forum_post",
        arguments: { request: { title: "t", content: "c" } },
      });
      assert.equal(result.isError, true, String(answer));
      assert.match(textOf(result), /was not run/);
      assert.equal(elicit.asked.length, 1);
      assert.equal(writes().length, before, String(answer));
    } finally {
      await close();
    }
  }
});

test("an approval the user does not answer in time refuses the write", async () => {
  const elicit = elicitations(() => new Promise(() => undefined));
  const { client, close } = await connectInMemory({ elicit, approvalTimeoutMs: 50 });
  try {
    const before = writes().length;
    const started = Date.now();
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "t", content: "c" } },
    });
    assert.equal(result.isError, true);
    assert.match(textOf(result), /did not approve it .*timed out/);
    assert.equal(elicit.asked.length, 1);
    assert.ok(Date.now() - started < 1000);
    assert.equal(writes().length, before);
  } finally {
    await close();
  }
});

test("a client without form elicitation cannot run a reviewed write; no argument approves one", async () => {
  const { client, close } = await connectInMemory({});
  try {
    const before = requests.length;
    for (const args of [
      { request: { title: "t", content: "c" } },
      { request: { title: "t", content: "c" }, confirmWrite: true, approve: true },
    ]) {
      const result = await client.callTool({ name: "qdash_create_forum_post", arguments: args });
      assert.equal(result.isError, true);
      assert.match(textOf(result), /does not support form elicitation/);
    }
    // Refused before any QDash request: not even a stored plan is fetched.
    const run = await client.callTool({
      name: "qdash_run_calibration",
      arguments: { chipId: "C1", planId: PLAN },
    });
    assert.equal(run.isError, true);
    // Only the user's default project was asked for: no plan read, no write.
    assert.ok(requests.slice(before).every(({ path }) => path === "/auth/me"));
  } finally {
    await close();
  }
});

test("qdash_run_calibration shows the stored plan it runs; problems or an unreadable plan ask nothing", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    let before = writes().length;
    const run = await client.callTool({
      name: "qdash_run_calibration",
      arguments: { chipId: "C1", planId: PLAN },
    });
    assert.equal(run.isError, undefined, textOf(run));
    assert.equal(elicit.asked.length, 1);
    assert.match(
      elicit.asked[0].message,
      /Stored calibration plan plan-ok 'rabi-check' on chip C1/,
    );
    assert.equal(elicit.asked[0].requestedSchema.properties.approve.default, false);
    assert.match(elicit.asked[0].message, /Review digest digest-1/);
    const started = writes().slice(before);
    assert.equal(started.length, 1);
    assert.match(started[0].path, /^\/calibration-runs/);
    assert.match(started[0].body, /digest-1/);

    for (const [args, message] of [
      [{ chipId: "C1", planId: "plan-missing" }, /plan-missing|not found/i],
      [{ chipId: "C2", planId: PLAN }, /is for chip C1, not C2/],
      [{ chipId: "C1", planId: PLAN, spec: { steps: [] } }, /exactly one of spec and planId/],
    ]) {
      before = writes().length;
      const refused = await client.callTool({ name: "qdash_run_calibration", arguments: args });
      assert.equal(refused.isError, true, JSON.stringify(args));
      assert.match(textOf(refused), message);
      assert.equal(writes().length, before);
    }
    assert.equal(elicit.asked.length, 1, "no approval was asked for a call that cannot run");
  } finally {
    await close();
  }
});

test("the proposal and a session-granted write run without per-call approval", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    let before = writes().length;
    const plan = await client.callTool({
      name: "qdash_create_calibration_plan",
      arguments: { chipId: "C1", spec: { spec_version: 3, steps: [] } },
    });
    assert.equal(plan.isError, undefined, textOf(plan));
    assert.match(textOf(plan), /plan-ok/);
    assert.deepEqual(
      writes()
        .slice(before)
        .map((request) => [request.method, request.path]),
      [["POST", "/calibration-runs/plans"]],
    );

    before = writes().length;
    const decision = await client.callTool({
      name: "qdash_record_agent_decision",
      arguments: { sessionId: "s1", interpretation: "Rabi fit is clean", nextAction: "next_task" },
    });
    assert.equal(decision.isError, undefined, textOf(decision));
    assert.deepEqual(
      writes()
        .slice(before)
        .map((request) => [request.method, request.path]),
      [["POST", "/agent-sessions/s1/decisions"]],
    );
    assert.equal(elicit.asked.length, 0);
  } finally {
    await close();
  }
});

test("a wait reports progress while it waits and stops when the call is cancelled", async () => {
  const { client, close } = await connectInMemory({
    elicit: elicitations(ACCEPT),
    waitProgressMs: 20,
  });
  try {
    const progress = [];
    const controller = new AbortController();
    const waiting = client.callTool(
      {
        name: "qdash_wait_execution",
        arguments: { executionId: "e-running", pollIntervalSeconds: 0.05 },
      },
      undefined,
      {
        signal: controller.signal,
        onprogress: (update) => {
          progress.push(update);
          if (progress.length === 3) controller.abort();
        },
      },
    );
    await assert.rejects(waiting, /abort/i);
    assert.ok(progress.length >= 3);
    assert.match(progress[0].message, /qdash_wait_execution: still waiting/);
    assert.ok(progress[1].progress > progress[0].progress);
    // The server stops polling once the cancellation arrives.
    await new Promise((resolve) => setTimeout(resolve, 100));
    const polls = requests.filter((request) => request.path === "/executions/e-running").length;
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(
      requests.filter((request) => request.path === "/executions/e-running").length,
      polls,
    );

    const done = await client.callTool({
      name: "qdash_wait_execution",
      arguments: { executionId: "e-done" },
    });
    assert.match(textOf(done), /completed/);
  } finally {
    await close();
  }
});

test("the caller's token is scrubbed from the approval message, progress, and errors", async () => {
  const elicit = elicitations(ACCEPT);
  const { client, close } = await connectInMemory({ elicit });
  try {
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "echo", content: "token-alice" } },
    });
    assert.equal(elicit.asked.length, 1);
    assert.doesNotMatch(elicit.asked[0].message, /token-alice/);
    assert.match(elicit.asked[0].message, /\[redacted\]/);
    assert.equal(result.isError, true);
    assert.doesNotMatch(textOf(result), /token-alice/);
  } finally {
    await close();
  }
});

/** The remote endpoint with writes enabled, on its own HTTP server. */
async function remoteServer(options = {}) {
  const logs = [];
  // Writes and sessions are the handler's default; `options` may turn them off.
  const handler = createRuntimeMcpHandler({
    enableAccess: false,
    baseUrl,
    waitProgressMs: 20,
    log: (message) => logs.push(message),
    ...options,
  });
  const server = createServer((req, res) => {
    if (options.enableAccess) req.headers.host = "lab.example.org";
    void handler.handle(req, res);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const url = new URL(`http://127.0.0.1:${server.address().port}/mcp`);
  return {
    handler,
    url,
    logs,
    async close() {
      await handler.close();
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
    },
  };
}

async function connectRemote(url, headers, elicit) {
  const transport = new StreamableHTTPClientTransport(url, { requestInit: { headers } });
  const client = new Client(
    { name: "remote-writes", version: "0" },
    elicit ? { capabilities: { elicitation: { form: {} } } } : {},
  );
  elicit?.install(client);
  await client.connect(transport);
  return { client, transport };
}

const alice = { Authorization: "Bearer token-alice", "X-Project-Id": "p-b" };

test("remote: sessions carry elicitation; a reviewed write runs only when approved", async () => {
  const remote = await remoteServer();
  const accept = elicitations(ACCEPT);
  const decline = elicitations(() => ({ action: "decline" }));
  try {
    const approved = await connectRemote(remote.url, alice, accept);
    assert.ok(approved.transport.sessionId);
    assert.equal(remote.handler.sessions, 1);
    let before = writes().length;
    const ok = await approved.client.callTool({
      name: "qdash_run_calibration",
      arguments: { chipId: "C1", planId: PLAN },
    });
    assert.equal(ok.isError, undefined, textOf(ok));
    assert.match(accept.asked[0].message, /Stored calibration plan plan-ok/);
    assert.doesNotMatch(accept.asked[0].message, /token-alice/);
    assert.equal(writes().slice(before).length, 1);

    const declined = await connectRemote(remote.url, alice, decline);
    before = writes().length;
    const refused = await declined.client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "t", content: "c" } },
    });
    assert.equal(refused.isError, true);
    assert.equal(writes().length, before);

    const plain = await connectRemote(remote.url, alice);
    const noElicitation = await plain.client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "t", content: "c" } },
    });
    assert.match(textOf(noElicitation), /does not support form elicitation/);
    assert.equal(writes().length, before);

    // Progress reaches a remote client over the session's stream.
    const progress = [];
    const controller = new AbortController();
    await assert.rejects(
      approved.client.callTool(
        {
          name: "qdash_wait_execution",
          arguments: { executionId: "e-running", pollIntervalSeconds: 0.05 },
        },
        undefined,
        {
          signal: controller.signal,
          onprogress: (update) => {
            progress.push(update.message);
            if (progress.length === 2) controller.abort();
          },
        },
      ),
      /abort/i,
    );
    assert.match(progress[0], /still waiting/);
    for (const { client } of [approved, declined, plain]) await client.close();
    assert.ok(remote.logs.every((line) => !line.includes("token-alice")));
  } finally {
    await remote.close();
  }
});

/** A raw request to the endpoint, as a client that is not the MCP SDK would send it. */
async function raw(url, method, headers, body) {
  const response = await fetch(url, {
    method,
    headers: {
      Accept: "application/json, text/event-stream",
      "Content-Type": "application/json",
      ...headers,
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  await response.body?.cancel();
  return response.status;
}

test("remote: a session answers only its creator's token and project, and DELETE ends it", async () => {
  const remote = await remoteServer();
  try {
    const { client, transport } = await connectRemote(remote.url, alice, elicitations(ACCEPT));
    const sessionId = transport.sessionId;
    const list = { jsonrpc: "2.0", id: 9, method: "tools/list" };
    const session = { "Mcp-Session-Id": sessionId, "Mcp-Protocol-Version": "2025-06-18" };
    // Another user, the same user in another project, or no project: as if there were none.
    for (const headers of [
      { Authorization: "Bearer token-bob", "X-Project-Id": "p-b" },
      { Authorization: "Bearer token-alice", "X-Project-Id": "p-a" },
      { Authorization: "Bearer token-alice" },
    ]) {
      assert.equal(await raw(remote.url, "POST", { ...headers, ...session }, list), 404);
      assert.equal(await raw(remote.url, "DELETE", { ...headers, ...session }), 404);
    }
    assert.equal(await raw(remote.url, "POST", { ...alice, "Mcp-Session-Id": "nope" }, list), 404);
    assert.equal(await raw(remote.url, "GET", alice), 400);
    assert.equal(remote.handler.sessions, 1);
    // The creator still works, then ends the session.
    assert.ok((await client.listTools()).tools.length > 0);
    assert.equal(await raw(remote.url, "DELETE", { ...alice, ...session }), 200);
    assert.equal(remote.handler.sessions, 0);
    assert.equal(await raw(remote.url, "POST", { ...alice, ...session }, list), 404);
    await client.close();
  } finally {
    await remote.close();
  }
});

test("remote: sessions are bounded, idle ones expire, and close() ends them all", async () => {
  const remote = await remoteServer({ maxSessions: 2, sessionIdleTtlMs: 50 });
  try {
    const first = await connectRemote(remote.url, alice);
    await connectRemote(remote.url, alice);
    assert.equal(remote.handler.sessions, 2);
    const initialize = {
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "x", version: "0" },
      },
    };
    // Full until the two are idle past the TTL; then they make room.
    assert.equal(await raw(remote.url, "POST", alice, initialize), 503);
    await new Promise((resolve) => setTimeout(resolve, 80));
    assert.equal(await raw(remote.url, "POST", alice, initialize), 200);
    assert.ok(remote.handler.sessions <= 2);
    await assert.rejects(first.client.listTools());
    await remote.handler.close();
    assert.equal(remote.handler.sessions, 0);
  } finally {
    await remote.close();
  }
});

test("remote, draining: a running call still gets its approval; nothing new is admitted", async () => {
  const remote = await remoteServer();
  const statuses = {};
  const initialize = {
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "x", version: "0" },
    },
  };
  let session;
  // The shutdown starts while the user is being asked: the answer must still get through.
  const approval = elicitations(async () => {
    remote.handler.drain();
    const list = { jsonrpc: "2.0", id: 9, method: "tools/list" };
    const cancelled = {
      jsonrpc: "2.0",
      method: "notifications/cancelled",
      params: { requestId: 12345, reason: "test" },
    };
    statuses.initialize = await raw(remote.url, "POST", alice, initialize);
    statuses.list = await raw(remote.url, "POST", { ...alice, ...session }, list);
    statuses.mixed = await raw(remote.url, "POST", { ...alice, ...session }, [cancelled, list]);
    statuses.stream = await raw(remote.url, "GET", { ...alice, ...session });
    statuses.unknown = await raw(
      remote.url,
      "POST",
      { ...alice, "Mcp-Session-Id": "nope" },
      cancelled,
    );
    statuses.otherCaller = await raw(
      remote.url,
      "POST",
      { Authorization: "Bearer token-bob", "X-Project-Id": "p-b", ...session },
      cancelled,
    );
    statuses.cancelled = await raw(remote.url, "POST", { ...alice, ...session }, cancelled);
    return ACCEPT();
  });
  try {
    const { client, transport } = await connectRemote(remote.url, alice, approval);
    session = { "Mcp-Session-Id": transport.sessionId, "Mcp-Protocol-Version": "2025-06-18" };
    const before = writes().length;
    const result = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { title: "t", content: "c" } },
    });
    assert.equal(result.isError, undefined, textOf(result));
    assert.equal(writes().length, before + 1);
    assert.deepEqual(statuses, {
      initialize: 503,
      list: 503,
      mixed: 503,
      stream: 503,
      unknown: 503,
      otherCaller: 503,
      cancelled: 202,
    });
    // After the running call, the session takes no new call either.
    await assert.rejects(client.listTools());
    assert.equal(writes().length, before + 1);
    assert.equal(await raw(remote.url, "DELETE", { ...alice, ...session }), 200);
    assert.equal(remote.handler.sessions, 0);
  } finally {
    await remote.close();
  }
});

test("remote read-only stays stateless: GET and DELETE are 405 and no session is kept", async () => {
  const remote = await remoteServer({ enableWrites: false });
  try {
    assert.equal(await raw(remote.url, "GET", alice), 405);
    assert.equal(await raw(remote.url, "DELETE", alice), 405);
    const { client, transport } = await connectRemote(remote.url, alice);
    assert.equal(transport.sessionId, undefined);
    const { tools } = await client.listTools();
    assert.deepEqual(
      tools.filter((tool) => tool.annotations.readOnlyHint !== true).map((tool) => tool.name),
      [...FEEDBACK_TOOL_NAMES],
    );
    assert.equal(remote.handler.sessions, 0);
    await client.close();
  } finally {
    await remote.close();
  }
});

test("Access sessions use current assertions and preserve write approvals and project ownership", async () => {
  const remote = await remoteServer({ enableAccess: true, webUrl: "https://lab.example.org" });
  const url = new URL("/mcp/p-b", remote.url);
  const headers = { "cf-access-jwt-assertion": "a.one.signature" };
  const form = elicitations(ACCEPT);
  const approved = await connectRemote(url, headers, form);
  const plain = await connectRemote(url, headers);
  const declined = await connectRemote(
    url,
    headers,
    elicitations(() => ({ action: "decline" })),
  );
  try {
    const post = {
      name: "qdash_create_forum_post",
      arguments: { request: { category: "qubit", title: "t", content: "c" } },
    };
    const before = writes().length;
    for (const caller of [plain, declined]) {
      assert.equal((await caller.client.callTool(post)).isError, true);
    }
    assert.equal(writes().length, before);
    for (const [path, assertion] of [
      ["/mcp/p-b", "b.one.signature"],
      ["/mcp/p-a", "a.one.signature"],
    ]) {
      const res = await fetch(new URL(path, url), {
        method: "POST",
        headers: {
          "cf-access-jwt-assertion": assertion,
          "mcp-session-id": approved.transport.sessionId,
          "content-type": "application/json",
          accept: "application/json, text/event-stream",
        },
        body: JSON.stringify({ jsonrpc: "2.0", method: "tools/list", id: 7 }),
      });
      assert.equal(res.status, 404);
      await res.text();
    }
    headers["cf-access-jwt-assertion"] = "a.two.signature";
    const result = await approved.client.callTool(post);
    assert.equal(result.isError, undefined, textOf(result));
    assert.equal(writes().at(-1).authorization, "Bearer cfmcp.a.two.signature");
    const run = await approved.client.callTool({
      name: "qdash_run_calibration",
      arguments: { chipId: "C1", planId: PLAN },
    });
    assert.equal(run.isError, undefined, textOf(run));
    assert.equal(form.asked.length, 2);
    assert.equal(writes().length, before + 2);
    assert.doesNotMatch(JSON.stringify(form.asked), /signature/);
  } finally {
    await Promise.all([approved.client.close(), plain.client.close(), declined.client.close()]);
    await remote.close();
  }
});

test("Access: a write approved with a refreshed assertion no longer uses the expired one", async () => {
  const remote = await remoteServer({ enableAccess: true, webUrl: "https://lab.example.org" });
  const headers = { "cf-access-jwt-assertion": "a.three.signature" };
  const expired = "cfmcp.a.three.signature";
  const form = elicitations(() => {
    // Cloudflare refreshed the user's sign-in while the approval was open.
    headers["cf-access-jwt-assertion"] = "a.two.signature";
    delete USERS[expired];
    return ACCEPT();
  });
  const { client } = await connectRemote(new URL("/mcp/p-b", remote.url), headers, form);
  const calls = [
    {
      name: "qdash_create_forum_post",
      arguments: { request: { category: "qubit", title: "t", content: "c" } },
    },
    { name: "qdash_run_calibration", arguments: { chipId: "C1", planId: PLAN } },
  ];
  try {
    for (const call of calls) {
      headers["cf-access-jwt-assertion"] = "a.three.signature";
      USERS[expired] = "alice";
      const before = writes().length;
      const result = await client.callTool(call);
      assert.equal(result.isError, undefined, textOf(result));
      assert.equal(writes().length, before + 1);
      assert.equal(writes().at(-1).authorization, "Bearer cfmcp.a.two.signature");
    }
    // An error quoting the refreshed credential is scrubbed too.
    headers["cf-access-jwt-assertion"] = "a.three.signature";
    USERS[expired] = "alice";
    const echoed = await client.callTool({
      name: "qdash_create_forum_post",
      arguments: { request: { category: "qubit", title: "echo", content: "c" } },
    });
    assert.equal(echoed.isError, true);
    assert.match(textOf(echoed), /rejected Bearer \[redacted\]/);
    assert.doesNotMatch(JSON.stringify(echoed), /signature/);
    assert.equal(form.asked.length, 3);
  } finally {
    USERS[expired] = "alice";
    await client.close();
    await remote.close();
  }
});
