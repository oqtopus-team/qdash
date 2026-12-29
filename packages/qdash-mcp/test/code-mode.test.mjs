import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import {
  CONNECTION_ARGUMENT_NAMES,
  REMOTE_READ_TOOL_NAMES,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";

import {
  callerConnection,
  CODE_MODE_ENV,
  codeModeByEnv,
  createQDashMcpHandler,
  createQDashStdioServer,
  DEFAULT_CODE_MODE_LIMITS,
  isCodeModeScriptTool,
  isMcpRequestTarget,
  READ_ONLY_ANNOTATIONS,
  remoteToolCatalog,
  scrubSecrets,
  serverInstructions,
} from "../src/index.ts";

const USERS = { "token-alice": "alice", "token-bob": "bob" };
const PROJECTS = { "p-a": ["alice"], "p-b": ["bob"] };
const DEFAULT_PROJECT = { alice: "p-a", bob: "p-b" };
const CHIP_PROJECT = { A64: "p-a", B64: "p-b" };
const QUBITS = Array.from({ length: 32 }, (_, index) => String(index));
const WINDOWS = {
  before: ["2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z"],
  after: ["2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"],
};
const POINTS_PER_WINDOW = 12;
const TASK_RESULT_TOTAL = 250;
const SLOW_MS = 3_000;
const UNAPPROVED = [
  "qdash_raw_get",
  "qdash_config_info",
  "qdash_create_calibration_plan",
  "qdash_run_calibration",
  "qdash_get_figure",
  "qdash_wait_execution",
  "qdash_create_forum_post",
  "qdash_run_agent_session_step",
  "qdash_execute",
  "qdash_search",
  "qdash_not_a_tool",
];

/**
 * T1 of `qid` in `window`: a stable base per qubit with small noise, and a 35% drop after the
 * window change for every ninth qubit, so the drift outliers are known. Some points are null
 * (a fit that failed), qubit 7 has no points after and qubit 13 none before.
 */
function t1Series(chipId, window, qid) {
  const q = Number(qid);
  if ((window === "after" && q === 7) || (window === "before" && q === 13)) return undefined;
  const base = 40 + ((q * 7) % 30) + (chipId === "B64" ? 100 : 0);
  const factor = window === "after" && q % 9 === 4 ? 0.65 : 1;
  const day = window === "before" ? "2026-11-0" : "2026-12-0";
  return Array.from({ length: POINTS_PER_WINDOW }, (_, i) => ({
    value: q % 11 === 3 && i === 5 ? null : base * factor + (((i * 13 + q) % 7) - 3) * 0.37,
    error: 0.4,
    unit: "us",
    calibrated_at: `${day}${1 + (i % 7)}T0${i % 10}:00:00Z`,
    execution_id: `exec-${chipId}-${window}-${String(i).padStart(2, "0")}`,
    task_id: `task-${chipId}-${window}-${qid}-${i}`,
  }));
}

function windowOf(startAt) {
  return Object.entries(WINDOWS).find(([, [start]]) => start === startAt)?.[0];
}

function taskResultRow(index, chipId) {
  const status = index % 10 === 0 ? "failed" : index % 7 === 0 ? "skipped" : "completed";
  return {
    task_id: `tr-${index}`,
    task_name: "CheckT1",
    qid: String(index % 32),
    chip_id: chipId,
    status,
    execution_id: `exec-${index % 5}`,
    message: "",
    start_at: `2026-12-01T00:${String(index % 60).padStart(2, "0")}:00Z`,
    end_at: null,
  };
}

/** Every request the fake QDash received: its path, query, token, and project. */
const upstreamRequests = [];
let upstream;
let upstreamUrl;

function fakeQDash(req, res) {
  const url = new URL(req.url, "http://qdash.test");
  // Usage reports arrive whenever they are flushed (usage.test.mjs); they are no tool's request.
  if (url.pathname === "/mcp-usage/events") return void res.writeHead(204).end();
  const authorization = req.headers.authorization ?? null;
  const token = (authorization ?? "").replace(/^Bearer /, "");
  const user = USERS[token];
  const project = req.headers["x-project-id"] ?? (user ? DEFAULT_PROJECT[user] : null);
  const seen = {
    path: url.pathname,
    query: Object.fromEntries(url.searchParams),
    authorization,
    project: req.headers["x-project-id"] ?? null,
    aborted: false,
  };
  upstreamRequests.push(seen);
  req.once("close", () => {
    if (!res.writableEnded) seen.aborted = true;
  });
  const json = (status, body) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(body));
  };
  if (!user) return json(401, { detail: "Not authenticated" });
  if (url.pathname === "/auth/me") return json(200, { username: user });
  const projectPath = /^\/projects\/([^/]+)$/.exec(url.pathname);
  if (projectPath) {
    const members = PROJECTS[projectPath[1]];
    if (!members) return json(404, { detail: "Project not found" });
    if (!members.includes(user)) return json(403, { detail: "Insufficient permissions" });
    return json(200, { project_id: projectPath[1], name: projectPath[1] });
  }
  const chipId = url.searchParams.get("chip_id");
  if (chipId !== null && CHIP_PROJECT[chipId] !== project) {
    return json(403, { detail: `Insufficient permissions for chip ${chipId}` });
  }
  if (url.pathname === "/chips") {
    return json(200, {
      chips: Object.entries(CHIP_PROJECT)
        .filter(([, owner]) => owner === project)
        .map(([chip]) => ({ chip_id: chip, size: 64 })),
    });
  }
  if (url.pathname === "/task-results/timeseries") {
    const parameter = url.searchParams.get("parameter");
    if (parameter === "broken") {
      // An upstream error that quotes the caller's credential back.
      return json(404, { detail: `no series for Bearer ${token}` });
    }
    if (parameter === "missing_param") return json(200, { data: {} });
    if (parameter === "leaky") {
      return json(200, {
        data: { 0: [{ value: 1, unit: `leaked ${token}`, execution_id: `exec-${token}` }] },
      });
    }
    if (parameter === "slow") {
      setTimeout(() => {
        if (!res.writableEnded && !res.destroyed) json(200, { data: {} });
      }, SLOW_MS);
      return undefined;
    }
    const window = windowOf(url.searchParams.get("start_at"));
    const qid = url.searchParams.get("qid");
    const data = {};
    for (const id of qid ? [qid] : QUBITS) {
      const series = window ? t1Series(chipId, window, id) : undefined;
      if (series) data[id] = series;
    }
    return json(200, { data });
  }
  if (url.pathname === "/task-results") {
    const skip = Number(url.searchParams.get("skip") ?? 0);
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const rows = Array.from({ length: TASK_RESULT_TOTAL }, (_, index) =>
      taskResultRow(index, chipId),
    );
    const statusCounts = {};
    for (const row of rows) statusCounts[row.status] = (statusCounts[row.status] ?? 0) + 1;
    return json(200, {
      items: rows.slice(skip, skip + limit),
      total: rows.length,
      skip,
      limit,
      status_counts: statusCounts,
    });
  }
  return json(404, { detail: "Not Found" });
}

const listen = (server) =>
  new Promise((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve(`http://127.0.0.1:${server.address().port}`)),
  );

let mcpServer;
let base;
let disabledServer;
let disabledBase;
let logs;

