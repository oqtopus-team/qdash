import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import { runInQDashConnectionScope } from "../.test-dist/lib/connection/connection-scope.js";
import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import { connectClient } from "../.test-dist/lib/connection/connection.js";
import { FEEDBACK_LIMITS, FEEDBACK_TIMEOUT_SECONDS, feedbackByEnv } from "../.test-dist/lib/forum/agent-feedback.js";
import { redactFeedbackText } from "../.test-dist/lib/forum/feedback-redaction.js";
import qdashExtension from "../.test-dist/qdash.js";
import { nestedCallBlock } from "../.test-dist/lib/scripts/script-policy.js";
import { collectQDashTools, runHeadlessQDashTool } from "../.test-dist/tools/register-tools.js";

const NAME = "qdash_give_feedback";
const REPORT = {
  category: "missing_capability",
  objective: "Compare two flows",
  problem: "No tool compares two saved flows.",
};
const CREATED = { post_id: "post-1", category: "missing_capability", occurrence_count: 1, status: "open" };

/** The tool against a QDash whose user chose `mode` and that answers a report with `respond(init)`. */
async function give(params, { mode = "auto", respond, options = {}, execute } = {}) {
  const sent = [];
  const fetch = async (input, init = {}) => {
    const request = new Request(input, init);
    if (request.method === "GET") return Response.json({ mode, user_mode: mode, deployment_enabled: true });
    sent.push({ method: request.method, path: new URL(request.url).pathname, body: JSON.parse(await request.text()) });
    return respond ? respond(init) : Response.json(CREATED, { status: 201 });
  };
  const config = new QDashConfig({ baseUrl: "http://qdash.test", apiToken: "opaque-call-token" });
  const run = () =>
    runInQDashConnectionScope({ connect: async () => new QDashConnection(new QDash(config, { fetch, env: {} })) }, () =>
      execute
        ? execute(collectQDashTools().get(NAME))
        : runHeadlessQDashTool(collectQDashTools().get(NAME), "call-1", params, { hostName: "test-host", ...options }),
    );
  return { sent, run };
}

test("auto sends without approval, with the host's source and no invented fields", async () => {
  const { sent, run } = await give(REPORT, {
    options: { feedbackHost: { clientName: "client/1", mcpVersion: "9.9" } },
  });
  const result = await run();
  assert.match(result.content[0].text, /^Feedback recorded: http:\/\/qdash\.test\/forum\/post-1\n/);
  assert.deepEqual(sent, [
    {
      method: "POST",
      path: "/forum/agent-feedback",
      body: {
        ...REPORT,
        related_tools: [],
        client_name: "client/1",
        mcp_version: "9.9",
        environment: "test-host",
        approved_by_user: false,
      },
    },
  ]);

  const plain = await give(REPORT);
  await plain.run();
  assert.deepEqual(plain.sent[0].body, {
    ...REPORT,
    related_tools: [],
    environment: "test-host",
    approved_by_user: false,
  });
});

test("off sends nothing, and the agent goes on without an error", async () => {
  const reasons = [];
  const feedbackHost = { onNotRecorded: (reason) => reasons.push(reason) };
  const { sent, run } = await give(REPORT, { mode: "off", options: { feedbackHost } });
  const result = await run();
  assert.match(result.content[0].text, /not recorded: feedback is turned off for this user in this project/);
  assert.match(result.content[0].text, /continue it, and do not call/);
  assert.deepEqual(reasons, ["forbidden"]);
  assert.equal(sent.length, 0);
});

test("ask reviews the redacted report in pi's own UI and sends what the user approved", async () => {
  for (const approved of [true, false]) {
    const reviews = [];
    const ui = {
      confirm: async (title, message) => {
        reviews.push([title, message]);
        return approved;
      },
    };
    const params = { ...REPORT, problem: "It logged password=hunter2 for no reason." };
    const { sent, run } = await give(params, {
      mode: "ask",
      execute: (tool) => tool.execute("call-1", params, undefined, undefined, { hasUI: true, mode: "rpc", ui }),
    });
    const text = (await run()).content[0].text;
    assert.equal(reviews.length, 1);
    assert.match(reviews[0][1], /Problem: It logged password=\[redacted\] for no reason\./);
    assert.match(reviews[0][1], /every project member can read.*Slack notification/);
    if (approved) {
      assert.match(text, /Feedback recorded/);
      assert.equal(sent[0].body.approved_by_user, true);
    } else {
      assert.match(text, /the user did not approve it/);
      assert.equal(sent.length, 0);
    }
  }
});

