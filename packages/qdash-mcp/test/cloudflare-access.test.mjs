import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer, request } from "node:http";
import { test } from "node:test";
import { createRuntimeMcpHandler } from "../src/index.ts";

test("Access route takes a project from the path and ignores client credentials", async () => {
  const requests = [];
  const api = createServer((req, res) => {
    requests.push([req.url, req.headers.authorization, req.headers["x-project-id"]]);
    res.setHeader("content-type", "application/json");
    if (req.headers.authorization !== "Bearer cfmcp.test.only.fixture")
      return res.writeHead(403).end("{}");
    if (req.url === "/auth/me")
      return res.end(
        JSON.stringify({ user_id: "alice", username: "alice", default_project_id: "p" }),
      );
    if (req.url === "/projects/p") return res.end(JSON.stringify({ project_id: "p" }));
    if (req.url === "/chips") return res.end(JSON.stringify({ chips: [] }));
    res.writeHead(403).end("{}");
  });
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const options = {
    enableWrites: false,
    enableFeedback: false,
    webUrl: "https://lab.example.org/",
    baseUrl: "http://127.0.0.1:" + api.address().port,
  };
  const mcp = createRuntimeMcpHandler({ ...options, enableAccess: true });
  const disabled = createRuntimeMcpHandler({ ...options, enableAccess: false });
  let handler = disabled;
  const server = createServer((req, res) => void handler.handle(req, res));
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  function post(path, assertion, method = "tools/list", params = {}, host = "lab.example.org") {
    return new Promise((resolve, reject) => {
      const req = request(
        "http://127.0.0.1:" + server.address().port + path,
        {
          method: "POST",
          headers: {
            host,
            "Content-Type": "application/json",
            accept: "application/json, text/event-stream",
            authorization: "Bearer ignored",
            "x-project-id": "spoofed",
            ...(assertion ? { "cf-access-jwt-assertion": assertion } : {}),
          },
        },
        (res) => {
          let body = "";
          res.on("data", (chunk) => (body += chunk));
          res.on("end", () => resolve({ status: res.statusCode, body }));
        },
      );
      req.on("error", reject);
      req.end(JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }));
    });
  }
  try {
    const assertion = "test.only.fixture";
    assert.equal((await post("/mcp/p", assertion)).status, 404);
    handler = mcp;
    assert.equal((await post("/mcp/p")).status, 401);
    assert.equal((await post("/mcp/p/more", assertion)).status, 404);
    assert.equal((await post("/mcp/p", "bad")).status, 401);
    assert.equal(
      (await post("/mcp/p", assertion, "tools/list", {}, "other.example.org")).status,
      404,
    );
    assert.equal((await post("/api", assertion)).status, 404);
    assert.equal(requests.length, 0);
    assert.equal((await post("/mcp", assertion)).status, 403);
    assert.equal(requests[0][1], "Bearer ignored");
    requests.length = 0;
    assert.equal((await post("/mcp/private", assertion)).status, 403);
    assert.equal((await post("/mcp/p", "wrong.only.fixture")).status, 403);
    const response = await post("/mcp/p", assertion);
    assert.equal(response.status, 200);
    const tools = JSON.parse(response.body).result.tools;
    assert.ok(tools.some((t) => t.name === "qdash_list_chips"));
    assert.ok(tools.every((t) => t.annotations?.readOnlyHint === true));
    assert.ok(!response.body.includes(assertion));
    const chips = await post("/mcp/p", assertion, "tools/call", {
      name: "qdash_list_chips",
      arguments: {},
    });
    assert.equal(chips.status, 200);
    assert.ok(!JSON.parse(chips.body).result.isError);
    assert.ok(requests.some(([path, , project]) => path === "/chips" && project === "p"));
    assert.ok(!requests.some(([, , project]) => project === "spoofed"));
  } finally {
    await Promise.all([mcp.close(), disabled.close()]);
    server.closeAllConnections();
    server.close();
    api.closeAllConnections();
    api.close();
  }
});