before(async () => {
  upstream = createServer(fakeQDash);
  upstreamUrl = await listen(upstream);
  logs = [];
  const handler = createQDashMcpHandler({
    baseUrl: upstreamUrl,
    log: (message) => logs.push(message),
    enableWrites: false,
    enableCodeMode: true,
  });
  mcpServer = createServer((req, res) => {
    if (isMcpRequestTarget(req.url)) return void handler.handle(req, res);
    res.writeHead(404).end();
  });
  base = await listen(mcpServer);
  const disabled = createQDashMcpHandler({
    baseUrl: upstreamUrl,
    log: () => undefined,
    enableWrites: false,
    enableCodeMode: false,
  });
  disabledServer = createServer((req, res) => void disabled.handle(req, res));
  disabledBase = await listen(disabledServer);
});

after(async () => {
  for (const server of [mcpServer, disabledServer, upstream]) server.closeAllConnections();
  await Promise.all(
    [mcpServer, disabledServer, upstream].map(
      (server) => new Promise((resolve) => server.close(resolve)),
    ),
  );
});

const alice = { Authorization: "Bearer token-alice", "X-Project-Id": "p-a" };
const bob = { Authorization: "Bearer token-bob", "X-Project-Id": "p-b" };

async function connect(headers, url = base) {
  const client = new Client({ name: "code-mode-test", version: "0.0.0" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${url}/mcp`), { requestInit: { headers } }),
  );
  return client;
}

const textOf = (result) =>
  result.content
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");
const answerOf = (result) => JSON.parse(textOf(result));
const bytesOf = (text) => Buffer.byteLength(text, "utf8");

/** A catalog with Code Mode, and how its calls connect as `caller`. */
function codeModeCatalog(codeMode = {}, catalogOptions = {}) {
  return remoteToolCatalog(undefined, {
    enableWrites: false,
    enableCodeMode: true,
    codeMode,
    ...catalogOptions,
  });
}

function callAs(caller = { token: "token-alice", projectId: "p-a" }, extra = {}) {
  return {
    connect: callerConnection({ baseUrl: upstreamUrl }, caller),
    scrub: (text) => scrubSecrets(text, [caller.token]),
    ...extra,
  };
}

function execute(catalog, code, extra = {}, args = {}) {
  return catalog.call("qdash_execute", { code, ...args }, callAs(undefined, extra));
}

/** Requests the fake QDash received while `run` ran. */
async function requestsDuring(run) {
  const start = upstreamRequests.length;
  const value = await run();
  return { value, requests: upstreamRequests.slice(start) };
}

async function waitFor(predicate, timeoutMs = 5_000) {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error("condition not met in time");
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};

/** The reference drift analysis over per-window series keyed by qubit, as plain JS. */
function referenceDrift(beforeSeries, afterSeries) {
  const qids = [...new Set([...Object.keys(beforeSeries), ...Object.keys(afterSeries)])].sort(
    (a, b) => Number(a) - Number(b),
  );
  const rows = [];
  const missing = [];
  for (const qid of qids) {
    const a = (beforeSeries[qid] ?? []).filter((point) => typeof point.value === "number");
    const b = (afterSeries[qid] ?? []).filter((point) => typeof point.value === "number");
    if (a.length === 0 || b.length === 0) {
      missing.push(qid);
      continue;
    }
    const medianBefore = median(a.map((point) => point.value));
    const medianAfter = median(b.map((point) => point.value));
    rows.push({
      qid,
      n_before: a.length,
      n_after: b.length,
      median_before: medianBefore,
      median_after: medianAfter,
      drift: (medianAfter - medianBefore) / medianBefore,
      execution_ids: [...new Set(b.map((point) => point.execution_id))].slice(-3),
    });
  }
  return {
    compared: rows.length,
    missing,
    points: {
      before: rows.reduce((sum, row) => sum + row.n_before, 0),
      after: rows.reduce((sum, row) => sum + row.n_after, 0),
    },
    median_drift: median(rows.map((row) => row.drift)),
    outliers: rows.filter((row) => Math.abs(row.drift) > 0.2),
  };
}

const DRIFT_SCRIPT = `
const chipId = "A64";
const windows = ${JSON.stringify(WINDOWS)};
const series = async ([startAt, endAt]) =>
  (await tools.qdash_get_timeseries({ chipId, parameter: "t1", startAt, endAt })).data;
const [before, after] = await Promise.all([series(windows.before), series(windows.after)]);
const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
};
const measured = (points) => (points ?? []).filter((point) => typeof point.value === "number");
const qids = [...new Set([...Object.keys(before), ...Object.keys(after)])].sort((a, b) => Number(a) - Number(b));
const rows = [];
const missing = [];
for (const qid of qids) {
  const a = measured(before[qid]);
  const b = measured(after[qid]);
  if (a.length === 0 || b.length === 0) { missing.push(qid); continue; }
  const medianBefore = median(a.map((point) => point.value));
  const medianAfter = median(b.map((point) => point.value));
  rows.push({
    qid,
    n_before: a.length,
    n_after: b.length,
    median_before: medianBefore,
    median_after: medianAfter,
    drift: (medianAfter - medianBefore) / medianBefore,
    execution_ids: [...new Set(b.map((point) => point.execution_id))].slice(-3),
  });
}
return {
  compared: rows.length,
  missing,
  points: {
    before: rows.reduce((sum, row) => sum + row.n_before, 0),
    after: rows.reduce((sum, row) => sum + row.n_after, 0),
  },
  median_drift: median(rows.map((row) => row.drift)),
  outliers: rows.filter((row) => Math.abs(row.drift) > 0.2),
};
`;

test("enableCodeMode: false leaves out qdash_search and qdash_execute, and calling them is refused", async () => {
  const client = await connect(alice, disabledBase);
  try {
    const names = (await client.listTools()).tools.map((tool) => tool.name);
    assert.ok(!names.includes("qdash_search"));
    assert.ok(!names.includes("qdash_execute"));
    assert.doesNotMatch(client.getInstructions(), /\bqdash_execute\b/);
    for (const name of ["qdash_search", "qdash_execute"]) {
      const { value: result, requests } = await requestsDuring(() =>
        client.callTool({ name, arguments: { code: "return 1" } }),
      );
      assert.equal(result.isError, true, name);
      assert.match(textOf(result), /not available/);
      // Only the request's token and project checks reached QDash.
      assert.ok(requests.every(({ path }) => path === "/auth/me" || path.startsWith("/projects/")));
    }
  } finally {
    await client.close();
  }

  for (const enableWrites of [false, true]) {
    const off = remoteToolCatalog(undefined, { enableWrites, enableCodeMode: false });
    assert.equal(off.enableCodeMode, false);
    assert.equal(off.has("qdash_execute"), false);
    const refused = await off.call("qdash_execute", { code: "return 1" }, callAs());
    assert.equal(refused.isError, true);
    // On by default.
    const byDefault = remoteToolCatalog(undefined, { enableWrites });
    assert.equal(byDefault.enableCodeMode, true);
    assert.equal(byDefault.has("qdash_execute"), true);
  }
  // The handler and the instructions are on by default too.
  const names = remoteToolCatalog(undefined, { enableWrites: false }).tools.map(
    (tool) => tool.name,
  );
  assert.match(serverInstructions(names, { enableWrites: false }), /\bqdash_execute\b/);
  assert.doesNotMatch(
    serverInstructions(names, { enableWrites: false, enableCodeMode: false }),
    /\bqdash_execute\b/,
  );
});

test("Code Mode adds two read-only tools and only changes guidance for large reads", async () => {
  for (const enableWrites of [false, true]) {
    const plain = remoteToolCatalog(undefined, { enableWrites, enableCodeMode: false });
    const withCode = remoteToolCatalog(undefined, { enableWrites });
    assert.equal(withCode.enableCodeMode, true);
    const largeReads = new Set([
      "qdash_get_chip_metrics",
      "qdash_get_timeseries",
      "qdash_list_task_results",
    ]);
    assert.equal(withCode.tools.length, plain.tools.length + 2);
    for (const [index, tool] of plain.tools.entries()) {
      const listed = withCode.tools[index];
      if (largeReads.delete(tool.name)) {
        assert.doesNotMatch(tool.description, /\bqdash_execute\b/);
        assert.ok(isCodeModeScriptTool(tool.name));
        assert.match(listed.description, /prefer qdash_execute even for one call/);
        assert.deepEqual({ ...listed, description: tool.description }, tool);
      } else {
        assert.deepEqual(listed, tool);
      }
    }
    assert.equal(largeReads.size, 0);
    assert.match(withCode.tools.at(-1).description, /single large result/);
    assert.deepEqual(
      withCode.tools.slice(-2).map((tool) => tool.name),
      ["qdash_search", "qdash_execute"],
    );
    for (const tool of withCode.tools.slice(-2)) {
      const { title: _title, ...hints } = tool.annotations;
      assert.deepEqual(hints, READ_ONLY_ANNOTATIONS);
    }
    for (const tool of plain.tools) assert.equal(withCode.kind(tool.name), plain.kind(tool.name));
    // Instructions differ only by the Code Mode paragraph.
    const names = plain.tools.map((tool) => tool.name);
    const off = serverInstructions(names, { enableWrites, enableCodeMode: false });
    const on = serverInstructions(names, { enableWrites });
    assert.equal(on, serverInstructions(names, { enableWrites, enableCodeMode: true }));
    assert.match(on, /Prefer qdash_execute for bulk reads, statistics/);
    assert.match(on, /qdash_search.*qdash_execute.*qdash_get_chip_metrics/s);
    assert.doesNotMatch(off, /\bqdash_(search|execute)\b|Code Mode/);
    const paragraph = /Code Mode is enabled.*?never as empty or cut-short data\. /s;
    assert.match(on, paragraph);
    assert.equal(on.replace(paragraph, ""), off);
  }

  // A reviewed write still needs its approval, with Code Mode on as off.
  const writes = remoteToolCatalog(undefined, { enableWrites: true });
  assert.equal(writes.kind("qdash_run_calibration"), "reviewed_write");
  const plainWrites = remoteToolCatalog(undefined, { enableWrites: true, enableCodeMode: false });
  const args = { chipId: "A64", planId: "plan-1" };
  const [refused, plainRefused] = await Promise.all([
    writes.call("qdash_run_calibration", args, callAs()),
    plainWrites.call("qdash_run_calibration", args, callAs()),
  ]);
  assert.equal(refused.isError, true);
  assert.deepEqual(refused, plainRefused);
});

test("QDASH_MCP_CODE_MODE opts out with 0 or false only", () => {
  assert.equal(CODE_MODE_ENV, "QDASH_MCP_CODE_MODE");
  assert.equal(codeModeByEnv({}), true);
  for (const value of [undefined, "", "1", "true", "yes", "off", "no"]) {
    assert.equal(codeModeByEnv({ QDASH_MCP_CODE_MODE: value }), true, String(value));
  }
  for (const value of ["0", "false", "FALSE", " False ", " 0 "]) {
    assert.equal(codeModeByEnv({ QDASH_MCP_CODE_MODE: value }), false, value);
  }
});

test("T1 drift: one qdash_execute matches the reference over all pages, with fewer round trips and bytes", async () => {
  const client = await connect(alice);
  try {
    assert.match(client.getInstructions(), /\bqdash_execute\b/);
    const listed = (await client.listTools()).tools.map((tool) => tool.name);
    assert.ok(listed.includes("qdash_search") && listed.includes("qdash_execute"));
    assert.ok(listed.includes("qdash_get_timeseries"), "dedicated tools stay listed");

    // The direct approach: one window in one call is cut at pi-qdash's 20,000-character text
    // cap, so a client must page per qubit and window.
    const whole = await client.callTool({
      name: "qdash_get_timeseries",
      arguments: {
        chipId: "A64",
        parameter: "t1",
        startAt: WINDOWS.before[0],
        endAt: WINDOWS.before[1],
      },
    });
    assert.match(textOf(whole), /\[truncated\]/);
    let directTrips = 1;
    let directBytes = bytesOf(textOf(whole));
    const pages = { before: {}, after: {} };
    for (const window of ["before", "after"]) {
      for (const qid of QUBITS) {
        const page = await client.callTool({
          name: "qdash_get_timeseries",
          arguments: {
            chipId: "A64",
            parameter: "t1",
            startAt: WINDOWS[window][0],
            endAt: WINDOWS[window][1],
            qid,
          },
        });
        directTrips += 1;
        directBytes += bytesOf(textOf(page));
        assert.doesNotMatch(textOf(page), /\[truncated\]/);
        Object.assign(pages[window], JSON.parse(textOf(page)).data);
      }
    }
    const sourceChars = JSON.stringify(pages).length;
    assert.ok(sourceChars > 20_000, `fixture is ${sourceChars} characters`);
    const reference = referenceDrift(pages.before, pages.after);
    // The fixture's own truth, independent of either path.
    assert.deepEqual(reference.missing, ["7", "13"]);
    assert.deepEqual(
      reference.outliers.map((row) => row.qid),
      QUBITS.filter((qid) => Number(qid) % 9 === 4 && qid !== "13"),
    );

    const search = await client.callTool({
      name: "qdash_search",
      arguments: { toolNames: ["qdash_get_timeseries"] },
    });
    assert.match(textOf(search), /qdash_get_timeseries\(args: \{/);
    const run = await client.callTool({ name: "qdash_execute", arguments: { code: DRIFT_SCRIPT } });
    const codeTrips = 2;
    const codeBytes = bytesOf(textOf(search)) + bytesOf(textOf(run));
    assert.equal(run.isError, undefined, textOf(run));
    const answer = answerOf(run);
    assert.equal(answer.ok, true);
    assert.deepEqual(answer.result, reference);
    assert.equal(answer.result.compared, 30);
    // Qubits 3, 14, and 25 each have one failed (null) fit before the change.
    assert.equal(answer.result.points.before, 30 * POINTS_PER_WINDOW - 3);
    for (const row of answer.result.outliers) {
      assert.deepEqual(row.execution_ids, [
        "exec-A64-after-09",
        "exec-A64-after-10",
        "exec-A64-after-11",
      ]);
    }
    assert.deepEqual(
      answer.calls.map(({ name, status }) => [name, status]),
      [
        ["qdash_get_timeseries", "ok"],
        ["qdash_get_timeseries", "ok"],
      ],
    );
    assert.ok(answer.stats.inputBytes > 20_000);
    assert.ok(bytesOf(textOf(run)) <= DEFAULT_CODE_MODE_LIMITS.maxOutputBytes);
    assert.ok(codeTrips < directTrips, `${codeTrips} vs ${directTrips} round trips`);
    assert.ok(codeBytes * 5 < directBytes, `${codeBytes} vs ${directBytes} bytes`);
  } finally {
    await client.close();
  }
  assert.ok(logs.some((line) => /tools\/call qdash_execute ok/.test(line)));
});

test("a script pages through task results until skip >= total and counts exactly", async () => {
  const catalog = codeModeCatalog();
  const result = await execute(
    catalog,
    `
    const counts = {};
    const failedQids = new Set();
    let skip = 0;
    let total = Infinity;
    while (skip < total) {
      const page = await tools.qdash_list_task_results({ chipId: "A64", limit: 100, skip });
      total = page.total;
      for (const row of page.items) {
        counts[row.status] = (counts[row.status] ?? 0) + 1;
        if (row.status === "failed") failedQids.add(row.qid);
      }
      skip += page.items.length;
    }
    return { total, counts, failed_qids: [...failedQids].sort((a, b) => a - b) };
    `,
  );
  assert.equal(result.isError, undefined, textOf(result));
  const rows = Array.from({ length: TASK_RESULT_TOTAL }, (_, index) => taskResultRow(index, "A64"));
  const counts = {};
  for (const row of rows) counts[row.status] = (counts[row.status] ?? 0) + 1;
  const answer = answerOf(result);
  assert.deepEqual(answer.result, {
    total: TASK_RESULT_TOTAL,
    counts,
    failed_qids: [
      ...new Set(rows.filter((row) => row.status === "failed").map((row) => row.qid)),
    ].sort((a, b) => a - b),
  });
  assert.equal(answer.calls.length, 3);
});

test("missing data stays missing, and an upstream error rejects with partial output and the call trace", async () => {
  const catalog = codeModeCatalog();
  const missing = await execute(
    catalog,
    `return await tools.qdash_get_timeseries({ chipId: "A64", parameter: "missing_param", startAt: "a", endAt: "b" });`,
  );
  assert.deepEqual(answerOf(missing).result, { data: {} });

  const failed = await execute(
    catalog,
    `
    text("fetched before");
    await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", startAt: ${JSON.stringify(WINDOWS.before[0])}, endAt: ${JSON.stringify(WINDOWS.before[1])}, qid: "1" });
    const broken = await tools.qdash_get_timeseries({ chipId: "A64", parameter: "broken", startAt: "a", endAt: "b" });
    return { empty: Object.keys(broken.data).length === 0 };
    `,
  );
  assert.equal(failed.isError, true);
  const answer = answerOf(failed);
  assert.equal(answer.ok, false);
  assert.equal(answer.error.kind, "script");
  assert.match(answer.error.message, /404/);
  assert.deepEqual(answer.output, ["fetched before"]);
  assert.deepEqual(
    answer.calls.map(({ status }) => status),
    ["ok", "error"],
  );
  assert.match(answer.calls[1].error, /qdash_get_timeseries failed: 404/);
  assert.equal(answer.result, undefined);
  // The error quoted the token; nothing in the answer does.
  assert.doesNotMatch(textOf(failed), /token-alice/);
  assert.match(textOf(failed), /\[redacted\]/);
});

test("secrets in data and errors are scrubbed before the script sees them", async () => {
  const catalog = codeModeCatalog();
  const result = await execute(
    catalog,
    `
    const data = await tools.qdash_get_timeseries({ chipId: "A64", parameter: "leaky", startAt: "a", endAt: "b" });
    let message = "";
    try {
      await tools.qdash_get_timeseries({ chipId: "A64", parameter: "broken", startAt: "a", endAt: "b" });
    } catch (error) {
      message = error.message;
    }
    console.log(message);
    return { unit: data.data["0"][0].unit, execution: data.data["0"][0].execution_id, saw: JSON.stringify(data).includes("token-alice") || message.includes("token-alice") };
    `,
  );
  const answer = answerOf(result);
  assert.equal(answer.ok, true, textOf(result));
  assert.deepEqual(answer.result, {
    unit: "leaked [redacted]",
    execution: "exec-[redacted]",
    saw: false,
  });
  assert.doesNotMatch(textOf(result), /token-alice/);
});

test("cross-project reads are refused and concurrent callers stay isolated", async () => {
  const [aliceClient, bobClient] = await Promise.all([connect(alice), connect(bob)]);
  try {
    const script = (chipId) => `
      const series = await tools.qdash_get_timeseries({
        chipId: ${JSON.stringify(chipId)}, parameter: "t1",
        startAt: ${JSON.stringify(WINDOWS.before[0])}, endAt: ${JSON.stringify(WINDOWS.before[1])}, qid: "0",
        profile: "other", configPath: "/etc/passwd", useEnv: true,
      });
      return series.data["0"][0].execution_id;
    `;
    const start = upstreamRequests.length;
    const [own, others, bobs] = await Promise.all([
      aliceClient.callTool({ name: "qdash_execute", arguments: { code: script("A64") } }),
      aliceClient.callTool({ name: "qdash_execute", arguments: { code: script("B64") } }),
      bobClient.callTool({ name: "qdash_execute", arguments: { code: script("B64") } }),
    ]);
    assert.equal(answerOf(own).result, "exec-A64-before-00");
    assert.equal(answerOf(bobs).result, "exec-B64-before-00");
    assert.equal(others.isError, true);
    assert.match(answerOf(others).error.message, /403/);
    assert.equal(answerOf(others).calls[0].status, "error");

    const series = upstreamRequests
      .slice(start)
      .filter(({ path }) => path === "/task-results/timeseries");
    assert.equal(series.length, 3);
    for (const request of series) {
      // Each call carried its own caller's token and project; no connection argument leaked.
      const expected =
        request.authorization === "Bearer token-alice"
          ? { project: "p-a" }
          : { authorization: "Bearer token-bob", project: "p-b" };
      assert.equal(request.project, expected.project);
      for (const name of CONNECTION_ARGUMENT_NAMES) assert.ok(!(name in request.query));
    }
    assert.equal(
      series.filter(({ authorization }) => authorization === "Bearer token-bob").length,
      1,
    );
  } finally {
    await Promise.all([aliceClient.close(), bobClient.close()]);
  }
});

test("unapproved tools are absent from search and from the script's tools", async () => {
  const catalog = codeModeCatalog();
  for (const name of UNAPPROVED) assert.equal(isCodeModeScriptTool(name), false, name);
  for (const name of REMOTE_READ_TOOL_NAMES) {
    if (/figure/.test(name) && name !== "qdash_analyze_figure_json") {
      assert.equal(isCodeModeScriptTool(name), false, name);
    }
  }

  const index = textOf(await catalog.call("qdash_search", {}, callAs()));
  const named = textOf(
    await catalog.call(
      "qdash_search",
      { toolNames: [...UNAPPROVED, "qdash_list_chips"] },
      callAs(),
    ),
  );
  const searched = textOf(
    await catalog.call(
      "qdash_search",
      { query: "raw get config figure wait run calibration plan", limit: 50 },
      callAs(),
    ),
  );
  for (const name of UNAPPROVED) {
    assert.doesNotMatch(index, new RegExp(`- ${name}:`), name);
    assert.doesNotMatch(searched, new RegExp(`- ${name}:`), name);
    assert.doesNotMatch(named, new RegExp(`## ${name}\\b`), name);
  }
  assert.match(named, /## qdash_list_chips/);
  assert.match(named, /Not callable from qdash_execute scripts: qdash_raw_get, /);
  for (const name of CONNECTION_ARGUMENT_NAMES) {
    assert.doesNotMatch(named, new RegExp(`\\b${name}\\??:`), name);
  }
  assert.equal((await catalog.call("qdash_search", { limit: 500 }, callAs())).isError, true);

  const { value: result, requests } = await requestsDuring(() =>
    execute(
      catalog,
      `
      const names = ${JSON.stringify(UNAPPROVED)};
      const listed = ALL_TOOLS.map((tool) => tool.name);
      const attempts = [];
      for (const name of names) {
        try {
          await tools[name]({ chipId: "A64", planId: "p", executionId: "e", path: "/chips" });
          attempts.push(name + ": ran");
        } catch (error) {
          attempts.push(name + ": " + error.name);
        }
      }
      return { listed, present: names.filter((name) => name in tools), attempts };
      `,
    ),
  );
  const answer = answerOf(result);
  assert.equal(answer.ok, true, textOf(result));
  assert.deepEqual(answer.result.present, []);
  assert.ok(answer.result.listed.every((name) => isCodeModeScriptTool(name)));
  assert.deepEqual(
    answer.result.attempts,
    UNAPPROVED.map((name) => `${name}: TypeError`),
  );
  assert.deepEqual(answer.calls, []);
  assert.deepEqual(requests, []);
});

