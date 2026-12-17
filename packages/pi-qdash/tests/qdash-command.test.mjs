// The single `/qdash` slash command shows, switches, inspects, and clears the QDash context
// against a local HTTP server, with pi's agent and config directories isolated per test.
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import qdashExtension from "../.test-dist/qdash.js";

const SECRET = "sekrit-token-value";
const ENV_KEYS = ["XDG_CONFIG_HOME", "QDASH_BASE_URL", "QDASH_API_TOKEN", "QDASH_PROJECT_ID", "PI_CODING_AGENT_DIR"];
const USAGE = "Usage: /qdash [use <profile> [chip_id] | chip [chip_id] | config [profile] | clear]";

function isolateEnv(t, values = {}) {
  const saved = Object.fromEntries(ENV_KEYS.map((key) => [key, process.env[key]]));
  for (const key of ENV_KEYS) delete process.env[key];
  const home = mkdtempSync(join(tmpdir(), "pi-qdash-command-"));
  process.env.XDG_CONFIG_HOME = join(home, "xdg");
  process.env.PI_CODING_AGENT_DIR = join(home, "agent");
  Object.assign(process.env, values);
  t.after(() => {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    rmSync(home, { recursive: true, force: true });
  });
  const qdashDir = join(process.env.XDG_CONFIG_HOME, "qdash");
  mkdirSync(qdashDir, { recursive: true });
  return {
    toml: join(qdashDir, "config.toml"),
    contextFile: join(process.env.PI_CODING_AGENT_DIR, "qdash-context.json"),
  };
}

async function fakeQDash(t, chips) {
  const requests = [];
  const server = createServer(async (request, response) => {
    for await (const _chunk of request);
    const url = new URL(request.url, "http://localhost");
    requests.push({ key: `${request.method} ${url.pathname}`, authorization: request.headers.authorization });
    const found = url.pathname === "/chips";
    response.writeHead(found ? 200 : 404, { "content-type": "application/json" });
    response.end(
      JSON.stringify(
        found ? { chips: chips.map((chip_id) => ({ chip_id, activity_status: "active" })) } : { detail: "not found" },
      ),
    );
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  return { baseUrl: `http://127.0.0.1:${server.address().port}`, requests };
}

/** The registered commands after a session start, plus a recording UI for command calls. */
async function extension() {
  const commands = new Map();
  const handlers = new Map();
  qdashExtension({
    registerTool() {},
    registerCommand: (name, command) => commands.set(name, command),
    on: (event, handler) => handlers.set(event, handler),
    appendEntry() {},
  });
  await handlers.get("session_start")({}, { sessionManager: { getEntries: () => [] }, ui: { setStatus() {} } });
  const notes = [];
  const widgets = [];
  const statuses = [];
  const ctx = {
    ui: {
      notify: (message, level) => notes.push({ message, level }),
      setStatus: (_key, value) => statuses.push(value),
      setWidget: (_key, lines) => widgets.push(lines),
    },
  };
  const run = (args) => commands.get("qdash").handler(args, ctx);
  return { commands, run, notes, widgets, statuses };
}

const twoProfiles = (lab, other) =>
  `default_profile = "lab"\n\n[lab]\nbase_url = "${lab}"\napi_token = "${SECRET}"\n\n[other]\nbase_url = "${other}"\napi_token = "other-token"\n`;
const savedContext = (path) => JSON.parse(readFileSync(path, "utf8"));

test("only the /qdash command is registered", async (t) => {
  isolateEnv(t);
  const { commands } = await extension();
  assert.deepEqual([...commands.keys()], ["qdash"]);
});

test("/qdash with no arguments shows the context the session start selected", async (t) => {
  const paths = isolateEnv(t);
  const lab = await fakeQDash(t, ["64Qv3"]);
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, "http://127.0.0.1:1"));
  const { run, notes, widgets, statuses } = await extension();
  await run("");
  assert.deepEqual(widgets.at(-1), [
    "QDash Context",
    "profile env/default",
    "chip 64Qv3",
    "target none",
    "task none",
    "last execution none",
    "last task none",
    "agent session none",
  ]);
  assert.deepEqual(notes.at(-1), { message: "qdash env/default 64Qv3", level: "info" });
  assert.match(statuses.at(-1), /profile lab .*chip 64Qv3/);
});

test("/qdash use <profile> selects the profile and its default chip; a chip ID overrides it", async (t) => {
  const paths = isolateEnv(t);
  const lab = await fakeQDash(t, ["64Qv3"]);
  const other = await fakeQDash(t, ["8Qv1"]);
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, other.baseUrl));
  const { run, notes, statuses } = await extension();
  await run("use other");
  assert.deepEqual(notes.at(-1), { message: "QDash profile set to other, chip 8Qv1", level: "info" });
  assert.deepEqual(savedContext(paths.contextFile), { profile: "other", chipId: "8Qv1" });
  assert.match(statuses.at(-1), /profile other .*chip 8Qv1/);
  assert.deepEqual([...new Set(other.requests.map((request) => request.authorization))], ["Bearer other-token"]);
  await run("use lab 144Qv1");
  assert.deepEqual(notes.at(-1), { message: "QDash profile set to lab, chip 144Qv1", level: "info" });
  assert.deepEqual(savedContext(paths.contextFile), { profile: "lab", chipId: "144Qv1" });
});

