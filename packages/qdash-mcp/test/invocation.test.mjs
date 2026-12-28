/**
 * Every request of a tool call, and its usage report if any, name one project, although the user's default
 * project changes while the call runs.
 */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";

import {
  createQDashMcpHandler,
  createQDashStdioServer,
  createUsageReporter,
  resolveLocalQDash,
} from "../src/index.ts";

const TOKEN = "alice-opaque-value";
const SCRIPT = {
  code: `const first = await tools.qdash_list_chips({});
    const second = await tools.qdash_list_chips({});
    return [first, second].map(({ chips }) => chips[0].chip_id);`,
};

/** The user's default project as QDash has it. */
let defaultProject;
/** Requests to QDash but the reports, as path and the project it used: named, else the default. */
let requests;
let reports;
/** Run as QDash takes a request to a path; may change the default or keep the answer back. */
let hooks;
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
  const named = req.headers["x-project-id"];
  const project = named ?? defaultProject;
  if (pathname === "/mcp-usage/events") {
    const { events } = JSON.parse(body);
    reports.push([project, events.map(({ tool, source }) => `${source}:${tool}`)]);
    return void res.writeHead(204).end();
  }
  requests.push([pathname, named, project]);
  const status = await hooks[pathname]?.();
  if (status) return json(status, { detail: "down" });
  if (pathname === "/auth/me") {
    // As the user was when the request came in, however late the answer.
    return json(200, { user_id: "u", username: "alice", default_project_id: project ?? null });
  }
  if (pathname === "/auth/login") {
    return json(200, { access_token: TOKEN, token_type: "bearer" });
  }
  if (pathname === "/chips") return json(200, { chips: [{ chip_id: `chip-of-${project}` }] });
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
  defaultProject = "A";
  requests = [];
  reports = [];
  hooks = {};
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

const textOf = (result) => result.content.map((block) => block.text ?? "").join("\n");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** The local server, whose calls ask for the default project themselves. */
async function withLocal({ env = {}, ...options }, run) {
  const local = await resolveLocalQDash(
    { useEnv: true },
    { QDASH_BASE_URL: baseUrl, QDASH_API_TOKEN: TOKEN, ...env },
  );
  const usage = createUsageReporter({ connect: local.connect });
  const server = createQDashStdioServer(local, { usage, ...options });
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client({ name: "codex", version: "1" });
  await client.connect(clientTransport);
  try {
    await run((name, args = {}) => client.callTool({ name, arguments: args }));
  } finally {
    await client.close();
    await server.close();
    await usage.close();
  }
}

