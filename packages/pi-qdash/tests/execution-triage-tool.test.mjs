import assert from "node:assert/strict";
import test from "node:test";
import { QDash } from "@oqtopus-team/qdash-sdk";

import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import {
  buildQidTree,
  figureHandles,
  flaggedByQid,
  muxMembership,
  orderedTasks,
  recordedResonatorCandidates,
} from "../.test-dist/lib/analysis/execution-tree.js";
import {
  coveringCooldown,
  EXECUTION_TRIAGE_TOOL,
  registerExecutionTriageTool,
} from "../.test-dist/tools/execution-triage.js";
import { applyToolPolicy } from "../.test-dist/lib/scripts/script-policy.js";
import { isDeferredTool, isNestedReadTool, isReviewedWriteTool } from "../.test-dist/lib/policy/tool-policy.js";

const CHIP = "144Qv2";
const CANDIDATES = JSON.stringify([
  { qid: "44", readout_frequency: 10.1, readout_amplitude: 0.05, optimal_power: -26 },
  { qid: "45", readout_frequency: 10.2, readout_amplitude: 0.05, optimal_power: -26 },
  { qid: "46", readout_frequency: 10.3, readout_amplitude: 0.04, optimal_power: -28 },
  { qid: "47", readout_frequency: 10.4, readout_amplitude: 0.05, optimal_power: -26 },
]);

const at = (minute) => `2026-12-01T10:${String(minute).padStart(2, "0")}:00Z`;
const output = (value, unit = "GHz") => ({ value, unit });

function task(name, qid, minute, fields = {}) {
  return {
    task_id: `${name}-${qid}`,
    name,
    qid,
    status: "completed",
    start_at: at(minute),
    figure_path: [],
    json_figure_path: [],
    warnings: [],
    ...fields,
  };
}

/** Q46 of a 144Qv2 bring-up: its resonator spectroscopy passed, the mapping found no response, the rest was skipped. */
function bringUpTasks() {
  const muxQids = ["44", "45", "46", "47"];
  const frequency = { 44: 10.1, 45: 10.2, 46: 10.3, 47: 10.4 };
  return [
    task("CheckResonatorSpectroscopy", "1", 0),
    ...muxQids.map((qid) =>
      task("CheckResonatorSpectroscopy", qid, 1, {
        output_parameters: { resonator_frequency: output(frequency[qid]), optimal_power: output(-26, "dB") },
        figure_path: [`/fig/crs-${qid}.png`],
      }),
    ),
    ...muxQids.map((qid) =>
      task("CheckResonatorQubitMapping", qid, 2, {
        run_parameters: { resonator_candidates: { unit: "", value_type: "str", value: CANDIDATES } },
        figure_path: [`/fig/map-${qid}.png`],
        ...(qid === "46"
          ? { status: "failed", message: "no qubit response on any candidate for qid=46", output_parameters: {} }
          : { output_parameters: { resonator_frequency: output(frequency[qid]), readout_frequency: output(frequency[qid]) } }),
      }),
    ),
    task("CheckQubitSpectroscopy", "45", 3, {
      warnings: [{ code: "low_quality_level", message: "f01_quality_level=1 (<= 2)" }],
      output_parameters: { coarse_qubit_frequency: output(7.9) },
      figure_path: ["/fig/qs-45.png"],
    }),
    task("CheckQubitSpectroscopy", "46", 3, { status: "skipped" }),
    task("CheckRabi", "46", 4, { status: "skipped" }),
    task("CheckRabi", "47", 4),
  ];
}

const WIRING = [
  "| MUX | Control | Readout send | Readout return | Pump | Control attenuation | Readout attenuation |",
  "| --- | --- | --- | --- | --- | --- | --- |",
  "| 10 | P1,P2,P3,P4 / C1-4 | R1 / R1 | - | - | 20 dB 10 dB | 30 dB |",
  "| 11 | P5,P6,P7,P8 / C1-4 | R2 / R2 | - | - | 20 dB 10 dB（C1-3）、20 dB 20 dB（C4） | 30 dB |",
].join("\n");

