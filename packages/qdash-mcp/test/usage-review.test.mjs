/**
 * The review of the `mcp-usage-review` skill on synthetic data: a T1 outlier sits beyond the first
 * page, no agent reports it, and the project's owner still finds the cut results in the usage
 * counts and recovers the outlier. QDash is a stand-in that keeps the API's contract; the API's own
 * tests are in tests/qdash/api/routers/test_mcp_usage.py.
 */
import { QDASH_MCP_VERSION } from "../src/version.ts";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

import { createQDashMcpHandler } from "../src/index.ts";

const SUMMARY = "qdash_get_mcp_usage_summary";
const RESULTS = "qdash_list_task_results";
const QUERY = { chipId: "synthetic-chip", taskName: "CheckT1" };
const OUTLIER = { qid: "57", execution_id: "synthetic-exec-57", message: "T1 9 us" };
const ROLES = {
  "admin-token": "admin",
  "owner-token": "owner",
  "editor-token": "editor",
  "viewer-token": "viewer",
};

const T1_RESULTS = Array.from({ length: 60 }, (_, index) => ({
  task_id: `synthetic-task-${index}`,
  task_name: "CheckT1",
  qid: String(index),
  chip_id: QUERY.chipId,
  status: "completed",
  execution_id: `synthetic-exec-${index}`,
  message: "T1 50 us",
  ...(String(index) === OUTLIER.qid ? OUTLIER : {}),
}));

/** What QDash was told about tool calls, as `[mcp_version, event]`. */
const recorded = [];
const forumRequests = [];

/** `GET /mcp-usage/summary` over `recorded`, as QDash answers it. */
function usageSummary(query) {
  const count = (events) => {
    const errors = events.filter(({ outcome }) => outcome === "error");
    const known = events.filter(({ truncated }) => typeof truncated === "boolean");
    const bytes = events.map((event) => event.response_bytes);
    const durations = events.map((event) => event.duration_ms);
    const mean = (values) => values.reduce((sum, value) => sum + value, 0) / values.length;
    return {
      call_count: events.length,
      error_count: errors.length,
      error_counts: Object.fromEntries(
        [...new Set(errors.map((event) => event.error_code))].map((code) => [
          code,
          errors.filter((event) => event.error_code === code).length,
        ]),
      ),
      truncated_count: known.filter(({ truncated }) => truncated).length,
      truncation_known_count: known.length,
      oversized_count: bytes.filter((size) => size >= 65_536).length,
      retry_count: events.filter((event) => event.retry_count > 0).length,
      avg_duration_ms: mean(durations),
      max_duration_ms: Math.max(...durations),
      avg_response_bytes: mean(bytes),
      max_response_bytes: Math.max(...bytes),
    };
  };
  const { source = "all", tool, sort_by: sortBy } = query;
  const selected = recorded.filter(
    ([, event]) =>
      (source === "all" || event.source === source) && (tool === undefined || event.tool === tool),
  );
  const groups = Map.groupBy(selected, ([version, event]) =>
    [event.tool, event.source, version].join("|"),
  );
  const items = [...groups].map(([key, calls]) => {
    const [name, from, version] = key.split("|");
    const counts = count(calls.map(([, event]) => event));
    return { ...counts, tool: name, source: from, mcp_version: version, client_names: ["agent"] };
  });
  const field = sortBy === "truncation" ? "truncated_count" : "error_count";
  items.sort((a, b) => b[field] - a[field] || b.call_count - a.call_count);
  return {
    window_start: "2026-01-01T00:00:00Z",
    window_end: "2026-01-08T00:00:00Z",
    oversized_threshold_bytes: 65_536,
    totals: count(selected.map(([, event]) => event)),
    items,
    total_items: items.length,
    has_more: false,
  };
}