test("scripts cannot reach the host: no process, Bun, fetch, require, import, env, or files", async () => {
  const catalog = codeModeCatalog();
  const result = await execute(
    catalog,
    `
    const probe = (fn) => { try { return String(fn()); } catch (error) { return error.name; } };
    const host = (function () {}).constructor.constructor("return this")();
    let dynamicImport;
    try { await import("node:fs"); dynamicImport = "loaded"; } catch (error) { dynamicImport = error.name; }
    return {
      process: typeof process,
      Bun: typeof Bun,
      fetch: typeof fetch,
      require: typeof require,
      WebAssembly: typeof WebAssembly,
      setTimeout: typeof setTimeout,
      Deno: typeof Deno,
      functionProcess: probe(() => Function("return process")()),
      evalRequire: probe(() => eval("require('node:fs')")),
      constructorProcess: probe(() => [].constructor.constructor("return process.env")()),
      hostProcess: typeof host.process,
      hostKeys: Object.keys(host).sort(),
      env: probe(() => globalThis.process.env.HOME),
      dynamicImport,
    };
    `,
  );
  const answer = answerOf(result);
  assert.equal(answer.ok, true, textOf(result));
  assert.deepEqual(answer.result, {
    process: "undefined",
    Bun: "undefined",
    fetch: "undefined",
    require: "undefined",
    WebAssembly: "undefined",
    setTimeout: "undefined",
    Deno: "undefined",
    functionProcess: "ReferenceError",
    evalRequire: "ReferenceError",
    constructorProcess: "ReferenceError",
    hostProcess: "undefined",
    hostKeys: [
      "ALL_TOOLS",
      "console",
      "exit",
      "image",
      "load",
      "performance",
      "store",
      "text",
      "tools",
    ],
    env: "TypeError",
    dynamicImport: "ReferenceError",
  });
});

