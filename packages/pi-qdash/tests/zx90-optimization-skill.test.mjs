import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";

import { QDashTimeoutError } from "@oqtopus-team/qdash-sdk";

import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";

import { REVIEWED_WRITE_TOOL_NAMES, SESSION_GRANTED_WRITE_TOOL_NAMES } from "../.test-dist/lib/policy/tool-policy.js";
import { WAIT_EXECUTION } from "../.test-dist/lib/session/waits.js";

// The ZX90 search skill's model-visible contracts for a long, active-session loop. The first
// tests pin the skill's statements about the tools to the code; the last ones pin how the skill
// handles realistic situations (a long wait, a stop while hardware runs, an exhausted budget, a
// bound it cannot verify, an approval it already holds). None of this shows that a model follows
// the skill, and nothing here judges a scientific choice. The qubex facts are pinned in
// tests/qdash/workflow/test_zx90_skill_example.py.
const RAW = readFileSync(new URL("../skills/qdash-zx90-optimization/SKILL.md", import.meta.url), "utf8");
const SKILL = RAW.replace(/\s+/g, " ");

function registeredToolNames() {
  const dir = new URL("../extensions/", import.meta.url);
  const files = ["qdash.ts", ...readdirSync(new URL("tools/", dir)).map((name) => `tools/${name}`)];
  const names = new Set();
  for (const file of files) {
    const source = readFileSync(new URL(file, dir), "utf8");
    for (const [, name] of source.matchAll(/name: "(qdash_[a-z0-9_]+)"/g)) names.add(name);
  }
  return names;
}

/** A client whose getExecution returns `responses` in order (the last repeats) and has no write method. */
function readOnlyClient(responses) {
  const client = Object.create(QDashConnection.prototype);
  const queue = [...responses];
  const calls = [];
  client.getExecution = async (id) => {
    calls.push(id);
    return queue.length > 1 ? queue.shift() : queue[0];
  };
  for (const write of ["cancelExecution", "runCalibration", "executeFlow"]) {
    client[write] = () => assert.fail(`waiting called ${write}`);
  }
  Object.defineProperty(client, "config", { value: { baseUrl: "https://qdash.example/api" } });
  return { client, calls };
}

test("each experiment needs the host's approval, and the skill does not offer approval in prose", () => {
  assert.ok(REVIEWED_WRITE_TOOL_NAMES.includes("qdash_run_calibration"));
  assert.ok(!SESSION_GRANTED_WRITE_TOOL_NAMES.includes("qdash_run_calibration"));
  assert.match(SKILL, /Each `qdash_run_calibration` is a reviewed write\./);
  assert.match(
    SKILL,
    /The approved scope does not replace that approval; it means you call the tool directly with the exact spec instead of asking again in prose\. A declined approval is a stop\./,
  );
});

test("no tool cancels an execution, so the skill separates stopping the agent from cancelling hardware", () => {
  const names = registeredToolNames();
  assert.ok(
    names.has("qdash_run_calibration") && names.has("qdash_wait_execution"),
    "the scan found the registrations",
  );
  for (const name of [...names, ...REVIEWED_WRITE_TOOL_NAMES, ...SESSION_GRANTED_WRITE_TOOL_NAMES]) {
    assert.doesNotMatch(name, /cancel|abort|stop/, name);
  }
  assert.match(SKILL, /You have no cancel tool\./);
  assert.match(SKILL, /a running execution keeps measuring and writing on the hardware/);
  assert.match(SKILL, /Never claim it was cancelled until `qdash_get_execution` shows `cancelled`/);
});

test("the status cadence matches the wait tool: a bounded, read-only slice over the whole run", async () => {
  // The skill's default cadence is the tool's default timeout.
  assert.match(SKILL, /the status cadence for long waits \(default 10 minutes\)/);
  assert.equal(WAIT_EXECUTION.timing({ executionId: "e" }).timeoutSeconds, 600);
  assert.deepEqual(WAIT_EXECUTION.timing({ executionId: "e", timeoutSeconds: 600, pollIntervalSeconds: 15 }), {
    timeoutSeconds: 600,
    pollIntervalSeconds: 15,
  });
  // A step's own execution completes long before its run: the wait keeps going.
  const running = { execution_id: "e", status: "completed", run_progress: { status: "running" } };
  const done = { execution_id: "e", status: "completed", run_progress: { status: "completed" } };
  const { client, calls } = readOnlyClient([running, done]);
  assert.equal(await WAIT_EXECUTION.check(client, { executionId: "e" }), undefined);
  assert.equal(await WAIT_EXECUTION.check(client, { executionId: "e" }), done);
  assert.deepEqual(calls, ["e", "e"]);
  // A slice that runs out is a timeout error about the wait, not a failed execution.
  const timeout = WAIT_EXECUTION.timeoutError({ executionId: "e" }, { timeoutSeconds: 600, pollIntervalSeconds: 15 });
  assert.ok(timeout instanceof QDashTimeoutError);
  assert.match(timeout.message, /did not reach a terminal state within 600 seconds/);
  assert.match(SKILL, /A waiting tool blocks the chat until it returns, so wait in slices/);
  assert.match(
    SKILL,
    /A timeout means "not finished yet", not a failure: read `qdash_get_execution`, post a short status/,
  );
});

