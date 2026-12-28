import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer, request } from "node:http";
import { test } from "node:test";
import { startServer, parseServeArgs } from "../src/index.ts";

test("Access listener takes a project from the path and ignores client credentials", async () => {
  const requests = [];
  const api = createServer((req, res) => {
    requests.push([req.url, req.headers.authorization, req.headers["x-project-id"]]);
    res.setHeader("content-type", "application/json");
    if (req.headers.authorization !== "Bearer cfmcp.test.only.fixture")
      return res.writeHead(403).end("{}");
    if (req.url === "/auth/me")
      return res.end(JSON.stringify({ username: "alice", default_project_id: "p" }));
    if (req.url === "/projects/p") return res.end(JSON.stringify({ project_id: "p" }));
    if (req.url === "/chips") return res.end(JSON.stringify({ chips: [] }));
    res.writeHead(403).end("{}");
  });
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const args = parseServeArgs(["--port", "0"], {
    QDASH_MCP_ACCESS_HOST: "mcp.example.org",
    QDASH_BASE_URL: "http://127.0.0.1:" + api.address().port,
  });
  assert.equal(args.kind, "run");
  const mcp = await startServer(args.config);
  function post(path, assertion, method = "tools/list", params = {}, host = "mcp.example.org") {
    return new Promise((resolve, reject) => {
      const req = request(
        mcp.url + path,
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
    assert.equal((await post("/mcp")).status, 401);
    assert.equal((await post("/mcp/p", "bad")).status, 401);
    assert.equal(
      (await post("/mcp/p", assertion, "tools/list", {}, "other.example.org")).status,
      404,
    );
    assert.equal((await post("/api", assertion)).status, 404);
    assert.equal(requests.length, 0);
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
    await mcp.shutdown();
    api.closeAllConnections();
    api.close();
  }
});
