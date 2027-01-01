import { QDASH_MCP_VERSION } from "../src/version.ts";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { ElicitRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import {
  createQDashMcpHandler,
  createQDashStdioServer,
  FEEDBACK_ENV,
  feedbackByEnv,
  isMcpRequestTarget,
  MAX_FEEDBACK_CALLS,
  REMOTE_TOOL_ANNOTATIONS,
  resolveLocalQDash,
  serverInstructions,
} from "../src/index.ts";

const TOOL = "qdash_give_feedback";
// No shape a generic pattern would catch: only the caller's own scrubbing knows it.
const TOKEN = "alice-opaque-value";
/** What a username/password sign-in is issued; Markdown escaping would hide it from a late scrub. */
const ISSUED = "issued_opaque-value";
const REPORT = {
  category: "bug",
  objective: "List the chips of a project",
  problem: "qdash_list_chips returned an empty list without a reason.",
  related_tools: ["qdash_list_chips"],
};

/** The feedback bodies the fake QDash received, and how it answers the next ones. */
let received = [];
let answer;
/** The user's mode, as `GET /forum/agent-feedback/policy` answers it; a number is a status. */
let mode;
let logins = 0;
let upstream;
let baseUrl;
const recorded = () => [
  201,
  {
    post_id: `post-${received.length}`,
    category: "bug",
    fingerprint: "0123456789abcdef",
    occurrence_count: 1,
    status: "open",
    created_at: "2026-01-01T00:00:00Z",
  },
];

async function fakeQDash(req, res) {
  let body = "";
  for await (const chunk of req) body += chunk;
  const json = (status, value) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  if (req.url === "/auth/login") {
    logins += 1;
    return json(200, { access_token: ISSUED, token_type: "bearer", username: "alice" });
  }
  if (![TOKEN, ISSUED].some((token) => req.headers.authorization === `Bearer ${token}`))
    return json(401, { detail: "no" });
  if (req.url === "/auth/me") return json(200, { username: "alice" });
  if (req.url === "/forum/agent-feedback/policy" && req.method === "GET") {
    if (typeof mode === "number") return json(mode, { detail: "policy unavailable" });
    return json(200, { mode, user_mode: mode, deployment_enabled: true });
  }
  if (req.url === "/chips") return json(200, { chips: [] });
  if (req.url === "/forum/agent-feedback" && req.method === "POST") {
    received.push(JSON.parse(body));
    const next = answer();
    // null: the connection drops without an answer.
    return next === null ? req.socket.destroy() : json(...next);
  }
  return json(404, { detail: "Not Found" });
}

before(async () => {
  upstream = createServer((req, res) => void fakeQDash(req, res));
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  baseUrl = `http://127.0.0.1:${upstream.address().port}`;
});

beforeEach(() => {
  received = [];
  answer = recorded;
  mode = "auto";
});

after(async () => {
  upstream.closeAllConnections();
  await new Promise((resolve) => upstream.close(resolve));
});

const textOf = (result) => result.content.map((block) => block.text ?? "").join("\n");

/**
 * A client connected in memory to a server built with `options`. It has no elicitation unless
 * `elicit` answers its forms.
 */
async function withClient(
  { elicit, ...options },
  run,
  clientInfo = { name: "test-client", version: "1.2" },
) {
  const config = new QDashConfig({ baseUrl, apiToken: TOKEN });
  const server = createQDashStdioServer(
    {
      connect: async () => new QDashConnection(new QDash(config, { env: {} })),
      secrets: new Set([TOKEN]),
      source: "test",
    },
    options,
  );
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(serverTransport);
  const client = new Client(
    clientInfo,
    elicit ? { capabilities: { elicitation: { form: {} } } } : {},
  );
  if (elicit) client.setRequestHandler(ElicitRequestSchema, async ({ params }) => elicit(params));
  await client.connect(clientTransport);
  try {
    await run(client, (args = REPORT) => client.callTool({ name: TOOL, arguments: args }));
  } finally {
    await client.close();
    await server.close();
  }
}

/** A client with elicitation, connected to the remote endpoint built with `options`. */
async function withRemote(options, run) {
  const handler = createQDashMcpHandler({ baseUrl, log: () => undefined, ...options });
  const server = createServer((req, res) => {
    if (isMcpRequestTarget(req.url)) void handler.handle(req, res);
    else res.writeHead(404).end();
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const client = new Client(
    { name: "remote-client", version: "3" },
    { capabilities: { elicitation: { form: {} } } },
  );
  client.setRequestHandler(ElicitRequestSchema, async () => ({
    action: "accept",
    content: { approve: true },
  }));
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`http://127.0.0.1:${server.address().port}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}` } },
    }),
  );
  try {
    await run(client);
  } finally {
    await client.close();
    await handler.close();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
}