test("when the sandbox cannot be set up, nothing runs and the error says isolation is unavailable", async () => {
  const catalog = codeModeCatalog({
    loadWasm: () => Promise.reject(new Error("QuickJS wasm missing")),
  });
  const { value: result, requests } = await requestsDuring(() =>
    execute(catalog, `await tools.qdash_list_chips({}); return 1;`),
  );
  assert.equal(result.isError, true);
  assert.match(textOf(result), /sandbox isolation .* could not be initialized/);
  assert.match(textOf(result), /no script was run/);
  assert.match(textOf(result), /QuickJS wasm missing/);
  assert.deepEqual(requests, []);
  // Discovery needs no sandbox and keeps working.
  assert.equal(
    (await catalog.call("qdash_search", { query: "chips" }, callAs())).isError,
    undefined,
  );
});

test("limits: code size, call count, per-call bytes, and total input bytes fail explicitly", async () => {
  const small = codeModeCatalog({ maxCodeBytes: 64 });
  const tooLong = await execute(small, `return ${JSON.stringify("x".repeat(100))};`);
  assert.equal(tooLong.isError, true);
  assert.match(textOf(tooLong), /is 110 bytes, more than the 64-byte limit/);

  const fewCalls = codeModeCatalog({ maxToolCalls: 3 });
  const caught = await execute(
    fewCalls,
    `
    const outcomes = [];
    for (let i = 0; i < 5; i += 1) {
      try { await tools.qdash_current_time({}); outcomes.push("ok"); }
      catch (error) { outcomes.push(error.message); }
    }
    return outcomes;
    `,
  );
  // The script caught the refusals, but the execution still fails.
  assert.equal(caught.isError, true);
  const calls = answerOf(caught);
  assert.equal(calls.error.kind, "call_limit");
  assert.match(calls.error.message, /limit of 3 tool calls/);
  assert.deepEqual(
    calls.calls.map(({ status }) => status),
    ["ok", "ok", "ok", "refused", "refused"],
  );

  const tinyCalls = codeModeCatalog({ maxCallResultBytes: 10_000 });
  const tooBig = answerOf(
    await execute(
      tinyCalls,
      `return await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", startAt: ${JSON.stringify(WINDOWS.before[0])}, endAt: ${JSON.stringify(WINDOWS.before[1])} });`,
    ),
  );
  assert.equal(tooBig.ok, false);
  assert.match(tooBig.error.message, /returned \d+ bytes of data, more than the 10000 bytes/);
  assert.equal(tooBig.error.kind, "call_result_limit");
  assert.equal(tooBig.calls[0].status, "refused");

  const probe = answerOf(await execute(codeModeCatalog(), `await tools.qdash_current_time({});`));
  const perCall = probe.stats.inputBytes;
  const budget = codeModeCatalog({ maxTotalInputBytes: perCall * 2 + 1 });
  const total = answerOf(
    await execute(
      budget,
      `for (let i = 0; i < 4; i += 1) { try { await tools.qdash_current_time({}); } catch {} } return "done";`,
    ),
  );
  assert.equal(total.ok, false);
  assert.equal(total.error.kind, "input_limit");
  assert.match(
    total.error.message,
    new RegExp(`more than the ${perCall * 2 + 1}-byte total limit`),
  );
  assert.deepEqual(
    total.calls.map(({ status }) => status),
    ["ok", "ok", "refused", "refused"],
  );
  assert.equal(total.stats.inputBytes, perCall * 2);
});

