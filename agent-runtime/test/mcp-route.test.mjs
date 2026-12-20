import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { test } from "node:test";

// The remote MCP endpoint is mounted apart from the protected routes: it takes the
// caller's own QDash bearer token (checked by QDash at QDASH_BASE_URL), never the
// runtime bearer, while every protected route still requires the runtime bearer. By default
// it offers writes over sessions; QDASH_MCP_READ_ONLY=1 makes it read-only and stateless.
test(
  "server routes: /mcp authenticates with the QDash token, protected routes keep the runtime token",
  { timeout: 60_000 },
  async () => {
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
    const readOnly = process.env.QDASH_MCP_READ_ONLY === "1";
    await import("../src/server.ts");
    if (!server.listening) await once(server, "listening");
    const base = "http://127.0.0.1:" + server.address().port;
    const RUNTIME = { Authorization: "Bearer test-runtime-token" };
    const USER = { Authorization: "Bearer qdash-user-token" };
    const rpc = (id, method, params = {}) => JSON.stringify({ jsonrpc: "2.0", id, method, params });
    // The session the default endpoint opens at initialize; requests of it must name it.
    let session = {};
    const mcp = async (headers, body, method = "POST", path = "/mcp") => {
      const response = await fetch(base + path, {
        method,
        headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", ...session, ...headers },
        ...(method === "POST" ? { body } : {}),
      });
      const raw = await response.text();
      // A session answers as a server-sent event; the stateless endpoint with plain JSON.
      const data = raw.split("\\n").find((line) => line.startsWith("data: "));
      return { status: response.status, headers: response.headers, text: data ? data.slice(6) : raw };
    };
    const PROJECT = { "X-Project-Id": "p1" };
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
      const init = await mcp({ ...USER, ...PROJECT }, initialize);
      assert.equal(init.status, 200, init.text);
      assert.equal(JSON.parse(init.text).result.serverInfo.name, "qdash");
      const sessionId = init.headers.get("mcp-session-id");
      assert.equal(sessionId === null, readOnly);
      if (sessionId) session = { "Mcp-Session-Id": sessionId, "Mcp-Protocol-Version": "2025-06-18" };
      const listed = await mcp({ ...USER, ...PROJECT }, rpc(2, "tools/list"));
      assert.equal(listed.status, 200);
      const names = JSON.parse(listed.text).result.tools.map((tool) => tool.name);
      assert.ok(names.includes("qdash_list_chips"));
      assert.equal(names.includes("qdash_run_pipeline"), !readOnly);
      assert.ok(!names.includes("qdash_raw_get"));
      const called = await mcp({ ...USER, ...PROJECT }, rpc(3, "tools/call", { name: "qdash_list_chips", arguments: {} }));
      assert.equal(called.status, 200);
      assert.match(JSON.parse(called.text).result.content[0].text, /C64/);
      assert.deepEqual(upstreamCalls.at(-1), ["/chips", "Bearer qdash-user-token", "p1"]);
      // Read-only refuses it; with writes, this client declared no elicitation, so it fails closed.
      const before = upstreamCalls.length;
      const refused = await mcp({ ...USER, ...PROJECT }, rpc(4, "tools/call", { name: "qdash_run_pipeline", arguments: { chipId: "C64", planId: "plan-1" } }));
      assert.equal(JSON.parse(refused.text).result.isError, true);
      assert.match(JSON.parse(refused.text).result.content[0].text, readOnly ? /started read-only/ : /does not support form elicitation/);
      // Only the token check reached QDash: no plan read, no write.
      assert.ok(upstreamCalls.slice(before).every(([url]) => url.startsWith("/auth/me") || url.startsWith("/projects/")));

      // A query string still names the endpoint; other paths below /mcp do not.
      assert.equal((await mcp({ ...USER, ...PROJECT }, rpc(5, "tools/list"), "POST", "/mcp?x=1")).status, 200);
      assert.equal((await mcp(USER, rpc(6, "tools/list"), "POST", "/mcp/")).status, 404);
      assert.equal((await mcp(USER, rpc(7, "tools/list"), "POST", "/mcp/extra")).status, 404);
      if (readOnly) {
        // GET and DELETE: 405 for an authenticated caller of the stateless endpoint.
        assert.equal((await mcp(USER, undefined, "GET")).status, 405);
        assert.equal((await mcp(USER, undefined, "DELETE")).status, 405);
      } else {
        // The session belongs to its token and project: another project cannot use or end it.
        assert.equal((await mcp(USER, rpc(8, "tools/list"))).status, 404);
        assert.equal((await mcp(USER, undefined, "DELETE")).status, 404);
        assert.equal((await mcp({ ...USER, ...PROJECT }, undefined, "DELETE")).status, 200);
        assert.equal((await mcp({ ...USER, ...PROJECT }, rpc(9, "tools/list"))).status, 404);
        session = {};
      }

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
    // Both modes at once, each in its own process: the server reads its environment at import.
    const run = (readOnly) =>
      new Promise((resolve) => {
        const env = { ...process.env };
        delete env.QDASH_MCP_READ_ONLY;
        if (readOnly) env.QDASH_MCP_READ_ONLY = "1";
        const child = spawn("bun", ["--eval", script], { cwd: new URL(".", import.meta.url), env });
        let stdout = "";
        let stderr = "";
        child.stdout.on("data", (chunk) => (stdout += chunk));
        child.stderr.on("data", (chunk) => (stderr += chunk));
        const timer = setTimeout(() => child.kill(), 50_000);
        child.on("close", (status) => {
          clearTimeout(timer);
          resolve({ status, stdout, stderr });
        });
      });
    const results = await Promise.all([run(false), run(true)]);
    for (const [index, result] of results.entries()) {
      const mode = index === 0 ? "default" : "read-only";
      assert.equal(result.status, 0, `${mode}\n${result.stdout}\n${result.stderr}`);
      assert.match(result.stdout, /SCENARIO OK/, mode);
    }
  },
);