const listsFeedback = async (client) =>
  (await client.listTools()).tools.some(({ name }) => name === TOOL);

test("QDASH_MCP_FEEDBACK opts out with 0 or false only", () => {
  assert.equal(FEEDBACK_ENV, "QDASH_MCP_FEEDBACK");
  for (const value of [undefined, "", "1", "true", "no", "off"]) {
    assert.equal(feedbackByEnv({ QDASH_MCP_FEEDBACK: value }), true, String(value));
  }
  for (const value of ["0", "false", " FALSE "]) {
    assert.equal(feedbackByEnv({ QDASH_MCP_FEEDBACK: value }), false, value);
  }
});

for (const enableWrites of [true, false]) {
  const serverMode = enableWrites ? "with writes" : "read-only";
  test(`${serverMode}: auto posts without an approval, for a client without elicitation`, async () => {
    await withClient({ enableWrites }, async (client, give) => {
      const { tools } = await client.listTools();
      const { title: _title, ...hints } = tools.find(({ name }) => name === TOOL).annotations;
      assert.deepEqual(hints, REMOTE_TOOL_ANNOTATIONS.feedback);
      assert.deepEqual(hints, {
        readOnlyHint: false,
        destructiveHint: false,
        idempotentHint: false,
        openWorldHint: false,
      });
      const instructions = client.getInstructions();
      assert.match(instructions, /Only consider feedback if qdash_give_feedback is listed/);
      assert.match(instructions, /finish the task first/);
      assert.match(instructions, /at most once per session.*project Forum, edit it, or skip it/);
      assert.match(instructions, /explicit consent to the final draft, even in auto mode/);
      assert.match(instructions, /measurement data even from drafts/);
      assert.match(instructions, /report it once with qdash_give_feedback if it is offered/);
      const result = await give();
      assert.notEqual(result.isError, true, textOf(result));
      assert.match(textOf(result), /Feedback recorded: .*\/forum\/post-1/);
      assert.deepEqual(received, [
        {
          ...REPORT,
          client_name: "test-client/1.2",
          mcp_version: QDASH_MCP_VERSION,
          environment: "qdash-mcp",
          approved_by_user: false,
        },
      ]);
    });
  });

  test(`${serverMode}: off hides feedback and refuses a direct call`, async () => {
    mode = "off";
    await withClient({ enableWrites }, async (client, give) => {
      assert.equal(await listsFeedback(client), false);
      const refused = await give();
      assert.notEqual(refused.isError, true);
      assert.match(textOf(refused), /not recorded: feedback is turned off for this user in this/);
      assert.match(textOf(refused), /continue it, and do not call/);
      assert.equal(received.length, 0);
      // The mode is read again for each listing.
      mode = "ask";
      assert.equal(await listsFeedback(client), true);
    });
  });

  test(`${serverMode}: ask shows the redacted report and posts it once approved`, async () => {
    mode = "ask";
    const asked = [];
    const elicit = (params) => {
      asked.push(params.message);
      return { action: "accept", content: { approve: true } };
    };
    await withClient({ enableWrites, elicit }, async (client, give) => {
      assert.equal(await listsFeedback(client), true);
      const result = await give({
        ...REPORT,
        problem: `It printed password=hunter2 and ${TOKEN}.`,
        suggestion: "Say why the list is empty.",
        // Not an argument of the tool: a model cannot approve its own report.
        approved_by_user: false,
      });
      assert.match(textOf(result), /Feedback recorded/);
      assert.equal(asked.length, 1);
      for (const shown of [
        "Title: [MCP Feedback][bug] List the chips of a project",
        "Category: bug",
        "Objective: List the chips of a project",
        "Problem: It printed password=[redacted] and [redacted].",
        "Suggestion: Say why the list is empty.",
        "Related tools: qdash_list_chips",
        "test-client/1.2",
        "every project member can read",
        "Slack notification",
      ]) {
        assert.ok(asked[0].includes(shown), `${shown}\n---\n${asked[0]}`);
      }
      assert.equal(received.length, 1);
      assert.equal(received[0].approved_by_user, true);
      assert.equal(received[0].problem, "It printed password=[redacted] and [redacted].");
    });
  });

  test(`${serverMode}: ask without elicitation returns a draft and posts nothing`, async () => {
    mode = "ask";
    await withClient({ enableWrites }, async (client, give) => {
      assert.equal(await listsFeedback(client), true);
      const result = await give({
        ...REPORT,
        problem: `It printed api_key=abcdef and ${TOKEN}.`,
        approved_by_user: true,
      });
      assert.notEqual(result.isError, true, textOf(result));
      assert.match(textOf(result), /Draft only, nothing was posted/);
      assert.match(textOf(result), /Title: \\\[MCP Feedback\\\]\\\[bug\\\] List the chips/);
      const problem = "It printed api\\_key\\=\\[redacted\\] and \\[redacted\\]\\.";
      assert.ok(textOf(result).includes(`### Problem\n\n${problem}`), textOf(result));
      assert.match(textOf(result), /Auto-post in Settings → Agent Integration/);
      assert.equal(received.length, 0);
    });
  });

  test(`${serverMode}: turned off by the deployment, feedback is not listed, mentioned, or run`, async () => {
    await withClient({ enableWrites, enableFeedback: false }, async (client, give) => {
      const { tools } = await client.listTools();
      assert.ok(!tools.some(({ name }) => name === TOOL));
      const overview = client.getInstructions().split("\n\n")[0];
      assert.doesNotMatch(overview, /qdash_give_feedback|one-sentence draft/);
      const refused = await give();
      assert.equal(refused.isError, true);
      assert.match(textOf(refused), /turned off on this server/);
      assert.equal(received.length, 0);
    });
  });
}

