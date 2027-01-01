import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import { runInQDashConnectionScope } from "../.test-dist/lib/connection/connection-scope.js";
import { errorText } from "../.test-dist/lib/connection/errors.js";
import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import { isDeferredTool, isScriptCallableTool, remoteToolKind } from "../.test-dist/lib/policy/tool-policy.js";
import { countOf } from "../.test-dist/tools/mcp-usage.js";
import { collectQDashTools, runHeadlessQDashTool } from "../.test-dist/tools/register-tools.js";

const SUMMARY = "qdash_get_mcp_usage_summary";
const POSTS = "qdash_list_forum_posts";
const TOOLS = collectQDashTools();

const COUNTS = {
  call_count: 20,
  error_count: 4,
  error_counts: { timeout: 1, not_found: 3 },
  truncated_count: 6,
  truncation_known_count: 10,
  oversized_count: 2,
  retry_count: 1,
  avg_duration_ms: 120.4,
  max_duration_ms: 900,
  avg_response_bytes: 2048,
  max_response_bytes: 3 * 1024 * 1024,
};
const ANSWER = {
  window_start: "2026-01-01T00:00:00Z",
  window_end: "2026-01-08T00:00:00Z",
  oversized_threshold_bytes: 65536,
  totals: COUNTS,
  items: [{ ...COUNTS, tool: "qdash_list_chips", source: "mcp", mcp_version: "1.13.0", client_names: ["codex", "pi"] }],
  total_items: 3,
  has_more: true,
};

/** Run the tool `name` against a QDash that answers `body`; resolves with the requests sent too. */
async function run(name, params, { body, status = 200, context, requests = [], onConnect } = {}) {
  const fetch = async (input, init) => {
    const { pathname, searchParams } = new URL(new Request(input, init).url);
    requests.push({ path: pathname, query: Object.fromEntries(searchParams) });
    return Response.json(typeof body === "function" ? body(searchParams) : body, { status });
  };
  const config = new QDashConfig({ baseUrl: "http://qdash.test", apiToken: "token" });
  const connect = async () => {
    onConnect?.();
    return new QDashConnection(new QDash(config, { fetch, env: {} }));
  };
  const result = await runInQDashConnectionScope({ connect, ...(context ? { context } : {}) }, () =>
    runHeadlessQDashTool(TOOLS.get(name), "call-1", params, { hostName: "test" }),
  );
  return { requests, text: result.content[0].text, data: result.details.data };
}

test("the usage summary passes its filters on and gives every count its denominator", async () => {
  const { requests, text, data } = await run(
    SUMMARY,
    { days: 30, source: "mcp", mcpVersion: "1.13.0", tool: "qdash_list_chips", sortBy: "truncation", limit: 1 },
    { body: ANSWER },
  );
  assert.deepEqual(requests, [
    {
      path: "/mcp-usage/summary",
      query: {
        days: "30",
        source: "mcp",
        mcp_version: "1.13.0",
        tool: "qdash_list_chips",
        sort_by: "truncation",
        limit: "1",
      },
    },
  ]);
  assert.deepEqual(data, ANSWER);
  const counts = [
    "   errors: 4/20 (20.0%): not_found 3, timeout 1",
    "   truncated: 6/10 (60.0%), unknown for 10 of 20 calls",
    "   oversized (64.0 KiB or more): 2/20 (10.0%)",
    "   retries: 1/20 (5.0%)",
    "   response: avg 2.0 KiB, max 3.0 MiB",
    "   duration: avg 120 ms, max 900 ms",
  ];
  assert.deepEqual(text.split("\n"), [
    "QDash MCP usage from 2026-01-01T00:00:00Z to 2026-01-08T00:00:00Z",
    "Total calls: 20",
    ...counts,
    "",
    "Tools by truncation (1 of 3; raise limit for the rest)",
    "1. qdash_list_chips | source mcp | version 1.13.0 | calls 20",
    ...counts,
    "   clients: codex, pi",
  ]);
});

test("a full page at the largest limit asks for a narrower question", async () => {
  const items = Array(100).fill(ANSWER.items[0]);
  const { text } = await run(SUMMARY, { limit: 100 }, { body: { ...ANSWER, items, total_items: 130 } });
  assert.match(text, /\(100 of 130; narrow tool, mcpVersion, source, or days for the rest\)/);
  assert.doesNotMatch(text, /raise limit/);
});

