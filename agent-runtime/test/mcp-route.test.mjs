import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";

// The remote MCP endpoint is mounted apart from the protected routes: it takes the
// caller's own QDash bearer token (checked by QDash at QDASH_BASE_URL), never the
// runtime bearer, while every protected route still requires the runtime bearer.
test(
  "server routes: /mcp authenticates with the QDash token, protected routes keep the runtime token",
  { timeout: 60_000 },
  () => {
    const script = `
    import assert from "node:assert/strict";
    import { once } from "node:events";
    import { createServer, Server } from "node:http";
    import { mock } from "bun:test";
    import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";

    // A fake QDash API that knows one user token.
    const upstreamCalls = [];
    const upstream = createServer((req, res) => {
      upstreamCalls.push([req.url, req.headers.authorization ?? null, req.headers["x-project-id"] ?? null]);
      const ok = req.headers.authorization === "Bearer qdash-user-token";
      res.writeHead(ok ? 200 : 401, { "Content-Type": "application/json" });
      if (!ok) return void res.end(JSON.stringify({ detail: "Not authenticated" }));
      if (req.url.startsWith("/auth/me")) return void res.end(JSON.stringify({ username: "alice" }));
      if (req.url.startsWith("/chips")) return void res.end(JSON.stringify({ chips: [{ chip_id: "C64", size: 64 }] }));
      res.end("{}");
    });
    await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));

    let server;
    const listen = Server.prototype.listen;
    Server.prototype.listen = function (...args) {
      if (this === upstream) return listen.apply(this, args);
      server = this;
      return listen.call(this, 0, "127.0.0.1");
    };
    const calls = [];
    mock.module("../src/runtime.ts", () => ({
      BACKGROUND_CONTEXT,
      SharedRuntime: { create: async () => ({
        listToolNames: () => [],
        expandSkillCommand: (message) => message,
        storePath: () => "/nonexistent/mcp-route/store.sqlite",
        chatSkills: () => (calls.push("chatSkills"), []),
        chatModels: async () => [],
        evaluationModels: async () => [],
        chatSystemPrompt: () => ({}),
      }) },
      answerText: async () => "",
      pendingApproval: async () => undefined,
    }));
    process.env.AGENT_RUNTIME_TOKEN = "test-runtime-token";
    delete process.env.AGENT_RUNTIME_TOKEN_FILE;
    process.env.QDASH_BASE_URL = "http://127.0.0.1:" + upstream.address().port;
    // The default: read-only and stateless unless the operator opts in.
    delete process.env.QDASH_MCP_ENABLE_WRITES;
    await import("../src/server.ts");
    if (!server.listening) await once(server, "listening");
    const base = "http://127.0.0.1:" + server.address().port;
    const RUNTIME = { Authorization: "Bearer test-runtime-token" };
    const USER = { Authorization: "Bearer qdash-user-token" };
    const rpc = (id, method, params = {}) => JSON.stringify({ jsonrpc: "2.0", id, method, params });
    const mcp = async (headers, body, method = "POST", path = "/mcp") => {
      const response = await fetch(base + path, {
        method,
        headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", ...headers },
        ...(method === "POST" ? { body } : {}),
      });
      return { status: response.status, headers: response.headers, text: await response.text() };
    };
    const initialize = rpc(1, "initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "t", version: "0" } });
    try {
      // No bearer: 401 from the MCP endpoint itself, before QDash or the runtime is asked.
      const missing = await mcp({}, initialize);
      assert.equal(missing.status, 401);
      assert.match(missing.headers.get("www-authenticate"), /^Bearer/);
      assert.deepEqual(upstreamCalls, []);

      // The runtime bearer is not a QDash token: QDash refuses it.
      const runtimeBearer = await mcp(RUNTIME, initialize);
      assert.equal(runtimeBearer.status, 401);
      assert.match(runtimeBearer.headers.get("www-authenticate"), /invalid_token/);
      assert.doesNotMatch(runtimeBearer.text, /test-runtime-token/);

      // The user's QDash token works without the runtime bearer.
      const init = await mcp({ ...USER, "X-Project-Id": "p1" }, initialize);
      assert.equal(init.status, 200, init.text);
      assert.equal(JSON.parse(init.text).result.serverInfo.name, "qdash");
      const listed = await mcp(USER, rpc(2, "tools/list"));
      assert.equal(listed.status, 200);
      const names = JSON.parse(listed.text).result.tools.map((tool) => tool.name);
      assert.ok(names.includes("qdash_list_chips"));
      assert.ok(!names.includes("qdash_run_pipeline"));
      const called = await mcp({ ...USER, "X-Project-Id": "p1" }, rpc(3, "tools/call", { name: "qdash_list_chips", arguments: {} }));
      assert.equal(called.status, 200);
      assert.match(JSON.parse(called.text).result.content[0].text, /C64/);
      assert.deepEqual(upstreamCalls.at(-1), ["/chips", "Bearer qdash-user-token", "p1"]);
      const refused = await mcp(USER, rpc(4, "tools/call", { name: "qdash_run_pipeline", arguments: { chipId: "C64" } }));
      assert.equal(JSON.parse(refused.text).result.isError, true);

      // A query string still names the endpoint; other paths below /mcp do not.
      assert.equal((await mcp(USER, rpc(5, "tools/list"), "POST", "/mcp?x=1")).status, 200);
      assert.equal((await mcp(USER, rpc(6, "tools/list"), "POST", "/mcp/")).status, 404);
      assert.equal((await mcp(USER, rpc(7, "tools/list"), "POST", "/mcp/extra")).status, 404);
      // GET and DELETE: 405 for an authenticated caller of this stateless endpoint.
      assert.equal((await mcp(USER, undefined, "GET")).status, 405);
      assert.equal((await mcp(USER, undefined, "DELETE")).status, 405);

      // Protected routes still require the runtime bearer; a QDash user token is not it.
      for (const [method, path] of [["GET", "/skills"], ["POST", "/chat"], ["DELETE", "/session"]]) {
        for (const headers of [{}, USER]) {
          const response = await fetch(base + path, { method, headers, ...(method === "GET" ? {} : { body: "{}" }) });
          assert.equal(response.status, 401, method + " " + path);
        }
      }
      assert.deepEqual(calls, []);
      assert.equal((await fetch(base + "/skills", { headers: RUNTIME })).status, 200);
    } finally {
      server.closeAllConnections();
      upstream.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
      await new Promise((resolve) => upstream.close(resolve));
    }
    console.log("SCENARIO OK");
  `;
    const result = spawnSync("bun", ["--eval", script], {
      cwd: new URL(".", import.meta.url),
      encoding: "utf8",
      timeout: 50_000,
    });
    assert.equal(result.status, 0, `${result.error ?? ""}\n${result.stdout}\n${result.stderr}`);
    assert.match(result.stdout, /SCENARIO OK/);
  },
);