function versions(parameter, qid) {
  return [
    { entity_id: `${parameter}:${qid}:e-old:t-old`, parameter_name: parameter, qid, value: 10.3, unit: "GHz", version: 3, execution_id: "e-old", task_id: "t-old", task_name: "CheckResonatorQubitMapping", project_id: "p", chip_id: CHIP, valid_from: "2026-11-20T10:00:00Z" },
    // A server without the chip filter would also return another chip's version.
    { entity_id: `${parameter}:${qid}:e-v1:t-v1`, parameter_name: parameter, qid, value: 9.9, unit: "GHz", version: 2, execution_id: "e-v1", task_id: "t-v1", project_id: "p", chip_id: "144Qv1" },
  ];
}

/** The tool over a QDash client answering GETs from fixtures; `overrides` replaces a route's body by path. */
function toolWith({ execution = { name: "bringupv3", status: "failed", chip_id: CHIP, start_at: at(0), end_at: at(9), task: bringUpTasks(), note: {} }, cooldowns, historyFails = new Set() } = {}) {
  const requests = [];
  const client = new QDashConnection(new QDash({ baseUrl: "http://qdash.test/api", apiToken: "token", readAttempts: 1 }, {
    fetch: async (input, init) => {
      const request = new Request(input, init);
      const url = new URL(request.url);
      const path = decodeURIComponent(url.pathname);
      requests.push({ method: request.method, path, query: Object.fromEntries(url.searchParams) });
      const reply = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
      if (path === "/api/executions/e-1") return reply(200, execution);
      if (path === "/api/provenance/history") {
        const parameter = url.searchParams.get("parameter_name");
        const qid = url.searchParams.get("qid");
        if (historyFails.has(parameter)) return reply(500, { detail: "boom" });
        const found = parameter === "t1" ? [] : versions(parameter, qid);
        return reply(200, { parameter_name: parameter, qid, versions: found, total_versions: found.length });
      }
      if (path.startsWith("/api/provenance/lineage/")) {
        const entityId = path.slice("/api/provenance/lineage/".length);
        const origin = { node_type: "entity", node_id: entityId, depth: 0, entity: versions("resonator_frequency", "46")[0] };
        return reply(200, {
          origin,
          max_depth: 5,
          nodes: [
            origin,
            { node_type: "activity", node_id: "act-1", depth: 1 },
            { node_type: "entity", node_id: "readout_amplitude:46:e-old:t-0", depth: 2, entity: { entity_id: "readout_amplitude:46:e-old:t-0", parameter_name: "readout_amplitude", qid: "46", value: 0.04, version: 1, execution_id: "e-old", task_id: "t-0", project_id: "p", task_name: "CheckResonatorSpectroscopy" } },
          ],
          edges: [],
        });
      }
      if (path === "/api/cooldowns") {
        return reply(200, { cooldowns: cooldowns ?? [{ cooldown_id: "cd-1", cryo_id: "mackerel", description: "", started_at: "2026-11-01T00:00:00Z", ended_at: null, chip_ids: [CHIP], wiring_info: WIRING }] });
      }
      return reply(404, { detail: "not found" });
    },
  }));
  const tools = new Map();
  registerExecutionTriageTool({ registerTool: (tool) => tools.set(tool.name, tool) }, { makeClient: async () => client });
  return { tool: tools.get(EXECUTION_TRIAGE_TOOL), requests };
}