async function fakeQDash(req, res) {
  let body = "";
  for await (const chunk of req) body += chunk;
  const json = (status, value) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  const role = ROLES[(req.headers.authorization ?? "").replace("Bearer ", "")];
  if (!role) return json(401, { detail: "Not authenticated" });
  const url = new URL(req.url, "http://qdash.test");
  const query = Object.fromEntries(url.searchParams);
  if (url.pathname === "/auth/me") {
    return json(200, { username: role, default_project_id: "synthetic-project" });
  }
  if (url.pathname === "/mcp-usage/events") {
    const report = JSON.parse(body);
    recorded.push(...report.events.map((event) => [report.mcp_version, event]));
    return void res.writeHead(204).end();
  }
  if (url.pathname.startsWith("/admin/mcp-usage/")) {
    if (role !== "admin") return json(403, { detail: "Admin required" });
    if (req.method !== "GET") return json(405, {});
    if (url.pathname === "/admin/mcp-usage/summary" && !query.project_id)
      return json(200, usageSummary(query));
    if (url.pathname === "/admin/mcp-usage/timeseries" && query.project_id === "p2") {
      return json(200, {
        window: { start: "2026-01-01T00:00:00Z", end: "2026-01-02T00:00:00Z" },
        granularity: "day",
        points: [],
      });
    }
    return json(400, { detail: "Unexpected scope" });
  }
  if (url.pathname === "/mcp-usage/summary") {
    return role === "owner"
      ? json(200, usageSummary(query))
      : json(403, { detail: "Insufficient permissions. Required: admin" });
  }
  if (url.pathname.startsWith("/forum/")) {
    forumRequests.push({ method: req.method, path: url.pathname, query });
    return json(200, { posts: [], total: 0, skip: 0, limit: 50 });
  }
  if (url.pathname === "/task-results") {
    if (query.chip_id !== QUERY.chipId) return json(404, { detail: "No such chip" });
    const rows = T1_RESULTS.filter(({ qid }) => query.qid === undefined || qid === query.qid);
    const skip = Number(query.skip ?? 0);
    const limit = Number(query.limit ?? 50);
    const items = rows.slice(skip, skip + limit);
    return json(200, { items, total: rows.length, skip, limit, status_counts: {} });
  }
  return json(404, { detail: "Not Found" });
}

const servers = [];
const listen = async (listener) => {
  const server = createServer(listener);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  servers.push(server);
  return `http://127.0.0.1:${server.address().port}`;
};
let baseUrl;

before(async () => {
  baseUrl = await listen((req, res) => void fakeQDash(req, res));
});

after(async () => {
  for (const server of servers) server.closeAllConnections();
  await Promise.all(servers.map((server) => new Promise((resolve) => server.close(resolve))));
});

const textOf = (result) => result.content.map((block) => block.text ?? "").join("\n");
const jsonOf = (result) => {
  assert.notEqual(result.isError, true, textOf(result));
  return JSON.parse(textOf(result));
};

