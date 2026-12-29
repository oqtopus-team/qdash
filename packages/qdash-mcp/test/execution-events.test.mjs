import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { once } from "node:events";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { z } from "zod";
import { createRuntimeMcpHandler } from "../src/index.ts";
import { ExecutionEvents } from "../src/execution-events.ts";
import { callbackUrl, publicAddress } from "../src/event-webhook.ts";

test("callbacks require the configured HTTPS origin and a public IPv4 address", () => {
  for (const value of [
    "http://receiver.example",
    "https://receiver.example@evil.example",
    "https://receiver.example:444",
    "https://receiver.example.evil",
    "https://receiver.example/#secret",
  ])
    assert.throws(() => callbackUrl(value, "receiver.example"));
  for (const ip of [
    "127.0.0.1",
    "10.1.2.3",
    "192.168.0.1",
    "100.64.0.1",
    "::1",
    "169.254.169.254",
    "198.18.1.1",
    "0.0.0.0",
    "224.1.0.1",
  ])
    assert.equal(publicAddress(ip), false);
  assert.throws(() => callbackUrl("https://127.0.0.1/cb"));
  assert.throws(() => callbackUrl("https://internal/cb"));
  assert.ok(publicAddress("8.8.8.8"));
});

for (const oauth of [false, true])
  test(
    "HTTP execution subscriptions, restart and revocation " + (oauth ? "Access" : "bearer"),
    async () => {
      const dir = mkdtempSync(join(tmpdir(), "qdash-events-"));
      const key = randomBytes(32);
      const secret = "whsec_" + key.toString("base64");
      const sent = [];
      let allowed = true;
      let status = 204;
      let echo = false;
      const config = {
        inbox: join(dir, "inbox"),
        stateFile: join(dir, "sealed"),
        ...(oauth ? { host: "receiver.example" } : {}),
        key: randomBytes(32),
        post: async (url, body, headers) => {
          const payload = JSON.parse(body);
          const expected = createHmac("sha256", key)
            .update([headers["webhook-id"], headers["webhook-timestamp"], body].join("."))
            .digest("base64");
          assert.equal(headers["webhook-signature"], "v1," + expected);
          if (payload.type === "verification")
            return {
              status: 200,
              body: JSON.stringify({ challenge: echo ? payload.challenge : "wrong" }),
            };
          assert.equal(headers["webhook-id"], payload.eventId);
          sent.push(payload);
          return { status, body: "" };
        },
      };
      const exp = Math.floor(Date.now() / 1000) + 3600;
      const jwt = "test." + Buffer.from(JSON.stringify({ exp })).toString("base64url") + ".fixture";
      const options = {
        executionEvents: config,
        enableAccess: oauth,
        webUrl: "https://lab.example",
        enableWrites: oauth,
        baseUrl: "http://api.example",
        log: () => {},
        fetch: async (input, init) => {
          const path = new URL(input).pathname;
          assert.equal(
            new Headers(init.headers).get("authorization"),
            oauth ? "Bearer cfmcp." + jwt : "Bearer alice",
          );
          if (path === "/auth/me")
            return Response.json({ user_id: "alice", default_project_id: "p", username: "alice" });
          if (path === "/projects/p") return Response.json({}, { status: allowed ? 200 : 403 });
          return Response.json({
            chip_id: "chip",
            flow_name: "full",
            status: "running",
            note: { sensitive: true },
          });
        },
      };
      const handler = createRuntimeMcpHandler(options);
      const server = createServer((req, res) => {
        if (oauth) {
          req.headers.host = "lab.example";
          req.headers["cf-access-jwt-assertion"] = jwt;
        }
        void handler.handle(req, res);
      });
      server.listen(0, "127.0.0.1");
      await once(server, "listening");
      let raw;
      const client = new Client({ name: "events", version: "1" });
      const call = (method, params) => client.request({ method, params }, z.looseObject({}));
      const delivery = { mode: "webhook", url: "https://receiver.example/callback", secret };
      const params = {
        name: "execution.started",
        arguments: { flow_name: "full", chip_id: "chip" },
        delivery,
      };
      try {
        await client.connect(
          new StreamableHTTPClientTransport(
            new URL("http://127.0.0.1:" + server.address().port + (oauth ? "/mcp/p" : "/mcp")),
            {
              fetch: async (input, init) => {
                const response = await fetch(input, init);
                if (init?.body?.includes("initialize") && !raw) raw = await response.clone().text();
                return response;
              },
              requestInit: { headers: { authorization: "Bearer alice" } },
            },
          ),
        );
        // SDK 1.x strips unrecognized capabilities when parsing initialize. Inspect the wire.
        assert.match(raw, /"events":{}/);
        assert.ok(raw.includes("io.modelcontextprotocol/events"));
        assert.deepEqual(
          (await call("events/list")).events.map((e) => e.name),
          ["execution.started", "execution.completed", "execution.failed", "execution.cancelled"],
        );
        await assert.rejects(
          call("events/subscribe", { ...params, arguments: { project_id: "other" } }),
          { code: -32602 },
        );
        await assert.rejects(call("events/subscribe", params), { code: -32015 });
        echo = true;
        const first = await call("events/subscribe", params);
        if (oauth) assert.equal(Date.parse(first.refreshBefore), exp * 1000);
        assert.equal(
          (
            await call("events/subscribe", {
              ...params,
              arguments: { chip_id: "chip", flow_name: "full" },
            })
          ).id,
          first.id,
        );
        const discard = { ...params, name: "execution.completed" };
        await call("events/subscribe", discard);
        await call("events/unsubscribe", discard);
        await call("events/unsubscribe", discard);
        await call("events/subscribe", { ...params, arguments: { chip_id: "elsewhere" } });
        for (const name of ["execution.failed", "execution.cancelled"])
          await call("events/subscribe", { ...params, name });
        await client.close();
        await handler.close();
        assert.ok(!readFileSync(config.stateFile).includes(secret));
        const restored = new ExecutionEvents(config, options);
        const enqueue = (project_id, name = "execution.started") =>
          writeFileSync(
            join(config.inbox, randomBytes(16).toString("hex") + ".json"),
            JSON.stringify({
              name,
              project_id,
              execution_id: "e",
              timestamp: new Date().toISOString(),
            }),
          );
        enqueue("other");
        enqueue("p", "execution.completed");
        enqueue("p");
        await restored.flush();
        assert.equal(sent.length, 1);
        assert.deepEqual(sent[0].data, {
          execution_id: "e",
          project_id: "p",
          chip_id: "chip",
          flow_name: "full",
        });
        // Terminal events remain distinct even for an execution that ends within one scan.
        sent.length = 0;
        enqueue("p", "execution.started");
        enqueue("p", "execution.failed");
        await restored.flush();
        assert.deepEqual(sent.map((e) => e.name).sort(), ["execution.failed", "execution.started"]);
        sent.length = 0;
        status = 503;
        enqueue("p", "execution.cancelled");
        await restored.flush();
        assert.equal(sent.length, 1);
        status = 204;
        await restored.flush(Date.now() + 3000);
        assert.equal(sent.length, 2);
        assert.deepEqual(sent[0], sent[1]);
        assert.equal(sent[0].name, "execution.cancelled");
        sent.length = 0;
        allowed = false;
        enqueue("p");
        await restored.flush();
        allowed = true;
        enqueue("p");
        await restored.flush();
        assert.equal(sent.length, 0);
      } finally {
        await client.close();
        await handler.close();
        server.closeAllConnections();
        server.close();
        rmSync(dir, { recursive: true, force: true });
      }
    },
  );
