/** Shared by serve.test.mjs and binary.test.mjs: a fake QDash API, and `serve` as a process. */
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

export const TOKEN = "caller-token-value";

/** A QDash API under `/api` with one user and one chip; `/chips` waits for `gate` when set. */
export async function fakeQDash() {
  const state = { gate: undefined, chipRequests: 0 };
  const server = createServer(async (req, res) => {
    const json = (status, body) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(body));
    };
    if (req.headers.authorization !== `Bearer ${TOKEN}`) return json(401, { detail: "no" });
    const path = new URL(req.url, "http://qdash.test").pathname;
    if (path === "/api/auth/me") return json(200, { username: "alice" });
    if (path !== "/api/chips") return json(404, { detail: "Not Found" });
    state.chipRequests += 1;
    await state.gate;
    return json(200, {
      chips: [
        {
          chip_id: "chip-7",
          size: 64,
          activity_status: "active",
          installed_at: "2026-01-01T00:00:00Z",
        },
      ],
    });
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {
    state,
    baseUrl: `http://127.0.0.1:${server.address().port}/api`,
    async close() {
      server.closeAllConnections();
      server.close();
      await once(server, "close");
    },
  };
}

/** Start `command ...args serve` on a free port; resolves once it reports its address. */
export async function spawnServe(command, args, { env, cwd }) {
  const child = spawn(command, [...args, "serve", "--port", "0"], {
    env,
    cwd,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const exited = once(child, "exit").then(([code]) => code);
  let output = "";
  const url = await new Promise((resolve, reject) => {
    for (const stream of [child.stdout, child.stderr]) {
      stream.setEncoding("utf8").on("data", (chunk) => {
        output += chunk;
        const match = /listening on (http:\S+)/.exec(output);
        if (match) resolve(match[1]);
      });
    }
    void exited.then((code) => reject(new Error(`serve exited with ${code}: ${output}`)));
  });
  return { child, url, exited, output: () => output };
}

export async function connect(url) {
  const client = new Client({ name: "serve-test", version: "0.0.0" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${url}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}` } },
    }),
  );
  return client;
}

export const textOf = (result) =>
  result.content.map((block) => (block.type === "text" ? block.text : "")).join("\n");