/** Run `run(call)` as the user of `token` on an MCP server of its own, then stop the server. */
async function as(token, options, run) {
  const handler = createQDashMcpHandler({ baseUrl, log: () => undefined, ...options });
  const url = await listen((req, res) => void handler.handle(req, res));
  const client = new Client({ name: "agent", version: "1" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${url}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${token}` } },
    }),
  );
  try {
    return await run((name, args = {}) => client.callTool({ name, arguments: args }), client);
  } finally {
    await client.close();
    await handler.close();
  }
}

/** The T1 results that are far from the rest. */
const outliers = (rows) =>
  rows
    .filter(({ message }) => Number(message.split(" ")[1]) < 25)
    .map(({ qid, execution_id: executionId }) => ({ qid, executionId }));

test("an owner finds a cut T1 query nobody reported, and all pages hold the outlier", async () => {
  const expected = [{ qid: OUTLIER.qid, executionId: OUTLIER.execution_id }];

  // An agent reads one page, sees no outlier, and has no reason to complain.
  await as("editor-token", {}, async (call) => {
    const page = jsonOf(await call(RESULTS, QUERY));
    assert.deepEqual(outliers(page.items), []);
    assert.ok(page.total > page.skip + page.items.length);
    await call(RESULTS, { ...QUERY, qid: "3" });
    assert.equal((await call(RESULTS, { ...QUERY, chipId: "no-chip" })).isError, true);
  });
  assert.deepEqual(forumRequests, []);
  assert.deepEqual(
    recorded.map(([, { tool, outcome, truncated }]) => [tool, outcome, truncated]),
    [
      [RESULTS, "ok", true],
      [RESULTS, "ok", false],
      [RESULTS, "error", null],
    ],
  );
  assert.doesNotMatch(JSON.stringify(recorded), /synthetic|no-chip|T1/);

  for (const token of ["editor-token", "viewer-token"]) {
    await as(token, {}, async (call) => {
      const refused = await call(SUMMARY, { sortBy: "truncation" });
      assert.equal(refused.isError, true);
      assert.match(textOf(refused), /Only an owner of the QDash project .*\(403\)/);
      assert.doesNotMatch(textOf(refused), /qdash_list_task_results/);
    });
  }

  // The owner reviews on a read-only server.
  await as("owner-token", { enableWrites: false }, async (call, client) => {
    const { tools } = await client.listTools();
    assert.equal(tools.find(({ name }) => name === SUMMARY).annotations.readOnlyHint, true);

    const summary = textOf(await call(SUMMARY, { sortBy: "truncation" }));
    const [first] = summary.split("\n").filter((line) => line.startsWith("1. "));
    assert.equal(first, `1. ${RESULTS} | source mcp | version ${QDASH_MCP_VERSION} | calls 3`);
    const item = summary.slice(summary.indexOf(first));
    assert.match(item, /^ {3}truncated: 1\/2 \(50\.0%\), unknown for 1 of 3 calls$/m);
    assert.match(item, /^ {3}errors: 1\/3 \(33\.3%\): not_found 1$/m);

    const reports = await call("qdash_list_forum_posts", { source: "agent_feedback" });
    assert.match(textOf(reports), /posts 0\/0/);
    assert.equal(forumRequests.at(-1).query.source, "agent_feedback");

    // Reproduced: every page together is the complete set, with the outlier's own execution.
    const rows = [];
    let total;
    do {
      const page = jsonOf(await call(RESULTS, { ...QUERY, skip: rows.length }));
      rows.push(...page.items);
      total = page.total;
    } while (rows.length < total);
    assert.deepEqual(
      rows.map(({ qid }) => qid),
      T1_RESULTS.map(({ qid }) => qid),
    );
    assert.deepEqual(outliers(rows), expected);
  });
});

test("one script reads every page and the counts, which keep its calls apart", async () => {
  recorded.length = 0;
  const code = `
    const rows = [];
    let total;
    do {
      const page = await tools.${RESULTS}({ ...${JSON.stringify(QUERY)}, skip: rows.length });
      rows.push(...page.items);
      total = page.total;
    } while (rows.length < total);
    return { count: rows.length, low: rows.filter((row) => row.message === "T1 9 us") };`;
  await as("editor-token", {}, async (call) => {
    const { result } = jsonOf(await call("qdash_execute", { code }));
    assert.equal(result.count, 60);
    assert.deepEqual(
      result.low.map((row) => row.execution_id),
      [OUTLIER.execution_id],
    );
  });

  await as("owner-token", { enableWrites: false }, async (call) => {
    const script = `const { items } = await tools.${SUMMARY}({ sortBy: "truncation" });
      return items.map((item) =>
        [item.tool, item.source, item.truncated_count, item.truncation_known_count]);`;
    const { ok, result } = jsonOf(await call("qdash_execute", { code: script }));
    assert.equal(ok, true);
    // Two pages, the first of them cut, within one round trip.
    assert.deepEqual(result, [
      [RESULTS, "code_mode", 1, 2],
      ["qdash_execute", "mcp", 0, 1],
    ]);
  });
});

test("the review skill is listed in the instructions and served both ways", async () => {
  await as("owner-token", { enableWrites: false }, async (_call, client) => {
    assert.match(client.getInstructions(), /^- qdash:\/\/skills\/mcp-usage-review: Review how/m);
    for (const uri of ["qdash://skills/mcp-usage-review", "skill://mcp-usage-review/SKILL.md"]) {
      const { contents } = await client.readResource({ uri });
      assert.match(contents[0].text, /^# MCP usage review$/m, uri);
    }
  });
});

test("remote admin usage requires an explicit scope and the caller's system role", async () => {
  const summary = "qdash_get_admin_mcp_usage_summary";
  const series = "qdash_get_admin_mcp_usage_timeseries";
  const options = { enableWrites: false };
  await as("owner-token", options, async (call) => {
    for (const name of [summary, series]) {
      const denied = await call(name, { projectId: "all" });
      assert.equal(denied.isError, true);
      assert.match(textOf(denied), /system administrator.*403/);
    }
  });
  await as("admin-token", options, async (call) => {
    assert.equal((await call(summary)).isError, true);
    const all = await call(summary, { projectId: "all" });
    assert.notEqual(all.isError, true, textOf(all));
    assert.match(textOf(all), /all projects combined/);
    const scoped = await call(series, { projectId: "p2" });
    assert.notEqual(scoped.isError, true, textOf(scoped));
    assert.match(textOf(scoped), /Project: p2/);
  });
});
