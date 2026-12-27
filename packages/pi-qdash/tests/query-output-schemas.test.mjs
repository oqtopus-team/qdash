import assert from "node:assert/strict";
import test from "node:test";

import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";
import { Value } from "typebox/value";

import { runInQDashConnectionScope } from "../.test-dist/lib/connection/connection-scope.js";
import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import { scriptDataOf } from "../.test-dist/lib/policy/tool-policy.js";
import {
  CHIP_LIST_SCHEMA,
  CHIP_QUBIT_PAGE_SCHEMA,
  EXECUTION_DETAIL_SCHEMA,
  EXECUTION_PAGE_SCHEMA,
  TASK_RESULT_SCHEMA,
} from "../.test-dist/lib/query/query-output-schemas.js";
import { collectQDashTools, runHeadlessQDashTool } from "../.test-dist/tools/register-tools.js";

const parameter = (value, unit = "us") => ({
  parameter_name: "t1",
  value,
  value_type: "float",
  error: 0.4,
  unit,
  description: "",
  calibrated_at: "2026-12-01T00:00:00Z",
  execution_id: "e1",
  task_id: "t1",
});

const note = { content: null, created_at: null, updated_at: null };

// Representative API answers, with every field the API models serialize (nulls included).
const ANSWERS = {
  "/chips": {
    chips: [
      {
        chip_id: "64Q",
        size: 64,
        topology_id: null,
        qubit_count: 64,
        coupling_count: 128,
        installed_at: "2026-01-01T00:00:00Z",
        activity_status: "active",
        current_cooldown_id: null,
        note,
      },
    ],
    total: 1,
  },
  "/chips/64Q/qubits": {
    qubits: [
      { qid: "6", chip_id: "64Q", status: "pending", data: { t1: parameter(31.2) }, note, metric_notes: {} },
      { qid: "7", chip_id: "64Q", status: "pending", data: {}, note, metric_notes: {} },
    ],
    total: 64,
    limit: 2,
    offset: 0,
  },
  "/executions": {
    executions: [
      {
        name: "CheckT1",
        execution_id: "20261201-001",
        status: "completed",
        message: "",
        user_id: null,
        username: "alice",
        start_at: "2026-12-01T00:00:00Z",
        end_at: "2026-12-01T00:10:00Z",
        elapsed_time: "0:10:00",
        tags: ["daily"],
        note: {},
        agent_session: null,
        calibration_session: null,
        reported_origin: null,
      },
    ],
    total: 1,
    skip: 0,
    limit: 20,
  },
  "/executions/20261201-001": {
    name: "CheckT1",
    status: "completed",
    message: "",
    flow_name: "daily",
    user_id: null,
    username: "alice",
    start_at: "2026-12-01T00:00:00Z",
    end_at: null,
    elapsed_time: null,
    task: [
      {
        user_id: null,
        username: "alice",
        task_id: "t1",
        qid: "6",
        name: "CheckT1",
        upstream_id: null,
        status: "completed",
        message: null,
        input_parameters: null,
        output_parameters: { t1: parameter(31.2) },
        output_parameter_names: ["t1"],
        run_parameters: null,
        note: null,
        figure_path: null,
        json_figure_path: null,
        raw_data_path: null,
        start_at: "2026-12-01T00:00:00Z",
        end_at: null,
        elapsed_time: null,
        task_type: "qubit",
        invocation: null,
        warnings: [],
        reanalyzable: false,
        default_view: true,
      },
    ],
    note: {},
    tags: [],
    chip_id: "64Q",
    run_progress: {
      name: "daily",
      flow_run_id: "f",
      root_execution_id: "20261201-001",
      status: "running",
      steps: [{ step_id: "s1", status: "completed" }],
    },
    agent_session: null,
    calibration_session: null,
    reported_origin: null,
  },
  "/tasks/t1/result": {
    task_id: "t1",
    task_name: "CheckT1",
    qid: "6",
    chip_id: "64Q",
    status: "completed",
    execution_id: "20261201-001",
    flow_name: "daily",
    user_id: null,
    username: "alice",
    figure_path: ["a/t1.png"],
    json_figure_path: [],
    raw_data_path: [],
    input_parameters: { shots: { value: 1024 } },
    output_parameters: { t1: parameter(31.2), stale: null },
    output_parameter_names: ["t1"],
    run_parameters: {},
    invocation: null,
    note: {},
    tags: [],
    message: "",
    stack_trace: "",
    warnings: [],
    source_task_id: null,
    re_executions: [],
    reanalyzable: false,
    start_at: "2026-12-01T00:00:00Z",
    end_at: "2026-12-01T00:01:00Z",
    elapsed_time: "0:01:00",
  },
};

function answeringConnection() {
  const paths = [];
  const fetch = async (input, init = {}) => {
    const path = new URL(new Request(input, init).url).pathname;
    paths.push(path);
    const body = ANSWERS[path];
    return new Response(JSON.stringify(body ?? { detail: `no ${path}` }), {
      status: body ? 200 : 404,
      headers: { "Content-Type": "application/json" },
    });
  };
  const qdash = new QDash(new QDashConfig({ baseUrl: "http://qdash.test", apiToken: "t" }), { fetch, env: {} });
  return { paths, connection: new QDashConnection(qdash) };
}

const CASES = [
  ["qdash_list_chips", {}, CHIP_LIST_SCHEMA],
  ["qdash_list_chip_qubits", { chipId: "64Q", limit: 2 }, CHIP_QUBIT_PAGE_SCHEMA],
  ["qdash_list_executions", { chipId: "64Q" }, EXECUTION_PAGE_SCHEMA],
  ["qdash_get_execution", { executionId: "20261201-001" }, EXECUTION_DETAIL_SCHEMA],
  ["qdash_get_task_result", { taskId: "t1" }, TASK_RESULT_SCHEMA],
];

test("the core read tools declare an output schema their redacted data matches", async () => {
  const tools = collectQDashTools();
  for (const [name, params, schema] of CASES) {
    const tool = tools.get(name);
    assert.equal(tool.outputSchema, schema, name);
    const { connection } = answeringConnection();
    const result = await runInQDashConnectionScope({ connect: async () => connection }, () =>
      runHeadlessQDashTool(tool, "c", params, { hostName: "test" }),
    );
    const data = scriptDataOf(result);
    assert.ok(
      Value.Check(schema, data),
      `${name}: ${[...Value.Errors(schema, data)].map((e) => `${e.instancePath} ${e.message}`).join("; ")}`,
    );
  }
});

test("the declared schemas describe the documented shapes, not any object", () => {
  // Arrays where the API answers an object, or an object missing its rows, do not match.
  assert.equal(Value.Check(CHIP_LIST_SCHEMA, [{ chip_id: "64Q" }]), false);
  assert.equal(Value.Check(CHIP_QUBIT_PAGE_SCHEMA, { qubits: [{ qid: 6 }], total: 1, limit: 1, offset: 0 }), false);
  assert.equal(Value.Check(EXECUTION_PAGE_SCHEMA, { total: 0 }), false);
  assert.equal(Value.Check(EXECUTION_DETAIL_SCHEMA, { name: "x", status: "completed" }), false);
  assert.equal(Value.Check(TASK_RESULT_SCHEMA, { ...ANSWERS["/tasks/t1/result"], output_parameters: [] }), false);
});