test("a declined, unchecked, or failed approval posts nothing and is no error", async () => {
  mode = "ask";
  for (const [name, elicit] of [
    ["decline", () => ({ action: "decline" })],
    ["cancel", () => ({ action: "cancel" })],
    ["unchecked", () => ({ action: "accept", content: { approve: false } })],
    ["failed", () => Promise.reject(new Error("no form"))],
  ]) {
    await withClient({ elicit }, async (_client, give) => {
      const result = await give();
      assert.notEqual(result.isError, true, name);
      assert.match(textOf(result), /not recorded: the user did not approve it/, name);
      assert.match(textOf(result), /continue it, and do not call/, name);
      assert.equal(received.length, 0, name);
    });
  }
});

test("only sent reports use up the session's limit, and no one is asked past it", async () => {
  mode = "ask";
  let approve = false;
  let asked = 0;
  const elicit = () => {
    asked += 1;
    return { action: "accept", content: { approve } };
  };
  await withClient({ elicit }, async (_client, give) => {
    for (let call = 0; call < 4; call += 1) await give();
    assert.equal(received.length, 0);
    approve = true;
    for (let call = 0; call < 3; call += 1) assert.match(textOf(await give()), /recorded: http/);
    assert.equal(asked, 7);
    assert.match(textOf(await give()), /already sent 3 reports/);
    assert.equal(asked, 7);
    assert.equal(received.length, 3);
  });
});