test("ask takes a host's approval of exactly this call, and drafts when no one can be asked", async () => {
  const approvalFor = (toolCallId) => ({ hostWriteApproval: { toolCallId, toolName: NAME } });
  const approved = await give(REPORT, { mode: "ask", options: approvalFor("call-1") });
  await approved.run();
  assert.equal(approved.sent[0].body.approved_by_user, true);

  for (const options of [{}, approvalFor("another-call")]) {
    const draft = await give({ ...REPORT, approved_by_user: true }, { mode: "ask", options });
    const result = await draft.run();
    assert.match(result.content[0].text, /Draft only, nothing was posted/);
    assert.match(result.content[0].text, /### Problem\n\nNo tool compares two saved flows\\\./);
    assert.equal(draft.sent.length, 0);
  }
});

test("credentials are redacted and the texts stay within the API's limits", async () => {
  const { sent, run } = await give({
    ...REPORT,
    objective: "password=a ".repeat(27).trim(),
    problem: "Failed with Authorization: Bearer abc.def and api_key=zzz-secret",
    suggestion: "Hide CF-Access-Client-Secret: cf-value",
  });
  await run();
  const body = sent[0].body;
  assert.doesNotMatch(JSON.stringify(body), /abc\.def|zzz-secret|cf-value|password=a/);
  assert.equal(body.objective.length, FEEDBACK_LIMITS.objective.max);
});

test("a report is redacted exactly as QDash's API redacts it", () => {
  const url = new URL("./fixtures/feedback-redaction-cases.json", import.meta.url);
  const { cases } = JSON.parse(readFileSync(url, "utf8"));
  assert.ok(cases.length > 10);
  for (const [text, expected] of cases) assert.equal(redactFeedbackText(text), expected, text);
  assert.equal(redactFeedbackText('opaque-a and "opaque-b"', ["opaque-a", "opaque-b"]), '[redacted] and "[redacted]"');
});

/** Reviews of a call run in pi's own UI, connected with `env`, and what QDash was sent. */
async function reviewInPi(params, env, mode = "ask") {
  const sent = [];
  const reviews = [];
  const fetch = async (input, init = {}) => {
    const request = new Request(input, init);
    const path = new URL(request.url).pathname;
    if (path.endsWith("/auth/login")) return Response.json({ access_token: "issued-opaque", token_type: "bearer" });
    if (request.method === "GET") return Response.json({ mode, user_mode: mode, deployment_enabled: true });
    sent.push(await request.text());
    return Response.json(CREATED, { status: 201 });
  };
  const confirm = async (_title, message) => reviews.push(message) > 0;
  const connect = () => connectClient({ useEnv: true }, { QDASH_BASE_URL: "http://qdash.test", ...env }, { fetch });
  const client = await connect();
  const result = await runInQDashConnectionScope({ connect: async () => client }, () =>
    collectQDashTools()
      .get(NAME)
      .execute("call-1", params, undefined, undefined, { hasUI: mode === "ask", mode: "rpc", ui: { confirm } }),
  );
  return { sent, reviews, text: result.content[0].text };
}

test("the connection's own credentials never reach a review, a request, or a draft", async () => {
  const signIn = { QDASH_USERNAME: "alice", QDASH_PASSWORD: "opaque-pass" };
  for (const [env, secrets] of [
    [{ QDASH_API_TOKEN: "opaque-token" }, ["opaque-token"]],
    [{ QDASH_API_TOKEN: "t0ken-x", QDASH_CF_ACCESS_CLIENT_SECRET: "opaque-cf" }, ["t0ken-x", "opaque-cf"]],
    // The sign-in happens within the call; the token it is issued is covered too.
    [signIn, ["opaque-pass", "issued-opaque"]],
  ]) {
    const params = { ...REPORT, problem: `The log shows ${secrets.join(" and ")} here.`, related_tools: secrets };
    const { sent, reviews, text } = await reviewInPi(params, env);
    assert.match(text, /Feedback recorded/);
    assert.equal(sent.length, 1);
    assert.match(reviews[0], /Problem: The log shows \[redacted\]/);
    for (const secret of secrets) assert.ok(!`${sent}${reviews}${text}`.includes(secret), secret);
  }
});

test("a draft carries no credential, mention, or Markdown of the agent", async () => {
  const { run, sent } = await give(
    {
      ...REPORT,
      objective: "Ping @alice\n# now",
      problem:
        '# Heading\n[x](https://evil.example) <script>a</script> `c` | @project\r\nAPI key: "my secret key" eyJhbGciOi.eyJzdWIi.c2ln',
      suggestion: "![i](https://evil.example/i.png)",
      related_tools: ["@bob"],
    },
    { mode: "ask" },
  );
  const text = (await run()).content[0].text;
  assert.equal(sent.length, 0);
  assert.doesNotMatch(text, /my secret|eyJ/);
  // QDash's mention pattern (notification_service.py), which a backslash does not stop.
  assert.doesNotMatch(text, /(?<![\w.-])@([A-Za-z0-9_.-]+)\b/);
  assert.doesNotMatch(text, /(?<!\\)[<`|[]|(?<!\\)\]\(|^# /m);
  assert.match(text, /^\\# Heading$/m);
  assert.match(text, /^Title: \\\[MCP Feedback\\\]\\\[missing\\_capability\\\] Ping \\@\u200balice \\# now$/m);
});

test("an unavailable QDash answers with advice to continue, sent once", async () => {
  for (const [name, respond] of [
    ["429", () => Response.json({ detail: "limit" }, { status: 429 })],
    ["502", () => new Response("bad gateway", { status: 502 })],
    ["network", () => Promise.reject(new TypeError("fetch failed"))],
  ]) {
    const { sent, run } = await give(REPORT, { respond });
    const result = await run();
    assert.match(result.content[0].text, /continue it, and do not call qdash_give_feedback again/, name);
    assert.deepEqual(result.details.data, { recorded: false }, name);
    assert.equal(sent.length, 1, name);
  }
});

test("a QDash that does not answer is given up on after the feedback timeout", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let called;
  const waiting = new Promise((resolve) => {
    called = resolve;
  });
  const { run } = await give(REPORT, {
    respond: (init) =>
      new Promise((_resolve, reject) => {
        init.signal.addEventListener("abort", () => reject(init.signal.reason));
        called();
      }),
  });
  const pending = run();
  await waiting;
  t.mock.timers.tick(FEEDBACK_TIMEOUT_SECONDS * 1000);
  assert.match((await pending).content[0].text, /did not confirm it/);
});

test("a report too short once trimmed is refused before QDash is asked, and counts for nothing", async () => {
  const calls = [];
  const feedbackHost = {
    limitReached: () => undefined,
    onSend: () => calls.push("send"),
    onRefused: () => calls.push("refused"),
  };
  for (const [field, value] of [
    ["objective", " \n\t      "],
    ["objective", "   abcd   "],
    ["problem", "    too short    "],
  ]) {
    const { sent, run } = await give({ ...REPORT, [field]: value }, { options: { feedbackHost } });
    await assert.rejects(run(), new RegExp(`${field} must hold at least`));
    assert.equal(sent.length, 0);
  }
  assert.deepEqual(calls, []);

  // Blank optional texts are left out rather than refused by QDash.
  const blank = await give({ ...REPORT, suggestion: "  ", related_tools: [" ", " a "] }, { options: { feedbackHost } });
  await blank.run();
  assert.equal("suggestion" in blank.sent[0].body, false);
  assert.deepEqual(blank.sent[0].body.related_tools, ["a"]);
  assert.deepEqual(calls, ["send"]);
});

test("a host hears that QDash refused a report, but not when the outcome is unknown", async () => {
  for (const [status, expected] of [
    [422, ["send", "refused"]],
    [429, ["send", "refused"]],
    [500, ["send"]],
  ]) {
    const calls = [];
    const feedbackHost = { onSend: () => calls.push("send"), onRefused: () => calls.push("refused") };
    const { run } = await give(REPORT, {
      respond: () => Response.json({ detail: "no" }, { status }),
      options: { feedbackHost },
    });
    await run().catch(() => undefined);
    assert.deepEqual(calls, expected, String(status));
  }
});

test("QDASH_MCP_FEEDBACK=0 or false leaves the tool out of pi and refuses a direct call", async (t) => {
  const saved = process.env.QDASH_MCP_FEEDBACK;
  t.after(() => {
    if (saved === undefined) delete process.env.QDASH_MCP_FEEDBACK;
    else process.env.QDASH_MCP_FEEDBACK = saved;
  });
  const registered = () => {
    const names = [];
    const pi = { registerTool: ({ name }) => names.push(name), registerCommand() {}, on() {}, getAllTools: () => [] };
    qdashExtension(pi);
    return names;
  };
  for (const value of ["0", "false", " FALSE "]) {
    process.env.QDASH_MCP_FEEDBACK = value;
    assert.equal(feedbackByEnv(process.env), false);
    assert.ok(!registered().includes(NAME), value);
    assert.ok(registered().includes("qdash_create_forum_post"), value);
    const { sent, run } = await give(REPORT);
    await assert.rejects(run(), /turned off \(QDASH_MCP_FEEDBACK\)/, value);
    assert.equal(sent.length, 0);
  }
  for (const value of ["1", "true", ""]) {
    process.env.QDASH_MCP_FEEDBACK = value;
    assert.ok(registered().includes(NAME), value);
  }
});

test("a report QDash does not allow is no error to the agent", async () => {
  const reasons = [];
  const { run } = await give(REPORT, {
    respond: () => Response.json({ detail: "forbidden" }, { status: 403 }),
    options: { feedbackHost: { onNotRecorded: ({ error }) => reasons.push(error.statusCode) } },
  });
  assert.match((await run()).content[0].text, /not recorded: QDash does not allow it/);
  assert.deepEqual(reasons, [403]);
});

test("an invalid report and a cancelled call stay errors", async () => {
  const refused = await give(REPORT, { respond: () => Response.json({ detail: "invalid" }, { status: 422 }) });
  await assert.rejects(refused.run(), /422/);

  const controller = new AbortController();
  controller.abort();
  const cancelled = await give(REPORT, { options: { signal: controller.signal } });
  await assert.rejects(cancelled.run(), /cancelled before it was sent/);
  assert.equal(cancelled.sent.length, 0);
});

test("a code mode script cannot give feedback", () => {
  assert.match(nestedCallBlock(NAME, { parent: "codemode", ownTool: true }), /cannot be called/);
});
