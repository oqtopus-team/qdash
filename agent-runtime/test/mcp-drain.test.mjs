import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer, request } from "node:http";
import { test } from "node:test";

// A remote MCP client answers a write's approval in a POST of its own, possibly on a new
// connection. When the runtime gets SIGTERM while the user is being asked, that answer must
// still reach the call, so the write completes; anything new is refused with 503, and the
// process exits cleanly once the call is done.

const USER = { Authorization: "Bearer qdash-user-token", "X-Project-Id": "p1" };
const PROTOCOL = "2025-06-18";

/** A fake QDash API that knows one user token and records each request. */
async function fakeQDash() {
  const calls = [];
  const server = createServer((req, res) => {
    calls.push(`${req.method} ${req.url}`);
    req.resume();
    const ok = req.headers.authorization === USER.Authorization;
    res.writeHead(ok ? 200 : 401, { "Content-Type": "application/json" });
    if (!ok) return void res.end(JSON.stringify({ detail: "Not authenticated" }));
    if (req.url.startsWith("/auth/me")) return void res.end(JSON.stringify({ username: "alice" }));
    if (req.url === "/forum/categories")
      return void res.end(JSON.stringify({ categories: [{ key: "other" }] }));
    if (req.url === "/forum/posts" && req.method === "POST") {
      return void res.end(JSON.stringify({ id: "post-1", title: "t", content: "c" }));
    }
    res.end("{}");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { server, calls, url: `http://127.0.0.1:${server.address().port}` };
}

/** One request on a connection of its own (no keep-alive reuse); resolves its status and body. */
function fresh(base, method, path, headers, body) {
  return new Promise((resolve, reject) => {
    const req = request(
      `${base}${path}`,
      {
        method,
        agent: false,
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json, text/event-stream",
          Connection: "close",
          ...headers,
        },
      },
      (res) => {
        let text = "";
        res.setEncoding("utf8");
        res.on("data", (chunk) => (text += chunk));
        res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, text }));
      },
    );
    req.on("error", reject);
    req.end(body === undefined ? undefined : JSON.stringify(body));
  });
}

/** The JSON-RPC messages of a server-sent event stream, as they arrive. */
async function* sseMessages(response) {
  const decoder = new TextDecoder();
  let buffered = "";
  for await (const chunk of response.body) {
    buffered += decoder.decode(chunk, { stream: true });
    let end;
    while ((end = buffered.indexOf("\n\n")) >= 0) {
      const event = buffered.slice(0, end);
      buffered = buffered.slice(end + 2);
      const data = event
        .split("\n")
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice(6))
        .join("\n");
      if (data) yield JSON.parse(data);
    }
  }
}

function startRuntime(qdashUrl) {
  const child = spawn(
    "bun",
    ["--preload", "./test/helpers/mcp-drain-preload.mjs", "src/server.ts"],
    {
      cwd: new URL("..", import.meta.url),
      env: {
        ...process.env,
        AGENT_RUNTIME_TOKEN: "test-runtime-token",
        AGENT_RUNTIME_TOKEN_FILE: "",
        AGENT_RUNTIME_SHUTDOWN_GRACE_MS: "20000",
        QDASH_BASE_URL: qdashUrl,
        QDASH_MCP_READ_ONLY: "",
      },
    },
  );
  let output = "";
  child.stdout.on("data", (chunk) => (output += chunk));
  child.stderr.on("data", (chunk) => (output += chunk));
  const exited = new Promise((resolve) => child.on("close", (code) => resolve(code)));
  const port = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`runtime did not start:\n${output}`)), 30_000);
    child.stdout.on("data", () => {
      const match = /TEST_PORT (\d+)/.exec(output);
      if (match) {
        clearTimeout(timer);
        resolve(Number(match[1]));
      }
    });
  });
  return { child, port, exited, output: () => output };
}

test(
  "SIGTERM during an MCP approval: the answer still lands, new work gets 503",
  { timeout: 60_000 },
  async () => {
    const qdash = await fakeQDash();
    const runtime = startRuntime(qdash.url);
    try {
      const base = `http://127.0.0.1:${await runtime.port}`;
      const init = await fresh(base, "POST", "/mcp", USER, {
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: {
          protocolVersion: PROTOCOL,
          capabilities: { elicitation: { form: {} } },
          clientInfo: { name: "drain", version: "0" },
        },
      });
      assert.equal(init.status, 200, init.text);
      const session = {
        "Mcp-Session-Id": init.headers["mcp-session-id"],
        "Mcp-Protocol-Version": PROTOCOL,
      };
      assert.ok(session["Mcp-Session-Id"]);
      const initialized = await fresh(
        base,
        "POST",
        "/mcp",
        { ...USER, ...session },
        {
          jsonrpc: "2.0",
          method: "notifications/initialized",
        },
      );
      assert.equal(initialized.status, 202);

      const call = await fetch(`${base}/mcp`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json, text/event-stream",
          ...USER,
          ...session,
        },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: {
            name: "qdash_create_forum_post",
            arguments: { request: { title: "t", content: "c" } },
          },
        }),
      });
      assert.equal(call.status, 200);
      const messages = sseMessages(call);
      const asked = (await messages.next()).value;
      assert.equal(asked.method, "elicitation/create");
      assert.ok(!qdash.calls.includes("POST /forum/posts"), "nothing is written before approval");

      runtime.child.kill("SIGTERM");
      // The shutdown has started once /health reports draining; the listener stays open.
      for (let health; health?.status !== 503;) {
        health = await fresh(base, "GET", "/health", {});
      }
      const initializeAgain = await fresh(base, "POST", "/mcp", USER, {
        jsonrpc: "2.0",
        id: 3,
        method: "initialize",
        params: {
          protocolVersion: PROTOCOL,
          capabilities: {},
          clientInfo: { name: "x", version: "0" },
        },
      });
      assert.equal(initializeAgain.status, 503);
      const newCall = await fresh(
        base,
        "POST",
        "/mcp",
        { ...USER, ...session },
        {
          jsonrpc: "2.0",
          id: 4,
          method: "tools/list",
        },
      );
      assert.equal(newCall.status, 503);
      assert.equal((await fresh(base, "GET", "/mcp", { ...USER, ...session })).status, 503);
      const protectedRoute = await fresh(base, "GET", "/skills", {
        Authorization: "Bearer test-runtime-token",
      });
      assert.equal(protectedRoute.status, 503);

      // The user's answer, on a new connection, still reaches the waiting call.
      const answer = await fresh(
        base,
        "POST",
        "/mcp",
        { ...USER, ...session },
        {
          jsonrpc: "2.0",
          id: asked.id,
          result: { action: "accept", content: { approve: true } },
        },
      );
      assert.equal(answer.status, 202, answer.text);
      const result = (await messages.next()).value;
      assert.equal(result.id, 2);
      assert.equal(result.result.isError, undefined, JSON.stringify(result));
      assert.equal(qdash.calls.filter((line) => line === "POST /forum/posts").length, 1);

      assert.equal(await runtime.exited, 0, runtime.output());
      assert.match(runtime.output(), /TEST_DISPOSED/);
    } finally {
      runtime.child.kill("SIGKILL");
      qdash.server.closeAllConnections();
      await new Promise((resolve) => qdash.server.close(resolve));
    }
  },
);