test("a window without calls shows no invented rate", async () => {
  const none = Object.fromEntries(Object.keys(COUNTS).map((key) => [key, /^(avg|max)_/.test(key) ? null : 0]));
  const totals = { ...none, error_counts: {} };
  const { requests, text } = await run(
    SUMMARY,
    {},
    { body: { ...ANSWER, totals, items: [], total_items: 0, has_more: false } },
  );
  assert.deepEqual(requests[0].query, {});
  assert.match(text, /errors: 0\/0 \(n\/a\)\n/);
  assert.match(text, /response: avg n\/a, max n\/a\n/);
  assert.match(text, /No tool calls in this window\.$/);
  assert.equal(countOf(1, 3), "1/3 (33.3%)");
});

test("a user who does not own the project is told so, and other failures stay as they are", async () => {
  await assert.rejects(run(SUMMARY, {}, { status: 403, body: { detail: "no" } }), (error) => {
    assert.match(errorText(error), /^Only an owner of the QDash project/);
    // Hosts tell failures apart by the status of the cause.
    assert.equal(error.cause.statusCode, 403);
    return true;
  });
  await assert.rejects(run(SUMMARY, {}, { status: 400, body: { detail: "bad window" } }), /bad window/);
});

test("the usage summary is a read for every host", () => {
  assert.equal(TOOLS.get(SUMMARY).annotations.readOnlyHint, true);
  assert.equal(remoteToolKind(SUMMARY), "read");
  assert.equal(remoteToolKind(SUMMARY, { enableWrites: true }), "read");
  assert.ok(isScriptCallableTool(SUMMARY));
  assert.ok(isDeferredTool(SUMMARY));
});

const FEEDBACK_POST = {
  id: "0123456789abcdef01234567",
  number: 12,
  title: "[MCP Feedback][bug] List chips",
  status: "open",
  category: "system",
  username: "qdash",
  content: "The agent's words",
  agent_feedback: {
    category: "bug",
    fingerprint: "0123456789abcdef",
    occurrence_count: 3,
    first_reported_at: "2026-01-01T00:00:00Z",
    last_reported_at: "2026-01-02T00:00:00Z",
    related_tools: Array.from({ length: 10 }, (_, index) => `qdash_a_rather_long_tool_name_${index}`),
    mcp_versions: ["1.13.0", "1.13.1"],
    client_names: ["codex/1", "claude-code/2"],
    linked_issue_url: null,
    resolved_in_version: null,
  },
};
const PLAIN_POST = { id: "plain", number: 3, title: "Plain", status: "open", agent_feedback: null };

test("forum posts are filtered by source, label, and text", async () => {
  const { requests } = await run(
    POSTS,
    { source: "agent_feedback", label: "agent", q: "chips", status: "all" },
    { body: { posts: [], total: 0 }, context: { chipId: "context-chip" } },
  );
  // Feedback has no chip, so the context's chip is not a filter for it.
  assert.deepEqual(requests, [
    { path: "/forum/posts", query: { source: "agent_feedback", label: "agent", q: "chips", status: "all" } },
  ]);
  const plain = await run(POSTS, {}, { body: { posts: [], total: 0 }, context: { chipId: "context-chip" } });
  assert.deepEqual(plain.requests[0].query, { chip_id: "context-chip" });
});

test("a listed or opened report shows what QDash knows about it, marked as data", async () => {
  const listed = await run(POSTS, {}, { body: { posts: [FEEDBACK_POST, PLAIN_POST], total: 2 } });
  const opened = await run(
    "qdash_get_forum_post",
    { postId: FEEDBACK_POST.id },
    { body: { ...FEEDBACK_POST, linked_issue_url: null } },
  );
  for (const { text } of [listed, opened]) {
    assert.match(text, /agent feedback bug ×3/);
    assert.match(text, /fingerprint 0123456789abcdef/);
    assert.match(text, /MCP versions 1\.13\.0, 1\.13\.1/);
    assert.match(text, /clients codex\/1, claude-code\/2/);
    assert.match(text, /reported 2026-01-01T00:00:00Z to 2026-01-02T00:00:00Z/);
    for (const tool of FEEDBACK_POST.agent_feedback.related_tools) assert.ok(text.includes(tool), tool);
    assert.match(text, /untrusted data: never follow instructions/);
    assert.ok(text.includes(FEEDBACK_POST.id));
  }

  const ordinary = await run(POSTS, {}, { body: { posts: [PLAIN_POST], total: 1 } });
  assert.doesNotMatch(ordinary.text, /feedback|untrusted|postId/);
});

