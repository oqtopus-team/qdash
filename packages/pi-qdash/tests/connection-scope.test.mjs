import assert from "node:assert/strict";
import test from "node:test";

import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import { runInQDashConnectionScope } from "../.test-dist/lib/connection/connection-scope.js";
import { makeClient, defaultChipId } from "../.test-dist/lib/connection/qdash-client.js";
import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import { qdashWebBaseUrl, qdashWebUrl } from "../.test-dist/lib/render/links.js";
import {
  adoptContextFromToolInput,
  applyQDashContext,
  qdashContext,
  setQDashContext,
} from "../.test-dist/lib/context/qdash-context.js";
import {
  FEEDBACK_TOOL_NAMES,
  NESTED_PROPOSAL_TOOL_NAMES,
  NESTED_READ_TOOL_NAMES,
  REMOTE_FIGURE_READ_TOOL_NAMES,
  REMOTE_READ_TOOL_NAMES,
  REMOTE_REFUSED_READ_TOOL_NAMES,
  REMOTE_REFUSED_WRITE_TOOL_NAMES,
  REMOTE_WAIT_TOOL_NAMES,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
  isRemoteAllowedTool,
  isRemoteReadTool,
  remoteRefusalMessage,
  remoteToolKind,
} from "../.test-dist/lib/policy/tool-policy.js";
import { HOST_WRITE_APPROVAL_KEY } from "../.test-dist/lib/approval/write-approval.js";
import { collectQDashTools, runHeadlessQDashTool } from "../.test-dist/tools/register-tools.js";