test("a qubit without a mapping response gets its Execution Tree, unclaimed candidate, chip-scoped history, wiring and figures", async () => {
  const { tool, requests } = toolWith();
  const result = await tool.execute("call", { executionId: "e-1" });
  const data = result.details.data;

  assert.ok(requests.every((request) => request.method === "GET"));
  assert.deepEqual(data.execution, { execution_id: "e-1", chip_id: CHIP, name: "bringupv3", status: "failed", start_at: at(0), end_at: at(9), task_count: 13 });
  // Grouped by qid in the order each qid was first flagged.
  assert.deepEqual(data.flagged_qids, ["46", "45"]);

  const q46 = data.qubits[0];
  assert.equal(q46.flagged.length, 1);
  assert.equal(q46.flagged[0].name, "CheckResonatorQubitMapping");
  assert.equal(q46.flagged[0].flag, "failed");
  assert.deepEqual(q46.upstream.map((entry) => entry.name), ["CheckResonatorSpectroscopy"]);
  assert.equal(q46.upstream[0].mux_level, true);
  assert.deepEqual(q46.downstream.map((entry) => `${entry.name}=${entry.status}`), ["CheckQubitSpectroscopy=skipped", "CheckRabi=skipped"]);

  assert.equal(q46.mux.source, "mapping_resonator_candidates");
  assert.deepEqual(q46.mux.members, ["44", "45", "46", "47"]);
  assert.deepEqual(q46.mux.siblings.map((sibling) => [sibling.qid, sibling.claimed_frequency_ghz]), [["44", 10.1], ["45", 10.2], ["47", 10.4]]);
  // Siblings are compared on the tasks Q46 ran, not on later ones such as CheckRabi.
  assert.deepEqual(q46.mux.siblings[2].tasks.map((entry) => entry.name), ["CheckResonatorSpectroscopy", "CheckResonatorQubitMapping"]);
  assert.deepEqual(q46.mux.unclaimed_candidates.map((candidate) => [candidate.frequency_ghz, candidate.stored_on_qid, candidate.source]), [[10.3, "46", "mapping_run_parameter"]]);
  assert.equal(q46.mux.candidates.length, 4);

  assert.equal(q46.provenance.status, "ok");
  assert.equal(q46.provenance.chip_id, CHIP);
  const history = Object.fromEntries(q46.provenance.parameter_history.map((entry) => [entry.parameter_name, entry]));
  assert.deepEqual(Object.keys(history), ["resonator_frequency", "readout_frequency", "optimal_power", "qubit_frequency", "coarse_qubit_frequency", "t1"]);
  assert.equal(history.resonator_frequency.total_versions, 1);
  assert.equal(history.resonator_frequency.dropped_other_chip, 1);
  assert.ok(history.resonator_frequency.versions.every((version) => version.execution_id !== "e-v1"));
  assert.equal(history.t1.total_versions, 0);
  const historyRequests = requests.filter((request) => request.path === "/api/provenance/history");
  assert.ok(historyRequests.length > 0);
  assert.ok(historyRequests.every((request) => request.query.chip_id === CHIP));

  // Lineage of the newest resonator and readout frequencies; the origin itself is not an ancestor.
  assert.deepEqual(q46.provenance.lineage.map((entry) => entry.parameter_name), ["resonator_frequency", "readout_frequency"]);
  assert.deepEqual(q46.provenance.lineage[0].ancestors.map((node) => node.parameter_name), ["readout_amplitude"]);
  assert.equal(q46.provenance.lineage[0].activity_count, 1);

  assert.deepEqual(
    q46.figure_handles.map((figure) => `${figure.role}:${figure.task_id}`),
    [
      "flagged:CheckResonatorQubitMapping-46",
      "upstream_mux:CheckResonatorSpectroscopy-46",
      "sibling_mux:CheckResonatorQubitMapping-44",
      "sibling_mux:CheckResonatorQubitMapping-45",
      "sibling_mux:CheckResonatorQubitMapping-47",
    ],
  );
  assert.equal(q46.figure_handles[0].fetch_with, 'qdash_build_qcal_evidence {"taskId":"CheckResonatorQubitMapping-46"}');

  const q45 = data.qubits[1];
  assert.equal(q45.flagged[0].flag, "warning");
  assert.deepEqual(q45.flagged[0].warnings.map((warning) => warning.code), ["low_quality_level"]);

  assert.equal(data.cooldown.status, "ok");
  assert.equal(data.cooldown.cooldown_id, "cd-1");
  assert.equal(data.cooldown.wiring.status, "ok");
  const wiring = data.cooldown.wiring.entries.map((entry) => `${entry.line}:${entry.qid ?? entry.mux}:${entry.anomaly}`);
  assert.deepEqual(wiring, ["control:44:false", "control:45:false", "control:46:false", "control:47:true", "readout_send:11:false"]);

  assert.equal(data.links.execution, `http://qdash.test/execution/${CHIP}/e-1`);
  assert.match(result.content[0].text, /^Execution e-1 \(bringupv3\) on chip 144Qv2/);
  assert.match(result.content[0].text, /unclaimed resonator candidates: 10\.3000 GHz \(stored on 46\)/);
});