test("limits: an oversized answer is an explicit error, never sliced", async () => {
  const catalog = codeModeCatalog();
  const result = await execute(
    catalog,
    `return await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", startAt: ${JSON.stringify(WINDOWS.before[0])}, endAt: ${JSON.stringify(WINDOWS.before[1])} });`,
  );
  assert.equal(result.isError, true);
  const text = textOf(result);
  assert.ok(bytesOf(text) <= DEFAULT_CODE_MODE_LIMITS.maxOutputBytes);
  const answer = JSON.parse(text);
  assert.equal(answer.error.kind, "output_limit");
  assert.equal(answer.error.limit, DEFAULT_CODE_MODE_LIMITS.maxOutputBytes);
  assert.ok(answer.error.bytes > answer.error.limit);
  assert.match(answer.error.message, new RegExp(`is ${answer.error.bytes} bytes, more than the`));
  assert.equal(answer.result, undefined);
  assert.doesNotMatch(text, /exec-A64-before/);
  assert.equal(answer.calls[0].status, "ok");
});

test("limits: timeout, memory, and an out-of-range timeoutMs", async () => {
  const catalog = codeModeCatalog({ memoryLimitBytes: 16 * 1024 * 1024 });
  const started = Date.now();
  const spin = answerOf(
    await execute(catalog, `text("spinning"); while (true) {}`, {}, { timeoutMs: 300 }),
  );
  assert.ok(Date.now() - started < 5_000);
  assert.equal(spin.error.kind, "timeout");
  assert.deepEqual(spin.output, ["spinning"]);

  const memory = answerOf(
    await execute(catalog, `const parts = []; while (true) parts.push("x".repeat(1e5));`),
  );
  assert.equal(memory.error.kind, "memory_limit");
  assert.match(memory.error.message, /out of memory/);

  const tooLong = await execute(catalog, `return 1;`, {}, { timeoutMs: 600_000 });
  assert.equal(tooLong.isError, true);
  assert.match(textOf(tooLong), /timeoutMs/);
});