/** The remote endpoint, which learns the default project as it checks each request's token. */
const remote = (enableWrites) => async (options, run) => {
  const handler = createQDashMcpHandler({
    baseUrl,
    enableWrites,
    log: () => undefined,
    ...options,
  });
  const server = createServer((req, res) => void handler.handle(req, res));
  const url = await listen(server);
  const client = new Client({ name: "codex", version: "1" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${url}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}` } },
    }),
  );
  try {
    await run((name, args = {}) => client.callTool({ name, arguments: args }));
  } finally {
    await client.close();
    // The report of a single request leaves once its response is closed.
    await sleep(50);
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
};

const HOSTS = [
  ["local", withLocal],
  ["sessions", remote(true)],
  ["stateless", remote(false)],
];

for (const [host, withHost] of HOSTS) {
  test(`${host}: a late answer about the default project moves neither the call nor its report`, async () => {
    await withHost({}, async (call) => {
      hooks["/auth/me"] = async () => {
        await sleep(50);
        defaultProject = "B";
      };
      const result = await call("qdash_list_chips");
      hooks = {};
      assert.match(textOf(result), /chip-of-A/);
    });
    assert.deepEqual(
      requests.filter(([path]) => path === "/chips"),
      [["/chips", "A", "A"]],
    );
    assert.deepEqual(reports, [["A", ["mcp:qdash_list_chips"]]]);
  });

  test(`${host}: a script stays in the project it began in, and so do its reports`, async () => {
    await withHost({}, async (call) => {
      hooks["/chips"] = () => {
        defaultProject = "B";
      };
      const { result } = JSON.parse(textOf(await call("qdash_execute", SCRIPT)));
      assert.deepEqual(result, ["chip-of-A", "chip-of-A"]);
      // The next call works in, and is counted for, the new default.
      assert.match(textOf(await call("qdash_list_chips")), /chip-of-B/);
    });
    const script = [
      "code_mode:qdash_list_chips",
      "code_mode:qdash_list_chips",
      "mcp:qdash_execute",
    ];
    assert.deepEqual(reports, [
      ["A", script],
      ["B", ["mcp:qdash_list_chips"]],
    ]);
  });

  test(`${host}: with telemetry off a script stays in its project too, and reports nothing`, async () => {
    await withHost({ enableTelemetry: false }, async (call) => {
      hooks["/chips"] = () => {
        defaultProject = "B";
      };
      const { result } = JSON.parse(textOf(await call("qdash_execute", SCRIPT)));
      assert.deepEqual(result, ["chip-of-A", "chip-of-A"]);
    });
    assert.deepEqual(
      requests.filter(([path]) => path === "/chips").map(([, named]) => named),
      ["A", "A"],
    );
    assert.deepEqual(reports, []);
  });

  test(`${host}: without a default project the call runs and is not counted`, async () => {
    defaultProject = undefined;
    await withHost({}, async (call) => {
      assert.notEqual((await call("qdash_list_chips")).isError, true);
      assert.notEqual((await call("qdash_execute", SCRIPT)).isError, true);
    });
    assert.ok(requests.every(([, named]) => named === undefined));
    assert.deepEqual(reports, []);
  });
}

test("a lookup that fails or hangs breaks no call, which is then not counted", async () => {
  await withLocal({}, async (call) => {
    for (const lookup of [() => 500, () => 401, () => new Promise(() => {})]) {
      hooks["/auth/me"] = lookup;
      const started = Date.now();
      assert.match(textOf(await call("qdash_list_chips")), /chip-of-A/);
      assert.ok(Date.now() - started < 3_000);
    }
  });
  assert.deepEqual(reports, []);
});

test("each call asks for the default project once, and only when it needs it", async () => {
  const lookups = () => requests.filter(([path]) => path === "/auth/me").length;
  await withLocal({}, (call) => call("qdash_execute", SCRIPT));
  assert.equal(lookups(), 1);

  requests = [];
  await withLocal({ env: { QDASH_PROJECT_ID: "own" } }, (call) => call("qdash_list_chips"));
  assert.equal(lookups(), 0);
  assert.deepEqual(reports.at(-1), ["own", ["mcp:qdash_list_chips"]]);
});

const PASSWORD = { QDASH_API_TOKEN: undefined, QDASH_USERNAME: "alice", QDASH_PASSWORD: "pw" };

test("a sign-in that takes long holds a call back for two seconds at most", async () => {
  await withLocal({ env: PASSWORD }, async (call) => {
    hooks["/auth/login"] = () => sleep(4_000);
    const started = Date.now();
    const result = await call("qdash_current_time");
    const elapsed = Date.now() - started;
    assert.notEqual(result.isError, true, textOf(result));
    assert.ok(elapsed >= 1_900 && elapsed < 3_000, `${elapsed} ms`);
  });
  assert.deepEqual(reports, []);
});

test("a call goes on in a session of its own after a lookup that was cut off", async () => {
  await withLocal({ env: PASSWORD }, async (call) => {
    let logins = 0;
    hooks["/auth/login"] = () => {
      logins += 1;
      // Only the lookup's sign-in hangs.
      return logins === 1 ? new Promise(() => {}) : undefined;
    };
    assert.match(textOf(await call("qdash_list_chips")), /chip-of-A/);
    assert.equal(logins, 2);
  });
  assert.deepEqual(reports, []);
});

test("a call that outlasts the lookup's deadline is not cut off by it", async () => {
  await withLocal({ env: PASSWORD }, async (call) => {
    hooks["/chips"] = () => sleep(2_500);
    assert.match(textOf(await call("qdash_list_chips")), /chip-of-A/);
  });
  // The lookup and the call shared one sign-in; the report has its own.
  assert.equal(requests.filter(([path]) => path === "/auth/login").length, 1 + reports.length);
  assert.deepEqual(reports, [["A", ["mcp:qdash_list_chips"]]]);
});