test("an unavailable policy keeps the listing and posts nothing", async () => {
  mode = 503;
  await withClient({}, async (client, give) => {
    assert.equal(await listsFeedback(client), true);
    const result = await give();
    assert.notEqual(result.isError, true, textOf(result));
    assert.match(textOf(result), /did not confirm it/);
    assert.equal(received.length, 0);
  });
  mode = 404;
  await withClient({}, async (client) => assert.equal(await listsFeedback(client), true));
});

test("the instructions name feedback exactly when it is offered", () => {
  assert.match(serverInstructions([]), /qdash_give_feedback/);
  assert.doesNotMatch(serverInstructions([], { enableFeedback: false }), /qdash_give_feedback/);
  assert.match(
    serverInstructions([], { enableWrites: false, enableFeedback: false }),
    /Every tool only reads/,
  );
});

test("a client without a version is named alone", async () => {
  await withClient(
    {},
    async (_client, give) => {
      await give();
      assert.equal(received[0].client_name, "bare");
    },
    { name: "bare", version: "" },
  );
});

test("the caller's secrets and credentials in the text never reach QDash", async () => {
  await withClient(
    {},
    async (_client, give) => {
      const result = await give({
        category: "documentation",
        objective: `Connect with ${TOKEN} here`,
        problem: `Sent ${TOKEN} and Authorization: Bearer other-token-123 to the endpoint.`,
        suggestion: `Do not print ${TOKEN}`,
        related_tools: [TOKEN],
      });
      assert.notEqual(result.isError, true, textOf(result));
      const sent = JSON.stringify(received[0]);
      assert.ok(!sent.includes(TOKEN), sent);
      assert.ok(!sent.includes("other-token-123"), sent);
      assert.equal(received[0].objective, "Connect with [redacted] here");
      assert.deepEqual(received[0].related_tools, ["[redacted]"]);
    },
    { name: `client ${TOKEN}`, version: "1" },
  );
});

for (const [userMode, name] of [
  ["ask", "a draft"],
  ["auto", "a sent report"],
]) {
  test(`the token a sign-in issues within the first call never reaches ${name}`, async () => {
    mode = userMode;
    logins = 0;
    const env = {
      QDASH_BASE_URL: baseUrl,
      QDASH_USERNAME: "alice",
      QDASH_PASSWORD: "opaque-password",
    };
    const server = createQDashStdioServer(await resolveLocalQDash({ useEnv: true }, env));
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    await server.connect(serverTransport);
    const client = new Client({ name: "first-call", version: "1" });
    await client.connect(clientTransport);
    try {
      assert.equal(logins, 0);
      // No tools/list before it: this call is what signs in.
      const result = await client.callTool({
        name: TOOL,
        arguments: { ...REPORT, problem: `The log shows ${ISSUED} in clear text.` },
      });
      assert.equal(logins, 1);
      assert.notEqual(result.isError, true, textOf(result));
      if (userMode === "ask") {
        assert.match(textOf(result), /Draft only/);
        assert.match(textOf(result), /The log shows \\\[redacted\\\] in clear text/);
        assert.doesNotMatch(textOf(result), /issued\\?_opaque/);
        assert.equal(received.length, 0);
      } else {
        assert.equal(received.length, 1);
        assert.equal(received[0].problem, "The log shows [redacted] in clear text.");
        assert.ok(!JSON.stringify(received[0]).includes(ISSUED));
      }
    } finally {
      await client.close();
      await server.close();
    }
  });
}

test("invalid arguments are an error that sends nothing and uses up no report", async () => {
  await withClient({}, async (_client, give) => {
    for (const args of [
      { ...REPORT, category: "praise" },
      { ...REPORT, problem: "short" },
    ]) {
      const result = await give(args);
      assert.equal(result.isError, true);
      assert.match(textOf(result), /Invalid arguments/);
    }
    assert.equal(received.length, 0);
    for (let call = 0; call < MAX_FEEDBACK_CALLS; call += 1) await give();
    assert.equal(received.length, MAX_FEEDBACK_CALLS);
  });
});