test("cancellation aborts the script and its pending call; a cancelled request runs nothing", async () => {
  const catalog = codeModeCatalog();
  const controller = new AbortController();
  const start = upstreamRequests.length;
  const pending = execute(
    catalog,
    `text("asked"); await tools.qdash_get_timeseries({ chipId: "A64", parameter: "slow", startAt: "a", endAt: "b" }); return "finished";`,
    { signal: controller.signal },
  );
  await waitFor(() =>
    upstreamRequests.slice(start).some(({ query }) => query.parameter === "slow"),
  );
  const abortedAt = Date.now();
  controller.abort();
  const result = await pending;
  assert.ok(Date.now() - abortedAt < SLOW_MS / 2, "returns without waiting for QDash");
  assert.equal(result.isError, true);
  const answer = answerOf(result);
  assert.equal(answer.error.kind, "aborted");
  assert.deepEqual(answer.output, ["asked"]);
  assert.equal(answer.calls[0].status, "cancelled");

  const already = new AbortController();
  already.abort();
  const { value: skipped, requests } = await requestsDuring(() =>
    execute(catalog, `await tools.qdash_list_chips({}); return 1;`, { signal: already.signal }),
  );
  assert.equal(skipped.isError, true);
  assert.match(textOf(skipped), /cancelled before the script started/);
  assert.deepEqual(requests, []);
});

test("qdash_execute reports scrubbed progress per tool call, and a failing report changes nothing", async () => {
  // Progress needs a stream to the client: the stdio server has one (the read-only remote
  // endpoint answers each POST with JSON).
  const server = createQDashStdioServer(
    {
      connect: callerConnection(
        { baseUrl: upstreamUrl },
        { token: "token-alice", projectId: "p-a" },
      ),
      secrets: new Set(["token-alice"]),
      source: "test",
    },
    { enableWrites: false, enableCodeMode: true },
  );
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client({ name: "code-mode-progress", version: "0.0.0" });
  await client.connect(clientTransport);
  try {
    const progress = [];
    const result = await client.callTool(
      {
        name: "qdash_execute",
        arguments: {
          code: `
          await tools.qdash_list_chips({});
          try {
            await tools.qdash_get_timeseries({ chipId: "A64", parameter: "broken", startAt: "secret-start", endAt: "b" });
          } catch {}
          return "done";`,
        },
      },
      undefined,
      { onprogress: (update) => progress.push(update) },
    );
    assert.equal(answerOf(result).ok, true, textOf(result));
    const messages = progress.map((update) => update.message);
    const max = DEFAULT_CODE_MODE_LIMITS.maxToolCalls;
    assert.equal(messages.length, 4, messages.join("\n"));
    assert.equal(messages[0], `qdash_list_chips: call 1/${max} started`);
    assert.match(messages[1], new RegExp(`^qdash_list_chips: call 1/${max} ok in \\d+ ms$`));
    assert.equal(messages[2], `qdash_get_timeseries: call 2/${max} started`);
    assert.match(messages[3], new RegExp(`^qdash_get_timeseries: call 2/${max} error in \\d+ ms$`));
    // Never the arguments, the data, the upstream error, or the caller's token.
    for (const message of messages)
      assert.doesNotMatch(message, /token-alice|secret-start|A64|broken/);
    for (let i = 1; i < progress.length; i += 1) {
      assert.ok(progress[i].progress > progress[i - 1].progress);
    }

    // Without _meta.progressToken the server sends no progress notification at all.
    const received = [];
    const deliver = clientTransport.onmessage;
    clientTransport.onmessage = (message, extra) => {
      received.push(message);
      deliver?.(message, extra);
    };
    const silent = await client.callTool({
      name: "qdash_execute",
      arguments: { code: `await tools.qdash_list_chips({}); return "done";` },
    });
    clientTransport.onmessage = deliver;
    assert.equal(answerOf(silent).ok, true, textOf(silent));
    assert.ok(received.length > 0, "the transport carried the response");
    assert.deepEqual(
      received.filter((message) => message.method === "notifications/progress"),
      [],
    );
  } finally {
    await client.close();
    await server.close();
  }

  // Without a progressToken nothing is reported; with a throwing callback the script still runs.
  const catalog = codeModeCatalog();
  let reports = 0;
  const result = await execute(
    catalog,
    `const page = await tools.qdash_list_chips({}); return page.chips.length;`,
    {
      onProgress: () => {
        reports += 1;
        throw new Error("progress transport closed");
      },
    },
  );
  const answer = answerOf(result);
  assert.equal(answer.ok, true, textOf(result));
  assert.equal(answer.result, 1);
  assert.equal(answer.calls[0].status, "ok");
  assert.equal(reports, 2);
});

test("cancelling qdash_execute aborts the upstream request in flight and sends no later one", async () => {
  const catalog = codeModeCatalog();
  const controller = new AbortController();
  const start = upstreamRequests.length;
  const pending = execute(
    catalog,
    `await tools.qdash_get_timeseries({ chipId: "A64", parameter: "slow", startAt: "a", endAt: "b" });
     await tools.qdash_list_chips({});
     return "finished";`,
    { signal: controller.signal },
  );
  await waitFor(() =>
    upstreamRequests.slice(start).some(({ query }) => query.parameter === "slow"),
  );
  const slow = upstreamRequests.slice(start).find(({ query }) => query.parameter === "slow");
  assert.equal(slow.aborted, false);
  controller.abort();
  const result = await pending;
  assert.equal(answerOf(result).error.kind, "aborted");
  // The SDK's fetch is aborted, so QDash sees the connection close long before it would answer.
  await waitFor(() => slow.aborted, SLOW_MS / 2);
  await new Promise((resolve) => setTimeout(resolve, 100));
  assert.deepEqual(
    upstreamRequests.slice(start).map(({ path }) => path),
    ["/task-results/timeseries"],
  );
});

test("qdash_search shows concrete return types for the core calibration reads", async () => {
  const catalog = codeModeCatalog();
  const core = [
    "qdash_list_chips",
    "qdash_list_chip_qubits",
    "qdash_list_executions",
    "qdash_get_execution",
    "qdash_list_task_results",
    "qdash_get_task_result",
    "qdash_get_timeseries",
    "qdash_get_chip_metrics",
  ];
  const text = textOf(await catalog.call("qdash_search", { toolNames: core }, callAs()));
  const fields = {
    qdash_list_chips: /\bchips: /,
    qdash_list_chip_qubits: /\bqubits: /,
    qdash_list_executions: /\bexecutions: /,
    qdash_get_execution: /\btask: /,
    qdash_list_task_results: /\bitems: /,
    qdash_get_task_result: /\boutput_parameters: /,
    qdash_get_timeseries: /\bdata: /,
    qdash_get_chip_metrics: /\bqubit_metrics: /,
  };
  for (const name of core) {
    const section = text.split(`## ${name}\n`)[1]?.split("\n## ")[0] ?? "";
    const signature = /```ts\n([\s\S]*?)```/.exec(section)?.[1] ?? "";
    assert.match(signature, new RegExp(`^${name}\\(args: `), name);
    assert.doesNotMatch(signature, /Promise<unknown>/, name);
    assert.match(signature, fields[name], name);
  }
});