test("qid keeps one flagged qubit, and failed history reads are reported per parameter", async () => {
  const { tool } = toolWith({ historyFails: new Set(["optimal_power"]) });
  const data = (await tool.execute("call", { executionId: "e-1", qid: "45", historyParameters: ["optimal_power", "coarse_qubit_frequency"], historyLimit: 2 })).details.data;
  assert.deepEqual(data.flagged_qids, ["45"]);
  const [failed, ok] = data.qubits[0].provenance.parameter_history;
  assert.equal(failed.status, "failed");
  assert.match(failed.error, /500|boom/);
  assert.equal(ok.status, "ok");
  assert.deepEqual(data.qubits[0].provenance.lineage.map((entry) => entry.parameter_name), ["coarse_qubit_frequency"]);
});

test("without a chip no unscoped history or cooldown is read", async () => {
  const { tool, requests } = toolWith({ execution: { name: "x", status: "failed", task: bringUpTasks(), note: {} } });
  const data = (await tool.execute("call", { executionId: "e-1", maxQids: 1 })).details.data;
  assert.equal(data.qubits.length, 1);
  assert.deepEqual(data.qids_omitted, ["45"]);
  assert.equal(data.qubits[0].provenance.status, "not_applicable");
  assert.equal(data.cooldown.status, "not_applicable");
  assert.deepEqual(requests.map((request) => request.path), ["/api/executions/e-1"]);
});

test("includeProvenance false skips every provenance and lineage read but keeps the tree, wiring and figures", async () => {
  const { tool, requests } = toolWith();
  const result = await tool.execute("call", { executionId: "e-1", includeProvenance: false });
  const data = result.details.data;

  assert.ok(requests.every((request) => !request.path.startsWith("/api/provenance/")));
  assert.deepEqual(requests.map((request) => request.path), ["/api/executions/e-1", "/api/cooldowns"]);
  assert.deepEqual(data.flagged_qids, ["46", "45"]);
  for (const qubit of data.qubits) {
    assert.deepEqual(qubit.provenance, { status: "not_applicable", reason: "Disabled for this diagnosis (includeProvenance=false)." });
    assert.ok(qubit.figure_handles.length > 0);
  }
  assert.equal(data.cooldown.status, "ok");
  assert.match(result.content[0].text, /provenance: not applicable: Disabled for this diagnosis/);
});

test("includeProvenance true reads provenance like the default", async () => {
  const explicit = toolWith();
  const data = (await explicit.tool.execute("call", { executionId: "e-1", qid: "46", includeProvenance: true })).details.data;
  assert.equal(data.qubits[0].provenance.status, "ok");
  assert.ok(explicit.requests.some((request) => request.path === "/api/provenance/history"));
  assert.ok(explicit.requests.some((request) => request.path.startsWith("/api/provenance/lineage/")));

  const fallback = toolWith();
  const byDefault = (await fallback.tool.execute("call", { executionId: "e-1", qid: "46" })).details.data;
  assert.deepEqual(byDefault.qubits[0].provenance, data.qubits[0].provenance);
});