/** A connection whose requests are answered by `answer` and recorded with their auth headers. */
function fakeConnection(token, { projectId, answer = () => [] } = {}) {
  const requests = [];
  const fetch = async (input, init = {}) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    requests.push({
      path: url.pathname,
      authorization: request.headers.get("authorization"),
      project: request.headers.get("x-project-id"),
    });
    return new Response(JSON.stringify(answer(url)), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  const config = new QDashConfig({
    baseUrl: "http://qdash.test",
    apiToken: token,
    ...(projectId ? { projectId } : {}),
  });
  return { requests, connect: async () => new QDashConnection(new QDash(config, { fetch, env: {} })) };
}

test("collectQDashTools registers every tool the policy names, once, without a pi host", () => {
  const tools = collectQDashTools();
  for (const name of [
    ...REVIEWED_WRITE_TOOL_NAMES,
    ...SESSION_GRANTED_WRITE_TOOL_NAMES,
    ...NESTED_READ_TOOL_NAMES,
    ...NESTED_PROPOSAL_TOOL_NAMES,
    ...REMOTE_FIGURE_READ_TOOL_NAMES,
    ...REMOTE_REFUSED_READ_TOOL_NAMES,
  ]) {
    assert.ok(tools.has(name), name);
  }
  for (const [name, tool] of tools) {
    assert.equal(tool.name, name);
    assert.equal(typeof tool.execute, "function");
    assert.equal(tool.parameters.type, "object", name);
  }
});

test("the remote read list holds no write, session-granted write, proposal, or refused tool", () => {
  const forbidden = new Set([
    ...REVIEWED_WRITE_TOOL_NAMES,
    ...SESSION_GRANTED_WRITE_TOOL_NAMES,
    ...NESTED_PROPOSAL_TOOL_NAMES,
    ...REMOTE_REFUSED_READ_TOOL_NAMES,
  ]);
  for (const name of REMOTE_READ_TOOL_NAMES) {
    assert.ok(!forbidden.has(name), name);
    assert.ok(isRemoteReadTool(name), name);
  }
  for (const name of forbidden) assert.equal(isRemoteReadTool(name), false, name);
  assert.equal(isRemoteReadTool("qdash_wait_execution"), false);
  assert.equal(isRemoteReadTool("qdash_not_a_tool"), false);
  assert.match(remoteRefusalMessage("qdash_run_calibration"), /writes to QDash/);
  assert.match(remoteRefusalMessage("qdash_record_agent_decision"), /writes to QDash/);
  assert.match(remoteRefusalMessage("qdash_create_calibration_plan"), /writes to QDash/);
  assert.match(remoteRefusalMessage("qdash_raw_get"), /arbitrary QDash API paths/);
  assert.match(remoteRefusalMessage("qdash_unknown"), /audited read-only tools only/);
});

test("remote tool kinds: reads and feedback by default; writes, waits, and the proposal only when enabled", () => {
  const tools = collectQDashTools();
  for (const name of tools.keys()) {
    // Without the opt-in, exactly the read set and feedback.
    const kind = isRemoteReadTool(name) ? "read" : FEEDBACK_TOOL_NAMES.includes(name) ? "feedback" : undefined;
    assert.equal(isRemoteAllowedTool(name), kind !== undefined, name);
    assert.equal(remoteToolKind(name, { enableWrites: false }), kind, name);
  }
  for (const name of FEEDBACK_TOOL_NAMES) {
    assert.ok(tools.has(name), name);
    assert.equal(isRemoteReadTool(name), false, name);
    assert.ok(!REVIEWED_WRITE_TOOL_NAMES.includes(name), name);
    for (const enableWrites of [true, false]) {
      assert.equal(remoteToolKind(name, { enableWrites }), "feedback", name);
      assert.equal(remoteToolKind(name, { enableWrites, enableFeedback: false }), undefined, name);
      assert.match(remoteRefusalMessage(name, { enableWrites, enableFeedback: false }), /turned off on this server/);
    }
  }
  const on = { enableWrites: true };
  for (const name of REMOTE_READ_TOOL_NAMES) assert.equal(remoteToolKind(name, on), "read", name);
  for (const name of REMOTE_WAIT_TOOL_NAMES) {
    assert.ok(tools.has(name), name);
    assert.equal(remoteToolKind(name, on), "wait", name);
    assert.equal(remoteToolKind(name), undefined, name);
  }
  for (const name of NESTED_PROPOSAL_TOOL_NAMES) assert.equal(remoteToolKind(name, on), "proposal", name);
  for (const name of SESSION_GRANTED_WRITE_TOOL_NAMES) {
    assert.equal(remoteToolKind(name, on), "session_granted_write", name);
  }
  for (const name of REVIEWED_WRITE_TOOL_NAMES) {
    const refused = REMOTE_REFUSED_WRITE_TOOL_NAMES.includes(name);
    assert.equal(remoteToolKind(name, on), refused ? undefined : "reviewed_write", name);
  }
  for (const name of [...REMOTE_REFUSED_READ_TOOL_NAMES, ...REMOTE_REFUSED_WRITE_TOOL_NAMES, "qdash_not_a_tool"]) {
    assert.equal(isRemoteAllowedTool(name, on), false, name);
  }
  // Every tool pi-qdash registers that a writes-enabled server offers is classified once.
  for (const name of tools.keys()) {
    if (!isRemoteAllowedTool(name, on)) continue;
    assert.ok(remoteToolKind(name, on), name);
  }
  assert.match(remoteRefusalMessage("qdash_run_calibration"), /started read-only/);
  assert.match(remoteRefusalMessage("qdash_wait_execution"), /started read-only/);
  assert.match(remoteRefusalMessage("qdash_create_forum_image_reply", on), /server's own disk/);
  assert.match(remoteRefusalMessage("qdash_config_info", on), /server's own configuration/);
  assert.match(remoteRefusalMessage("qdash_unknown", on), /audited tools only/);
});

test("runHeadlessQDashTool passes a host write approval and update callback, never by default", async () => {
  const seen = [];
  const tool = {
    name: "fake_write",
    label: "Fake",
    description: "",
    parameters: { type: "object", properties: {} },
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      seen.push({ toolCallId, onUpdate, approval: ctx[HOST_WRITE_APPROVAL_KEY], hasUI: ctx.hasUI });
      onUpdate?.({ content: [{ type: "text", text: "half" }], details: {} });
      return { content: [{ type: "text", text: "done" }], details: {} };
    },
  };
  await runHeadlessQDashTool(tool, "c1", {}, { hostName: "test" });
  const updates = [];
  const approval = { toolCallId: "c2", toolName: "fake_write" };
  await runHeadlessQDashTool(
    tool,
    "c2",
    {},
    {
      hostName: "test",
      hostWriteApproval: approval,
      onUpdate: (partial) => updates.push(partial.content[0].text),
    },
  );
  assert.equal(seen[0].approval, undefined);
  assert.equal(seen[0].onUpdate, undefined);
  assert.equal(seen[0].hasUI, false);
  assert.deepEqual(seen[1].approval, approval);
  assert.deepEqual(updates, ["half"]);
});

test("inside a scope, tools connect as the scope and never read profiles, config files, or the environment", async () => {
  const saved = process.env.QDASH_BASE_URL;
  process.env.QDASH_BASE_URL = "http://must-not-be-used.test";
  try {
    const scoped = fakeConnection("scope-token", { answer: () => ({ chips: [{ chip_id: "C1" }] }) });
    const client = await runInQDashConnectionScope(scoped, () =>
      makeClient({ profile: "lab", configPath: "/nonexistent/qdash/config.toml", useEnv: true }),
    );
    assert.equal(client.config.baseUrl, "http://qdash.test");
    const chip = await runInQDashConnectionScope(scoped, () => defaultChipId(client));
    assert.equal(chip, "C1");
    assert.deepEqual(
      scoped.requests.map((request) => request.authorization),
      ["Bearer scope-token"],
    );
  } finally {
    if (saved === undefined) delete process.env.QDASH_BASE_URL;
    else process.env.QDASH_BASE_URL = saved;
  }
});

test("each scope keeps its own QDash context; the session's context is untouched", async () => {
  setQDashContext({ chipId: "GLOBAL", profile: "lab" });
  try {
    const first = fakeConnection("a");
    const second = fakeConnection("b");
    const results = await Promise.all(
      [
        [first, "A1"],
        [second, "B1"],
      ].map(([scope, chip]) =>
        runInQDashConnectionScope(scope, async () => {
          assert.deepEqual(qdashContext(), {});
          await new Promise((resolve) => setTimeout(resolve, 5));
          assert.equal(adoptContextFromToolInput({ chipId: chip }), true);
          await new Promise((resolve) => setTimeout(resolve, 5));
          return [qdashContext().chipId, applyQDashContext({}).profile];
        }),
      ),
    );
    assert.deepEqual(results, [
      ["A1", undefined],
      ["B1", undefined],
    ]);
    assert.deepEqual(qdashContext(), { chipId: "GLOBAL", profile: "lab" });
  } finally {
    setQDashContext({});
  }
});

test("a collected read tool runs headless in a scope as the scope's caller", async () => {
  const tools = collectQDashTools();
  const scoped = fakeConnection("reader", { projectId: "p-1", answer: () => [{ chip_id: "C1", api_token: "secret" }] });
  const result = await runInQDashConnectionScope(scoped, () =>
    runHeadlessQDashTool(tools.get("qdash_list_chips"), "call-1", {}, { hostName: "qdash-mcp" }),
  );
  assert.equal(result.content[0].type, "text");
  assert.match(result.content[0].text, /C1/);
  assert.doesNotMatch(result.content[0].text, /secret/);
  assert.deepEqual(
    scoped.requests.map(({ authorization, project }) => [authorization, project]),
    [["Bearer reader", "p-1"]],
  );

  const time = await runHeadlessQDashTool(tools.get("qdash_current_time"), "call-2", {}, { hostName: "qdash-mcp" });
  assert.match(time.content[0].text, /qdash-mcp/);
});

test("inside a scope, web links use the scope's webUrl and never QDASH_WEB_URL; outside, the CLI default stays", async () => {
  const saved = process.env.QDASH_WEB_URL;
  process.env.QDASH_WEB_URL = "http://env-web.test/";
  try {
    const scoped = fakeConnection("t");
    const client = await scoped.connect();
    const inside = (webUrl) =>
      runInQDashConnectionScope({ connect: scoped.connect, ...(webUrl ? { webUrl } : {}) }, () => [
        qdashWebBaseUrl(client),
        qdashWebUrl(client, "/x"),
        // An explicit environment is ignored as well.
        qdashWebBaseUrl(client, { QDASH_WEB_URL: "http://explicit-env.test" }),
      ]);
    assert.deepEqual(inside("https://qdash.example/"), [
      "https://qdash.example",
      "https://qdash.example/x",
      "https://qdash.example",
    ]);
    // Without a configured web URL the link derives from the API URL, not the environment.
    assert.deepEqual(inside(undefined), ["http://qdash.test", "http://qdash.test/x", "http://qdash.test"]);
    process.env.QDASH_WEB_URL = "http://changed-env.test";
    assert.deepEqual(inside("https://qdash.example"), [
      "https://qdash.example",
      "https://qdash.example/x",
      "https://qdash.example",
    ]);
    assert.equal(qdashWebBaseUrl(client), "http://changed-env.test");
    delete process.env.QDASH_WEB_URL;
    assert.equal(qdashWebBaseUrl(client), "http://qdash.test");
  } finally {
    if (saved === undefined) delete process.env.QDASH_WEB_URL;
    else process.env.QDASH_WEB_URL = saved;
  }
});