test("limits: scripts beyond maxConcurrentExecutions are refused, across callers", async () => {
  const catalog = codeModeCatalog({ maxConcurrentExecutions: 1 });
  const start = upstreamRequests.length;
  const first = execute(
    catalog,
    `await tools.qdash_get_timeseries({ chipId: "A64", parameter: "slow", startAt: "a", endAt: "b" }); return "first";`,
  );
  await waitFor(() =>
    upstreamRequests.slice(start).some(({ query }) => query.parameter === "slow"),
  );
  const second = await catalog.call(
    "qdash_execute",
    { code: `return "second";` },
    callAs({ token: "token-bob", projectId: "p-b" }),
  );
  assert.equal(second.isError, true);
  assert.match(textOf(second), /1 Code Mode scripts are already running/);
  assert.equal(answerOf(await first).result, "first");
});

test("the stdio server offers Code Mode only when asked", async () => {
  const local = {
    connect: callerConnection({ baseUrl: upstreamUrl }, { token: "token-alice", projectId: "p-a" }),
    secrets: new Set(["token-alice"]),
    source: "test",
  };
  for (const enableCodeMode of [false, true]) {
    const server = createQDashStdioServer(local, { enableWrites: false, enableCodeMode });
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    await server.connect(serverTransport);
    const client = new Client({ name: "stdio-code-mode", version: "0.0.0" });
    await client.connect(clientTransport);
    try {
      const names = (await client.listTools()).tools.map((tool) => tool.name);
      assert.equal(names.includes("qdash_execute"), enableCodeMode);
      const result = await client.callTool({
        name: "qdash_execute",
        arguments: { code: `return (await tools.qdash_list_chips({}));` },
      });
      assert.equal(result.isError === true, !enableCodeMode);
    } finally {
      await client.close();
      await server.close();
    }
  }
});

const WINDOW_ARGS = `startAt: ${JSON.stringify(WINDOWS.before[0])}, endAt: ${JSON.stringify(WINDOWS.before[1])}`;

test("an oversized error stays within maxOutputBytes, on every answer path", async () => {
  for (const maxOutputBytes of [DEFAULT_CODE_MODE_LIMITS.maxOutputBytes, 2_048]) {
    const catalog = codeModeCatalog({ maxOutputBytes });
    for (const code of [
      `throw new Error("x".repeat(100000));`,
      `text("y".repeat(50000)); throw new Error("x".repeat(100000));`,
      `for (let i = 0; i < 20; i += 1) { try { await tools.qdash_get_timeseries({ chipId: "A64", parameter: "broken" + "z".repeat(3000), startAt: "a", endAt: "b" }); } catch {} } throw new Error("x".repeat(100000));`,
      `return "r".repeat(100000);`,
    ]) {
      const result = await execute(catalog, code);
      const text = textOf(result);
      assert.equal(result.isError, true, code.slice(0, 40));
      assert.ok(bytesOf(text) <= maxOutputBytes, `${bytesOf(text)} > ${maxOutputBytes}`);
      const answer = JSON.parse(text);
      assert.equal(answer.ok, false);
      assert.equal(answer.error.kind, "output_limit");
      assert.equal(answer.error.limit, maxOutputBytes);
      assert.ok(answer.error.bytes > maxOutputBytes);
      assert.doesNotMatch(text, /x{500}/);
    }
  }
  assert.throws(() => codeModeCatalog({ maxOutputBytes: 100 }), /at least 1024/);
});

test("qdash_search scrubs secrets it would echo: queries, tool names, and argument errors", async () => {
  const catalog = codeModeCatalog();
  const secret = 'sec"ret\\token';
  const options = { ...callAs(), scrub: (text) => scrubSecrets(text, [secret, "token-alice"]) };
  const answers = await Promise.all([
    catalog.call("qdash_search", { query: `zzqx ${secret} token-alice` }, options),
    catalog.call("qdash_search", { toolNames: [`qdash_${secret}`, "token-alice"] }, options),
    catalog.call("qdash_search", { query: 42, extra: secret }, options),
    catalog.call("qdash_search", { toolNames: "token-alice", [secret]: 1 }, options),
  ]);
  assert.equal(answers[2].isError, true);
  for (const answer of answers) {
    const text = textOf(answer);
    assert.ok(!text.includes(secret) && !text.includes(JSON.stringify(secret).slice(1, -1)), text);
    assert.doesNotMatch(text, /token-alice/);
  }
  assert.match(textOf(answers[0]), /\[redacted\]/);
  assert.match(textOf(answers[1]), /Not callable .*\[redacted\]/);
});

test("a caught maxCallResultBytes rejection still fails the execution", async () => {
  const catalog = codeModeCatalog({ maxCallResultBytes: 10_000 });
  const result = await execute(
    catalog,
    `
    let caught = "";
    try {
      await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", ${WINDOW_ARGS} });
    } catch (error) {
      caught = error.message;
    }
    return { caught: caught.length > 0 };
    `,
  );
  assert.equal(result.isError, true);
  const answer = answerOf(result);
  assert.equal(answer.ok, false);
  assert.equal(answer.result, undefined);
  assert.equal(answer.error.kind, "call_result_limit");
  assert.match(answer.error.message, /more than the 10000 bytes/);
  assert.equal(answer.calls[0].status, "refused");
});

test("a returned NaN or Infinity fails explicitly instead of reading as null", async () => {
  const catalog = codeModeCatalog();
  for (const [code, where] of [
    [`return NaN;`, /^TypeError: NaN at result:/],
    [`return Infinity;`, /^TypeError: Infinity at result:/],
    [`return -Infinity;`, /^TypeError: -Infinity at result:/],
    [`return { a: 1, b: { c: [1, 0 / 0] } };`, /NaN at result\.b\.c\[1\]/],
    [`return [1, { "odd key": 1 / 0 }];`, /Infinity at result\[1\]\["odd key"\]/],
    [
      `const median = [].reduce((a, b) => a + b, 0) / 0; return { median };`,
      /NaN at result\.median/,
    ],
    [`return { toJSON() { return { median: NaN }; } };`, /NaN at result\.median/],
    [`return { day: { toJSON: () => [1, Infinity] } };`, /Infinity at result\.day\[1\]/],
    [`return new Number(Infinity);`, /^TypeError: Infinity at result:/],
    [`return new Number(NaN);`, /^TypeError: NaN at result:/],
    [`return { values: [new Number(-Infinity)] };`, /-Infinity at result\.values\[0\]/],
    [
      `let reads = 0; return { get median() { return ++reads === 1 ? NaN : 1; } };`,
      /NaN at result\.median/,
    ],
  ]) {
    const result = await execute(catalog, code);
    assert.equal(result.isError, true, code);
    const answer = answerOf(result);
    assert.equal(answer.error.kind, "script");
    assert.match(answer.error.message, where);
    assert.match(answer.error.message, /would turn into null/);
  }
  // Finite values, nulls, strings, and cycles in unreturned data are fine.
  const fine = answerOf(
    await execute(
      catalog,
      `const a = {}; a.self = a; return { value: 1.5, missing: null, label: "NaN", nested: [0, -2e-300] };`,
    ),
  );
  assert.deepEqual(fine.result, { value: 1.5, missing: null, label: "NaN", nested: [0, -2e-300] });
  // The answer is the one snapshot the check serialized: a getter reads once, toJSON runs once.
  const snapshot = answerOf(
    await execute(
      catalog,
      `let reads = 0;
      const counted = { get median() { reads += 1; return reads === 1 ? 2.5 : NaN; } };
      let calls = 0;
      return { counted, json: { toJSON() { calls += 1; return calls === 1 ? { n: 3 } : { n: NaN }; } }, boxed: new Number(4), skipped: undefined };`,
    ),
  );
  assert.equal(snapshot.ok, true, JSON.stringify(snapshot));
  assert.deepEqual(snapshot.result, { counted: { median: 2.5 }, json: { n: 3 }, boxed: 4 });
  // A getter that turns NaN on a later read is read once: its first value, never null.
  const getter = answerOf(
    await execute(
      catalog,
      `let reads = 0; return { get median() { return ++reads === 1 ? 1 : NaN; } };`,
    ),
  );
  assert.deepEqual(getter.result, { median: 1 });
  // A boxed number whose valueOf turns NaN on a later read is coerced once, too.
  const boxed = answerOf(
    await execute(
      catalog,
      `let reads = 0; const n = new Number(1); n.valueOf = () => (++reads === 1 ? 1 : NaN); return { median: n };`,
    ),
  );
  assert.equal(boxed.ok, true, JSON.stringify(boxed));
  assert.deepEqual(boxed.result, { median: 1 });
  const boxedNaN = answerOf(
    await execute(
      catalog,
      `let reads = 0; const n = new Number(1); n.valueOf = () => (++reads === 1 ? NaN : 1); return { median: n };`,
    ),
  );
  assert.match(boxedNaN.error.message, /NaN at result\.median/);
  // Only a genuine Number object is boxed: a plain object that names itself "Number", or one
  // made from Number.prototype, is serialized as the object it is.
  const tagged = answerOf(
    await execute(catalog, `return { [Symbol.toStringTag]: "Number", value: 42 };`),
  );
  assert.equal(tagged.ok, true, JSON.stringify(tagged));
  assert.deepEqual(tagged.result, { value: 42 });
  const derived = answerOf(
    await execute(catalog, `const n = Object.create(Number.prototype); n.value = 3; return n;`),
  );
  assert.equal(derived.ok, true, JSON.stringify(derived));
  assert.deepEqual(derived.result, { value: 3 });
});