test("the skill describes only ordinary calibration runs and no background optimizer", () => {
  assert.doesNotMatch(RAW, /zx90_optimization|zx90-simulate|calibration guard/i);
  assert.match(
    SKILL,
    /A QDash optimizer, flow, or scheduler that runs this search; anything that acts after your turn ends or the runtime stops/,
  );
  assert.match(SKILL, /Nothing runs between turns or after the runtime or CLI stops\./);
});

test("a continued loop ends only for a stated reason, never for an arbitrary count or a self-extended scope", () => {
  assert.match(
    SKILL,
    /Do not end the search after an arbitrary number of experiments or ask whether to go on while the scope allows another run\./,
  );
  assert.match(SKILL, /never extend the bounds or the budget yourself/);
  assert.match(SKILL, /running out of budget and stopping is the intended end, not a failure/);
  assert.match(SKILL, /the budget minus the reserve cannot pay for the next experiment/);
  assert.match(
    SKILL,
    /Before each run, post: the experiment number, the key and its change \(from, to\), the evidence that motivates it/,
  );
  assert.match(SKILL, /Post the\s+measured evidence, the decision, and the incumbent's values/);
  assert.match(SKILL, /never state the\s+current stored state as known/);
});

test("a stop while hardware runs, and a resume, never re-dispatch an uncertain experiment", () => {
  assert.match(SKILL, /dispatch nothing new\. Stopping a turn ends its wait at once and changes nothing in QDash/);
  assert.match(SKILL, /never re-dispatch an experiment whose completion is uncertain/);
  assert.match(SKILL, /failed and cancelled runs included/);
});

test("an unverifiable amplitude bound stops the run before dispatch, not after", () => {
  // CreateZX90 inherits the CheckCR bounds; the qubex side is pinned in test_zx90_skill_example.py.
  assert.doesNotMatch(SKILL, /does not inherit the CheckCR cap|QDash enforces no user bound/);
  assert.match(SKILL, /CreateZX90 inherits the CheckCR bounds/);
  assert.match(
    SKILL,
    /Dispatch only when you can show from the scope record, before the run, that the CheckCR drive stays within B/,
  );
  assert.match(
    SKILL,
    /If the check fails, do not dispatch: say which bound is missing and what evidence would establish it\./,
  );
  assert.match(SKILL, /A post-run check alone is not enough\./);
});

test("a rejected fit fails the task, but an accepted run is never a sandbox", () => {
  assert.match(SKILL, /qubex stores `cr_amplitude = 1\.0`; QDash rejects that, the task fails/);
  assert.match(SKILL, /which is this step's CheckCR result, not the incumbent/);
  assert.match(
    SKILL,
    /`update_calibration_parameters: false` is not a sandbox: an accepted result still updates and saves the qubex calibration note/,
  );
});

test("the final state is never claimed from request order or a completed execution", () => {
  assert.match(SKILL, /do not rerun it afterwards to "restore" it, since rerunning recalibrates/);
  assert.match(SKILL, /the session's latest requested run \(`latest_requested_run`\)/);
  assert.match(SKILL, /QDash records no\s+authoritative hardware write/);
  assert.match(SKILL, /Never report the current or last\s+written pair state as known/);
  assert.doesNotMatch(SKILL, /last_hardware_write|actual last stored pair state/);
  assert.match(SKILL, /Repeated, uncorrected comparisons carry no significance claim\./);
});

test("the search keeps its history in one calibration session's audit, recorded before each run", () => {
  const names = registeredToolNames();
  for (const tool of [
    "qdash_create_calibration_session",
    "qdash_record_calibration_decision",
    "qdash_get_calibration_session_audit",
    "qdash_get_calibration_session",
  ]) {
    assert.ok(names.has(tool), tool);
    assert.match(SKILL, new RegExp(`\`${tool}\``));
  }
  // Recording appends history only; every run stays a reviewed write.
  assert.ok(SESSION_GRANTED_WRITE_TOOL_NAMES.includes("qdash_record_calibration_decision"));
  assert.ok(REVIEWED_WRITE_TOOL_NAMES.includes("qdash_create_calibration_session"));
  assert.match(
    SKILL,
    /Use that one session for the whole search, including the final comparison; never start a second one for the same search\./,
  );
  assert.match(SKILL, /Record the experiment before dispatching it/);
  assert.match(SKILL, /call `qdash_run_calibration` with `calibrationSessionId` and the returned `decisionId`/);
  assert.match(SKILL, /When the user declines a run's approval or QDash refuses it, record a decision that says so/);
  assert.match(SKILL, /Closing the session records no conclusion; never let a status stand in for one\./);
  assert.match(SKILL, /rebuild the state from QDash, not from memory/);
  assert.match(SKILL, /it groups coupling calibration runs and records history, and grants no run, bound, or budget/);
  assert.match(SKILL, /agent sessions on couplings \(agent sessions target qubits\)/);
});