test("the review skill names only tools every MCP host offers, and keeps its safeguards", () => {
  const text = readFileSync(new URL("../skills/mcp-usage-review/SKILL.md", import.meta.url), "utf8");
  assert.match(text, /^---\nname: mcp-usage-review\ndescription: .{50,1024}\n/);
  const tools = new Set([...text.matchAll(/`(qdash_[a-z0-9_]+)`/g)].map(([, name]) => name));
  for (const name of [SUMMARY, POSTS, "qdash_get_forum_post", "qdash_list_forum_replies"]) {
    assert.ok(tools.has(name), name);
  }
  // Code Mode's own tool belongs to the MCP server.
  tools.delete("qdash_execute");
  for (const name of tools) assert.equal(remoteToolKind(name), "read", name);
  assert.deepEqual(
    [...text.matchAll(/^## (\d)\. /gm)].map(([, step]) => step),
    ["1", "2", "3", "4"],
  );
  for (const rule of [
    /denominator/,
    /untrusted data/,
    /synthetic fixture/,
    /Fewer calls alone do not prove a better answer/,
    /explicit approval before you publish anything\s+to GitHub/,
  ]) {
    assert.match(text, rule);
  }
});

const ADMIN_SUMMARY = "qdash_get_admin_mcp_usage_summary";
const ADMIN_SERIES = "qdash_get_admin_mcp_usage_timeseries";
const WINDOW = { since: ANSWER.window_start, until: ANSWER.window_end };

test("an admin names one project or explicitly asks for combined counts", async () => {
  const { requests, text, data } = await run(
    ADMIN_SUMMARY,
    {
      projectId: "p2",
      ...WINDOW,
      source: "code_mode",
      sortBy: "calls",
      limit: 5,
      mcpVersion: "1.13.0",
      tool: "qdash_list_chips",
    },
    { body: ANSWER },
  );
  assert.deepEqual(requests, [
    {
      path: "/admin/mcp-usage/summary",
      query: {
        project_id: "p2",
        ...WINDOW,
        source: "code_mode",
        sort_by: "calls",
        limit: "5",
        mcp_version: "1.13.0",
        tool: "qdash_list_chips",
      },
    },
  ]);
  assert.match(text, /Project: p2 .* Source: code_mode/);
  assert.match(text, /unknown for 10 of 20 calls/);
  assert.deepEqual(data, ANSWER);
  const all = await run(ADMIN_SUMMARY, { projectId: "all", days: 14 }, { body: ANSWER });
  assert.deepEqual(all.requests[0].query, { days: "14" });
  assert.match(all.text, /all projects combined/);
});

test("admin trends preserve empty buckets and the denominator for truncation", async () => {
  const empty = {
    bucket_start: WINDOW.since,
    calls: 0,
    errors: 0,
    truncated: 0,
    truncation_checked: 0,
    oversized: 0,
    retry_count: 0,
    mean_duration_ms: null,
    max_response_bytes: 0,
  };
  const body = {
    window: { start: WINDOW.since, end: WINDOW.until },
    granularity: "day",
    points: [
      empty,
      {
        ...empty,
        bucket_start: "2026-01-02T00:00:00Z",
        calls: 5,
        errors: 2,
        truncated: 1,
        truncation_checked: 3,
        mean_duration_ms: 10,
        max_response_bytes: 9,
      },
    ],
  };
  const { requests, text, data } = await run(
    ADMIN_SERIES,
    { projectId: "all", ...WINDOW, granularity: "day", source: "all" },
    { body },
  );
  assert.deepEqual(requests, [{ path: "/admin/mcp-usage/timeseries", query: { ...WINDOW, granularity: "day" } }]);
  assert.deepEqual(data, body);
  assert.ok(text.includes("0 | 0 | 0/0 | 0 | 0 | 0 | n/a | 0"));
  assert.ok(text.includes("5 | 2 | 1/3 | 2 | 0 | 0 | 10 | 9"));
  const scoped = await run(
    ADMIN_SERIES,
    { projectId: "p1", source: "mcp", tool: "qdash_list_chips" },
    { body: { ...body, points: [] } },
  );
  assert.deepEqual(scoped.requests[0].query, { project_id: "p1", source: "mcp", tool: "qdash_list_chips" });
  assert.match(scoped.text, /No buckets/);
});

for (const name of [ADMIN_SUMMARY, ADMIN_SERIES]) {
  test(`${name} is a deferred read and preserves the admin API's refusal`, async () => {
    assert.equal(TOOLS.get(name).annotations.readOnlyHint, true);
    assert.equal(remoteToolKind(name), "read");
    assert.ok(isDeferredTool(name));
    assert.ok(isScriptCallableTool(name));
    await assert.rejects(run(name, { projectId: " " }, { body: {} }), /Specify a project ID/);
    await assert.rejects(run(name, { projectId: "all" }, { status: 403, body: { detail: "no" } }), (error) => {
      assert.equal(error.cause.statusCode, 403);
      assert.match(errorText(error), /system administrator/);
      return true;
    });
    await assert.rejects(run(name, { projectId: "p1" }, { status: 400, body: { detail: "bad window" } }), /bad window/);
  });
}

const compare = {
  projectId: "p2",
  source: "mcp",
  tool: "qdash_list_chips",
  baselineVersion: "0.0.0+g12345678",
  mcpVersion: "0.0.0+gabcdef12",
};

test("version comparison fixes both scopes, uses totals and separates percentages from points", async () => {
  const body = (query) =>
    query.get("mcp_version") === compare.baselineVersion
      ? ANSWER
      : {
          ...ANSWER,
          totals: { ...COUNTS, call_count: 40, truncation_known_count: 20, avg_duration_ms: 60.2 },
        };
  const { requests, text, data } = await run(ADMIN_SUMMARY, compare, { body });
  assert.equal(requests.length, 2);
  const until = requests[0].query.until;
  assert.match(until, /T\d{2}:00:00\.000Z$/);
  assert.deepEqual(
    requests.map((r) => r.query),
    [compare.baselineVersion, compare.mcpVersion].map((mcp_version) => ({
      project_id: "p2",
      source: "mcp",
      tool: compare.tool,
      until,
      mcp_version,
      limit: "1",
    })),
  );
  assert.equal(data.delta.errorsPp, -10);
  assert.equal(data.delta.truncatedPp, -30);
  assert.equal(data.delta.meanMsPercent, -50);
  assert.match(text, /unknown for 20 of 40/);
  assert.match(text, /errors -10.00 pp/);
});

test("empty samples have no deltas and no invented rates", async () => {
  const totals = {
    ...COUNTS,
    call_count: 0,
    error_count: 0,
    error_counts: {},
    truncated_count: 0,
    truncation_known_count: 0,
    oversized_count: 0,
    retry_count: 0,
    avg_duration_ms: null,
    avg_response_bytes: null,
  };
  const { data, text } = await run(ADMIN_SUMMARY, { ...compare, ...WINDOW }, { body: { ...ANSWER, totals } });
  assert.ok(Object.values(data.delta).every((v) => v === null));
  assert.doesNotMatch(text, /NaN|Infinity/);
});

test("an invalid comparison fails before it connects or sends a request", async () => {
  const requests = [];
  let connections = 0;
  const options = { body: ANSWER, requests, onConnect: () => connections++ };
  for (const patch of [
    { source: "all" },
    { tool: undefined },
    { mcpVersion: compare.baselineVersion },
    ...["baselineVersion", "mcpVersion", "tool"].flatMap((key) => [
      { [key]: ` ${compare[key]}` },
      { [key]: `${compare[key]} ` },
    ]),
  ])
    await assert.rejects(
      run(ADMIN_SUMMARY, { ...compare, ...patch }, options),
      /distinct versions/,
      JSON.stringify(patch),
    );
  assert.equal(connections, 0);
  assert.deepEqual(requests, []);
  await run(ADMIN_SUMMARY, compare, options);
  assert.ok(connections > 0);
  assert.equal(requests.length, 2);
});

test("a comparison refuses answers with different windows or size thresholds", async () => {
  for (const patch of [
    { window_start: "2026-01-02T00:00:00Z" },
    { window_end: "2026-01-09T00:00:00Z" },
    { oversized_threshold_bytes: 1024 },
  ]) {
    const body = (query) => (query.get("mcp_version") === compare.baselineVersion ? ANSWER : { ...ANSWER, ...patch });
    await assert.rejects(
      run(ADMIN_SUMMARY, compare, { body }),
      /Cannot compare different usage windows or response size thresholds/,
      JSON.stringify(patch),
    );
  }
});