test("/qdash use without a profile warns with its usage and keeps the context", async (t) => {
  const paths = isolateEnv(t);
  const lab = await fakeQDash(t, ["64Qv3"]);
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, "http://127.0.0.1:1"));
  const { run, notes } = await extension();
  const before = savedContext(paths.contextFile);
  await run("use");
  assert.deepEqual(notes.at(-1), { message: "Usage: /qdash use <profile> [chip_id]", level: "warning" });
  assert.deepEqual(savedContext(paths.contextFile), before);
});

test("/qdash use reports an unknown profile as an error without exposing credentials", async (t) => {
  const paths = isolateEnv(t);
  const lab = await fakeQDash(t, ["64Qv3"]);
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, "http://127.0.0.1:1"));
  const { run, notes } = await extension();
  await run("use missing");
  assert.equal(notes.at(-1).level, "error");
  assert.match(notes.at(-1).message, /^QDash profile switch failed: Config profile not found: missing/);
  assert.doesNotMatch(notes.at(-1).message, new RegExp(SECRET));
});

test("/qdash chip switches the chip on a QDASH_* connection without selecting a profile", async (t) => {
  const env = await fakeQDash(t, ["64Qv3"]);
  const paths = isolateEnv(t, { QDASH_BASE_URL: env.baseUrl, QDASH_API_TOKEN: SECRET });
  const { run, notes, statuses } = await extension();
  await run("chip Q2");
  assert.deepEqual(notes.at(-1), { message: "QDash chip set to Q2", level: "info" });
  assert.deepEqual(savedContext(paths.contextFile), { chipId: "Q2" });
  assert.match(statuses.at(-1), /profile env .*chip Q2/);
  await run("chip");
  assert.deepEqual(notes.at(-1), { message: "QDash chip set to 64Qv3", level: "info" });
  assert.deepEqual(savedContext(paths.contextFile), { chipId: "64Qv3" });
  assert.ok(env.requests.length > 0 && env.requests.every((request) => request.authorization === `Bearer ${SECRET}`));
});

test("/qdash chip reports a failed connection as an error", async (t) => {
  isolateEnv(t, { QDASH_BASE_URL: "http://127.0.0.1:1", QDASH_API_TOKEN: SECRET });
  const { run, notes } = await extension();
  await run("chip");
  assert.equal(notes.at(-1).level, "error");
  assert.match(notes.at(-1).message, /^QDash chip switch failed: /);
  assert.doesNotMatch(notes.at(-1).message, new RegExp(SECRET));
});

test("/qdash config [profile] shows non-secret profile information and the active source", async (t) => {
  const paths = isolateEnv(t);
  const lab = await fakeQDash(t, ["64Qv3"]);
  const other = await fakeQDash(t, ["8Qv1"]);
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, other.baseUrl));
  const { run, notes, widgets } = await extension();
  await run("config other");
  const shown = JSON.parse(widgets.at(-1).join("\n"));
  assert.doesNotMatch(JSON.stringify(shown), /sekrit|other-token/);
  assert.deepEqual(shown.profiles.profiles, ["lab", "other"]);
  assert.equal(shown.active.source, "profile:other");
  assert.equal(shown.active.baseUrl, other.baseUrl);
  assert.equal(shown.active.apiTokenConfigured, true);
  assert.deepEqual(notes.at(-1), { message: "QDash config shown in widget (profile:other)", level: "info" });
  await run("config missing");
  assert.equal(notes.at(-1).level, "error");
  assert.match(notes.at(-1).message, /^QDash config error: Config profile not found: missing/);
});

test("/qdash clear drops the saved context so the QDASH_* environment applies again", async (t) => {
  const env = await fakeQDash(t, ["64Qv3"]);
  const lab = await fakeQDash(t, ["8Qv1"]);
  const paths = isolateEnv(t, { QDASH_BASE_URL: env.baseUrl, QDASH_API_TOKEN: "env-token" });
  writeFileSync(paths.toml, twoProfiles(lab.baseUrl, "http://127.0.0.1:1"));
  const { run, notes, statuses, widgets } = await extension();
  await run("use lab");
  assert.match(statuses.at(-1), /profile lab /);
  await run("");
  assert.ok(widgets.at(-1).includes("profile lab"));
  await run("clear");
  assert.deepEqual(widgets.at(-1), ["QDash context cleared", "profile env/default", "chip auto-chip", "session none"]);
  assert.deepEqual(notes.at(-1), {
    message: "QDash context cleared; using the default profile or QDASH_* environment",
    level: "info",
  });
  assert.deepEqual(savedContext(paths.contextFile), {});
  assert.match(statuses.at(-1), /profile env .*chip auto/);
});

test("/qdash warns with its usage for an unknown subcommand or extra arguments", async (t) => {
  isolateEnv(t);
  const { run, notes } = await extension();
  for (const args of ["dashboard", "use lab 64Qv3 extra", "chip a b", "config a b", "clear now"]) {
    await run(args);
    assert.deepEqual(notes.at(-1), { message: USAGE, level: "warning" }, args);
  }
});