test("whitespace-only and refused reports use up no report", async () => {
  await withClient({}, async (_client, give) => {
    for (let call = 0; call < 3; call += 1) {
      const result = await give({ ...REPORT, objective: "          " });
      assert.equal(result.isError, true);
      assert.match(textOf(result), /objective must hold at least 5 characters/);
    }
    assert.equal(received.length, 0);
    answer = () => [422, { detail: "refused" }];
    for (let call = 0; call < 3; call += 1) assert.equal((await give()).isError, true);
    answer = recorded;
    for (let call = 0; call < 3; call += 1) assert.match(textOf(await give()), /recorded: http/);
    assert.match(textOf(await give()), /already sent 3 reports/);
  });
});

test("the fourth report of a server instance is not sent and is no error", async () => {
  await withClient({}, async (client, give) => {
    for (let call = 1; call <= 3; call += 1) assert.match(textOf(await give()), /recorded/);
    const fourth = await give();
    assert.notEqual(fourth.isError, true);
    assert.match(textOf(fourth), /not recorded: this session already sent 3 reports/);
    assert.match(textOf(fourth), /continue it, and do not call qdash_give_feedback again/);
    assert.equal(received.length, 3);
    const chips = await client.callTool({ name: "qdash_list_chips", arguments: {} });
    assert.notEqual(chips.isError, true, textOf(chips));
  });
  // Another instance starts its own count.
  await withClient({}, async (_client, give) => {
    assert.match(textOf(await give()), /Feedback recorded/);
  });
});

test("a rate limit, a server error, and a dropped connection leave the session working", async () => {
  for (const [name, reply, reason] of [
    ["429", () => [429, { detail: "limit" }], /feedback limit is reached/],
    ["500", () => [500, { detail: `rejected ${TOKEN}` }], /did not confirm/],
    ["503", () => [503, "down"], /did not confirm/],
    ["dropped", () => null, /did not confirm/],
  ]) {
    received = [];
    answer = reply;
    await withClient({}, async (client, give) => {
      const result = await give();
      assert.notEqual(result.isError, true, name);
      assert.match(textOf(result), reason, name);
      assert.match(textOf(result), /do not call qdash_give_feedback again/, name);
      assert.ok(!textOf(result).includes(TOKEN), name);
      assert.equal(received.length, 1, `${name}: sent once, never retried`);
      const chips = await client.callTool({ name: "qdash_list_chips", arguments: {} });
      assert.notEqual(chips.isError, true, name);
    });
  }
});

test("a report QDash does not allow is no error and uses up no report", async () => {
  answer = () => [403, { detail: "Insufficient permissions" }];
  await withClient({}, async (_client, give) => {
    for (let call = 0; call < 4; call += 1) {
      const result = await give();
      assert.notEqual(result.isError, true);
      assert.match(textOf(result), /not recorded: QDash does not allow it for this user/);
    }
    assert.equal(received.length, 4);
  });
});

test("a refusal the caller can act on stays an error", async () => {
  answer = () => [422, { detail: "Invalid report" }];
  await withClient({}, async (_client, give) => {
    const result = await give();
    assert.equal(result.isError, true);
    assert.match(textOf(result), /422/);
  });
});

test("the stateless read-only endpoint cannot ask, so ask drafts there", async () => {
  mode = "ask";
  await withRemote({ enableWrites: false }, async (client) => {
    const result = await client.callTool({ name: TOOL, arguments: REPORT });
    assert.notEqual(result.isError, true, textOf(result));
    assert.match(textOf(result), /Draft only, nothing was posted/);
    assert.equal(received.length, 0);
  });
});

test("the remote endpoint counts reports per session and, read-only, leaves it to QDash", async () => {
  for (const [enableWrites, expected] of [
    [true, 3],
    [false, 4],
  ]) {
    received = [];
    await withRemote({ enableWrites }, async (client) => {
      for (let call = 0; call < 4; call += 1) {
        const result = await client.callTool({ name: TOOL, arguments: REPORT });
        assert.notEqual(result.isError, true, textOf(result));
      }
    });
    assert.equal(received.length, expected);
    // A stateless instance never saw the client's initialize request.
    assert.equal(received[0].client_name, enableWrites ? "remote-client/3" : undefined);
  }
});