test("cancelling while the sandbox loads returns aborted at once, without waiting for it", async () => {
  const catalog = codeModeCatalog({ loadWasm: () => new Promise(() => {}) });
  const controller = new AbortController();
  const { value: result, requests } = await requestsDuring(async () => {
    setTimeout(() => controller.abort(), 20);
    const started = Date.now();
    const answer = await execute(catalog, `await tools.qdash_list_chips({}); return 1;`, {
      signal: controller.signal,
    });
    assert.ok(Date.now() - started < 1_000, "returns without waiting for the loader");
    return answer;
  });
  assert.equal(result.isError, true);
  const answer = answerOf(result);
  assert.equal(answer.ok, false);
  assert.equal(answer.error.kind, "aborted");
  assert.match(answer.error.message, /cancelled while the sandbox was loading/);
  assert.deepEqual(answer.calls, []);
  assert.deepEqual(requests, []);

  // A loader that resolves leaves no abort listener on the caller's signal.
  const signal = new AbortController().signal;
  const added = [];
  const removed = [];
  const add = signal.addEventListener.bind(signal);
  const remove = signal.removeEventListener.bind(signal);
  signal.addEventListener = (type, listener, options) => {
    if (type === "abort") added.push(listener);
    add(type, listener, options);
  };
  signal.removeEventListener = (type, listener, options) => {
    if (type === "abort") removed.push(listener);
    remove(type, listener, options);
  };
  const ran = answerOf(await execute(codeModeCatalog(), `return 1;`, { signal }));
  assert.equal(ran.result, 1);
  assert.ok(added.length > 0);
  assert.ok(removed.includes(added[0]), "the loader's abort listener is removed");
});

test("an options line sets the deadline, and its problems are refused before running", async () => {
  const catalog = codeModeCatalog();
  const timed = answerOf(
    await execute(catalog, `// @options: {"timeout_ms": 300}\nwhile (true) {}`),
  );
  assert.equal(timed.error.kind, "timeout");
  assert.match(timed.error.message, /300 ms/);
  const ran = answerOf(await execute(catalog, `// @options: {"timeout_ms": 5000}\nreturn 7;`));
  assert.equal(ran.result, 7);
  for (const [code, args, message] of [
    [`// @options: {"timeout_ms": 600000}\nreturn 1;`, {}, /more than the 60000 ms limit/],
    [`// @options: {"timeout_ms": 500}\nreturn 1;`, { timeoutMs: 500 }, /give the deadline once/],
    [`// @options: {"max_output_tokens": 10}\nreturn 1;`, {}, /max_output_tokens is not supported/],
    [`// @options: {"bogus": 1}\nreturn 1;`, {}, /refused the script/],
    [`return 1;\n// @options: {"timeout_ms": 5}`, {}, /refused the script/],
  ]) {
    const result = await execute(catalog, code, {}, args);
    assert.equal(result.isError, true, code);
    assert.match(textOf(result), message);
    assert.match(textOf(result), /Nothing was run/);
  }
});

test("parallel calls respect maxToolCalls and maxTotalInputBytes", async () => {
  const calls = answerOf(
    await execute(
      codeModeCatalog({ maxToolCalls: 3 }),
      `return await Promise.allSettled(Array.from({ length: 6 }, () => tools.qdash_current_time({})));`,
    ),
  );
  assert.equal(calls.ok, false);
  assert.equal(calls.error.kind, "call_limit");
  assert.equal(calls.calls.filter(({ status }) => status === "ok").length, 3);
  assert.equal(calls.calls.filter(({ status }) => status === "refused").length, 3);
  assert.equal(calls.stats.toolCalls, 6);

  const probe = answerOf(
    await execute(
      codeModeCatalog(),
      `await tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", ${WINDOW_ARGS}, qid: "0" });`,
    ),
  );
  const perCall = probe.stats.inputBytes;
  const budget = perCall * 2 + 1;
  const total = answerOf(
    await execute(
      codeModeCatalog({ maxTotalInputBytes: budget }),
      `return await Promise.allSettled(["0", "1", "2", "3"].map(() =>
        tools.qdash_get_timeseries({ chipId: "A64", parameter: "t1", ${WINDOW_ARGS}, qid: "0" })));`,
    ),
  );
  assert.equal(total.ok, false);
  assert.equal(total.error.kind, "input_limit");
  assert.equal(total.stats.inputBytes, perCall * 2);
  assert.ok(total.stats.inputBytes <= budget);
  assert.deepEqual(total.calls.map(({ status }) => status).sort(), [
    "ok",
    "ok",
    "refused",
    "refused",
  ]);
});

test("a JSON-escaped secret is scrubbed from every output channel", async () => {
  const catalog = codeModeCatalog();
  const secret = 'sec"ret\\tok\nen';
  const escaped = JSON.stringify(secret).slice(1, -1);
  const extra = { scrub: (text) => scrubSecrets(text, [secret, "token-alice"]) };
  const literal = JSON.stringify(secret);
  for (const code of [
    `text(${literal}); console.log({ k: ${literal} }); return { [${literal}]: ${literal}, nested: [${literal} + "!"] };`,
    `console.error(${literal}); throw new Error("failed with " + ${literal});`,
    `const data = await tools.qdash_get_timeseries({ chipId: "A64", parameter: "leaky", startAt: "a", endAt: "b" }); text(data.data["0"][0].unit); await tools.qdash_get_timeseries({ chipId: "A64", parameter: "broken", startAt: ${literal}, endAt: "b" });`,
  ]) {
    const result = await execute(catalog, code, extra);
    const text = textOf(result);
    assert.ok(!text.includes(secret), text);
    assert.ok(!text.includes(escaped), text);
    assert.doesNotMatch(text, /token-alice/);
    assert.match(text, /\[redacted\]/);
  }
});
