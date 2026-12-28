// Shared by command.test.mjs and binary.test.mjs: the runtime's server as a process of its own,
// with a clean environment, and a fake QDash API and chat model for it to call.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const CONFIG_DIR = fileURLToPath(new URL("../../../config/", import.meta.url));
export const SERVER = fileURLToPath(new URL("../../src/server.ts", import.meta.url));
export const USER_TOKEN = "fake-user-token";

/** The environment of a runtime that keeps everything it writes under `root`. */
export function runtimeEnv(root, extra = {}) {
  return {
    HOME: root,
    QDASH_CONFIG_DIR: CONFIG_DIR,
    AGENT_STATE_DIR: join(root, "data/agent-runtime"),
    PI_CODING_AGENT_DIR: join(root, "run/pi-agent"),
    AGENT_WORK_DIR: join(root, "run/agent-workspace"),
    AGENT_RUNTIME_TOKEN_FILE: join(root, "config/agent-runtime.token"),
    ...extra,
  };
}

const running = new Set();

/** Kill every process `spawnRuntime` started that still runs, also one that never got ready. */
export function killRuntimes() {
  for (const child of running) child.kill("SIGKILL");
}

/**
 * Start `command ...args --host 127.0.0.1 --port 0`; resolves once it reports its address, and
 * rejects with its output when it exits or is not ready after `readyMs`.
 */
export async function spawnRuntime(command, args, { env, cwd, readyMs = 45_000 }) {
  const child = spawn(command, [...args, "--host", "127.0.0.1", "--port", "0"], {
    env,
    cwd,
    stdio: ["ignore", "pipe", "pipe"],
  });
  running.add(child);
  const exited = once(child, "exit").then(([code]) => {
    running.delete(child);
    return code;
  });
  let output = "";
  let timer;
  const url = await new Promise((resolve, reject) => {
    timer = setTimeout(
      () => reject(new Error(`the runtime is not ready after ${readyMs} ms: ${output}`)),
      readyMs,
    );
    for (const stream of [child.stdout, child.stderr]) {
      stream.setEncoding("utf8").on("data", (chunk) => {
        output += chunk;
        const match = /listening on (http:\S+)/.exec(output);
        if (match) resolve(match[1]);
      });
    }
    void exited.then((code) => reject(new Error(`the runtime exited with ${code}: ${output}`)));
  }).finally(() => clearTimeout(timer));
  return { child, url, exited, output: () => output };
}

/** A loopback server with `handle(req, body, res)` called once the request's body has arrived. */
async function fakeServer(handle) {
  const server = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    handle(req, Buffer.concat(chunks).toString(), res);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    async close() {
      const closed = once(server, "close");
      server.closeAllConnections();
      server.close();
      await closed;
    },
  };
}

/** A QDash API under `/api` with one user and one chip. */
export function fakeQDash() {
  return fakeServer((req, _body, res) => {
    const json = (status, value) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(value));
    };
    if (req.headers.authorization !== `Bearer ${USER_TOKEN}`) return json(401, { detail: "no" });
    const path = new URL(req.url, "http://qdash.test").pathname;
    if (path === "/api/auth/me") return json(200, { username: "alice" });
    if (path !== "/api/chips") return json(404, { detail: "Not Found" });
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
}

/**
 * Whether a Chat Completions request asks for a compaction summary, by the QDash hook
 * (`src/chat/compaction.ts`) or pi-durable's built-in summarizer: neither offers tools.
 */
function isSummaryRequest({ messages, tools }) {
  if (tools?.length) return false;
  return messages.some(({ role, content }) => {
    const text =
      typeof content === "string"
        ? content
        : (content ?? []).map((part) => part.text ?? "").join("");
    if (role === "user") return text.startsWith("<conversation>\n");
    return (
      (role === "system" || role === "developer") &&
      text.includes("context summarization assistant")
    );
  });
}

/**
 * An OpenAI Chat Completions endpoint that answers chat requests with `turns` in order and
 * records them in `requests`. Background compaction runs beside a chat turn, so its summary
 * requests arrive at any point: they get a fixed summary, take no turn, and are recorded in
 * `summaryRequests`.
 */
export async function fakeModel(turns) {
  const requests = [];
  const summaryRequests = [];
  const server = await fakeServer((_req, body, res) => {
    const request = JSON.parse(body);
    let turn;
    if (isSummaryRequest(request)) {
      summaryRequests.push(request);
      turn = { content: "## Goal\n- Test summary." };
    } else {
      requests.push(request);
      turn = turns[requests.length - 1] ?? { content: "no more turns" };
    }
    const chunk = (delta, finish_reason = null) =>
      res.write(
        `data: ${JSON.stringify({ id: "fake", object: "chat.completion.chunk", created: 1, model: "fake", choices: [{ index: 0, delta, finish_reason }] })}\n\n`,
      );
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    if (turn.content) chunk({ role: "assistant", content: turn.content });
    (turn.tools ?? []).forEach(({ name, args }, index) =>
      chunk({
        tool_calls: [
          {
            index,
            id: `call_${index}`,
            type: "function",
            function: { name, arguments: JSON.stringify(args) },
          },
        ],
      }),
    );
    chunk({}, turn.tools ? "tool_calls" : "stop");
    res.end("data: [DONE]\n\n");
  });
  return { ...server, baseUrl: `${server.url}/v1`, requests, summaryRequests };
}