test("a chip without a cooldown covering the run omits cooldown and wiring with a note", async () => {
  const { tool } = toolWith({ cooldowns: [] });
  const data = (await tool.execute("call", { executionId: "e-1", qid: "46" })).details.data;
  assert.equal(data.cooldown.status, "not_configured");
  assert.match(data.cooldown.reason, /No cooldown is configured for chip 144Qv2/);

  const ended = toolWith({ cooldowns: [{ cooldown_id: "cd-0", cryo_id: "m", description: "", started_at: "2026-10-01T00:00:00Z", ended_at: "2026-10-30T00:00:00Z", chip_ids: [CHIP] }] });
  const outside = (await ended.tool.execute("call", { executionId: "e-1", qid: "46" })).details.data;
  assert.equal(outside.cooldown.status, "not_configured");
  assert.match(outside.cooldown.reason, /covers this execution's start/);

  const noWiring = toolWith({ cooldowns: [{ cooldown_id: "cd-2", cryo_id: "m", description: "", started_at: "2026-11-01T00:00:00Z", ended_at: null, chip_ids: [CHIP] }] });
  const bare = (await noWiring.tool.execute("call", { executionId: "e-1", qid: "46" })).details.data;
  assert.equal(bare.cooldown.status, "ok");
  assert.equal(bare.cooldown.wiring.status, "not_configured");
});

test("an execution without flags returns no qubits", async () => {
  const { tool } = toolWith({ execution: { name: "x", status: "completed", chip_id: CHIP, start_at: at(0), task: [task("CheckRabi", "3", 1)], note: {} } });
  const result = await tool.execute("call", { executionId: "e-1" });
  assert.deepEqual(result.details.data.qubits, []);
  assert.match(result.content[0].text, /No failed task or warning in this execution/);
});

test("without a mapping task the MUX falls back to qid // 4 and claims are not inferred", () => {
  const tasks = bringUpTasks().filter((entry) => entry.name !== "CheckResonatorQubitMapping");
  tasks.push(task("CheckResonatorQubitMapping", "9", 5, { status: "failed" }));
  const flagged = flaggedByQid(tasks).get("9");
  const tree = buildQidTree(tasks, "9", flagged);
  assert.equal(tree.mux.source, "legacy_qid_div_4");
  assert.equal(tree.mux.mux_id, 2);
  assert.deepEqual(tree.mux.members, ["8", "9", "10", "11"]);
  assert.match(tree.mux.note, /qid \/\/ 4/);

  const q46 = buildQidTree(tasks, "46", [{ ...flaggedByQid(bringUpTasks()).get("46")[0] }]);
  assert.equal(q46.mux.unclaimed_candidates, undefined);
  assert.match(q46.mux.unclaimed_note, /No CheckResonatorQubitMapping ran/);
  // Candidates still come from the members' resonator spectroscopy outputs.
  assert.deepEqual(q46.mux.candidates.map((candidate) => candidate.source), Array(4).fill("resonator_spectroscopy_output"));
});

test("recorded resonator candidates parse from text, arrays and run parameter models", () => {
  const list = [{ qid: 4, readout_frequency: 10.1, readout_amplitude: null }];
  assert.deepEqual(recordedResonatorCandidates({ run_parameters: { resonator_candidates: { value: JSON.stringify(list) } } }), [{ qid: "4", frequency: 10.1, amplitude: null, optimalPower: null }]);
  assert.equal(recordedResonatorCandidates({ run_parameters: { resonator_candidates: list } }).length, 1);
  assert.equal(recordedResonatorCandidates({ run_parameters: { resonator_candidates: { value: "not json" } } }), undefined);
  assert.equal(recordedResonatorCandidates({ run_parameters: { resonator_candidates: { value: [{ readout_frequency: 1 }] } } }), undefined);
  assert.equal(recordedResonatorCandidates({}), undefined);
  assert.equal(muxMembership([], "Q1").members.length, 1);
});

test("run order follows start time, then puts never-started tasks last in their listed order", () => {
  const ordered = orderedTasks([
    task("B", "1", 5),
    { name: "E", qid: "1", start_at: null },
    task("A", "1", 1),
    { name: "C", qid: "1" },
    task("D", "1", 1),
  ]);
  assert.deepEqual(ordered.map((entry) => entry.name), ["A", "D", "B", "E", "C"]);
});

test("skipped tasks without a start time stay downstream of the failure", () => {
  const tasks = [
    task("CheckResonatorSpectroscopy", "46", 1),
    task("CheckResonatorQubitMapping", "46", 2, { status: "failed", message: "no response" }),
    { ...task("CheckQubitSpectroscopy", "46", 0), status: "skipped", start_at: null },
    { name: "CheckRabi", task_id: "rabi-46", qid: "46", status: "skipped" },
  ];
  const tree = buildQidTree(tasks, "46", flaggedByQid(tasks).get("46"));
  assert.deepEqual(tree.upstream.map((entry) => entry.name), ["CheckResonatorSpectroscopy"]);
  assert.deepEqual(tree.downstream.map((entry) => entry.name), ["CheckQubitSpectroscopy", "CheckRabi"]);
});

test("a mapping that recorded one candidate still keeps the MUX siblings", () => {
  const single = JSON.stringify([{ qid: "44", readout_frequency: 10.1, readout_amplitude: 0.05 }]);
  const mapping = (qid, fields = {}) =>
    task("CheckResonatorQubitMapping", qid, 2, { run_parameters: { resonator_candidates: { value: single } }, figure_path: [`/fig/map-${qid}.png`], ...fields });
  const tasks = [
    ...["44", "45", "46", "47"].map((qid) => task("CheckResonatorSpectroscopy", qid, 1)),
    mapping("44", { output_parameters: { resonator_frequency: output(10.1) } }),
    mapping("46", { status: "failed", message: "no response" }),
    task("CheckRabi", "48", 3),
  ];
  const membership = muxMembership(tasks, "46");
  assert.equal(membership.source, "mapping_resonator_candidates_extended");
  assert.deepEqual(membership.members, ["44", "45", "46", "47"]);
  assert.deepEqual(membership.candidate_qids, ["44"]);
  assert.equal(membership.mux_id, 11);
  assert.match(membership.note, /candidates for 44 only; 45, 46, 47 were added/);

  const tree = buildQidTree(tasks, "46", flaggedByQid(tasks).get("46"));
  assert.deepEqual(tree.mux.siblings.map((sibling) => sibling.qid), ["44", "45", "47"]);
  assert.deepEqual(tree.mux.siblings[1].tasks.map((entry) => entry.name), ["CheckResonatorSpectroscopy"]);
  assert.deepEqual(tree.mux.unclaimed_candidates, []);
  assert.deepEqual(figureHandles(tree).map((figure) => `${figure.role}:${figure.qid}`), ["flagged:46", "sibling_mux:44"]);
});

test("candidates that cover the MUX keep the recorded membership", () => {
  const membership = muxMembership(bringUpTasks(), "46");
  assert.equal(membership.source, "mapping_resonator_candidates");
  assert.deepEqual(membership.members, ["44", "45", "46", "47"]);
  assert.equal(membership.candidate_qids, undefined);
});

test("figure handles skip tasks without figures", () => {
  const tasks = [task("CheckT1", "3", 1, { status: "failed" })];
  const tree = buildQidTree(tasks, "3", flaggedByQid(tasks).get("3"));
  assert.deepEqual(figureHandles(tree), []);
});

test("the covering cooldown is the newest one started before the run and not ended before it", () => {
  const cooldowns = [
    { cooldown_id: "old", started_at: "2026-10-01T00:00:00Z", ended_at: null },
    { cooldown_id: "new", started_at: "2026-11-01T00:00:00Z", ended_at: null },
    { cooldown_id: "future", started_at: "2026-12-05T00:00:00Z", ended_at: null },
  ];
  assert.equal(coveringCooldown(cooldowns, at(0)).cooldown_id, "new");
  assert.equal(coveringCooldown(cooldowns, null), undefined);
});

test("the tool is an audited read offered directly and callable from scripts", () => {
  assert.ok(isNestedReadTool(EXECUTION_TRIAGE_TOOL));
  assert.ok(!isDeferredTool(EXECUTION_TRIAGE_TOOL));
  assert.ok(!isReviewedWriteTool(EXECUTION_TRIAGE_TOOL));
  const { tool } = toolWith();
  const policed = applyToolPolicy(tool);
  assert.equal(policed.annotations.readOnlyHint, true);
  assert.equal(policed.annotations.destructiveHint, false);
});

test("getParameterHistory sends chip_id only when a chip is given", async () => {
  const queries = [];
  const client = new QDashConnection(new QDash({ baseUrl: "http://qdash.test/api", apiToken: "token", readAttempts: 1 }, {
    fetch: async (input, init) => {
      queries.push(Object.fromEntries(new URL(new Request(input, init).url).searchParams));
      return new Response(JSON.stringify({ parameter_name: "t1", qid: "6", versions: [], total_versions: 0 }), { status: 200, headers: { "Content-Type": "application/json" } });
    },
  }));
  await client.getParameterHistory({ parameterName: "t1", qid: "6", chipId: CHIP, limit: 3 });
  await client.getParameterHistory({ parameterName: "t1", qid: "6" });
  assert.deepEqual(queries, [{ parameter_name: "t1", qid: "6", chip_id: CHIP, limit: "3" }, { parameter_name: "t1", qid: "6" }]);
});
