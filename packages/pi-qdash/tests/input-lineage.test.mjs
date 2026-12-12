import assert from "node:assert/strict";
import test from "node:test";

import { summarizeInputLineage } from "../.test-dist/lib/analysis/input-lineage.js";

const entity = (id, depth, fields = {}) => ({
  node_type: "entity",
  node_id: id,
  depth,
  entity: {
    entity_id: id,
    parameter_name: id,
    value: depth,
    version: 1,
    execution_id: "e-1",
    task_id: `t-${id}`,
    project_id: "",
    ...fields,
  },
});

test("inputs are ordered by depth, bounded, and nodes without a chip are kept", () => {
  const lineage = {
    origin: { node_type: "activity", node_id: "e-1:t-0", depth: 0 },
    nodes: [entity("c", 3), entity("a", 1), entity("b", 1, { chip_id: "" }), entity("d", 5, { execution_id: "e-0" })],
    edges: [],
    max_depth: 6,
  };
  const result = summarizeInputLineage(lineage, { chipId: "chip", executionId: "e-1", maxInputs: 3 });
  assert.deepEqual(
    result.inputs.map((input) => [input.parameter_name, input.depth, input.same_execution]),
    [
      ["a", 1, true],
      ["b", 1, true],
      ["c", 3, true],
    ],
  );
  assert.equal(result.inputs_omitted, 1);
  assert.equal(result.dropped_other_chip, undefined);
  assert.ok(result.inputs.every((input) => input.producer_status === undefined));
});

test("the producer status follows the generatedBy edge, falling back to the execution:task activity id", () => {
  const lineage = {
    origin: { node_type: "activity", node_id: "e-1:t-0", depth: 0 },
    nodes: [
      entity("a", 1, { chip_id: "chip" }),
      entity("b", 1, { chip_id: "chip", execution_id: "e-0", task_id: "t-b" }),
      {
        node_type: "activity",
        node_id: "custom-a",
        depth: 2,
        activity: {
          activity_id: "custom-a",
          execution_id: "e-1",
          task_id: "t-a",
          task_name: "A",
          status: "failed",
          project_id: "",
        },
      },
      {
        node_type: "activity",
        node_id: "e-0:t-b",
        depth: 2,
        activity: {
          activity_id: "e-0:t-b",
          execution_id: "e-0",
          task_id: "t-b",
          task_name: "B",
          status: "completed",
          project_id: "",
        },
      },
      entity("x", 1, { chip_id: "other" }),
    ],
    edges: [{ relation_type: "wasGeneratedBy", source_id: "a", target_id: "custom-a" }],
    max_depth: 4,
  };
  const result = summarizeInputLineage(lineage, { chipId: "chip", executionId: "e-1", maxInputs: 10 });
  assert.deepEqual(
    result.inputs.map((input) => [input.parameter_name, input.producer_status, input.same_execution]),
    [
      ["a", "failed", true],
      ["b", "completed", false],
    ],
  );
  assert.equal(result.dropped_other_chip, 1);
});

const activity = (id, execution, taskId, fields = {}) => ({
  node_type: "activity",
  node_id: id,
  depth: 2,
  activity: {
    activity_id: id,
    execution_id: execution,
    task_id: taskId,
    task_name: taskId,
    status: "completed",
    project_id: "",
    ...fields,
  },
});

test("an entity without a chip is dropped when its generatedBy producer is on another chip", () => {
  const lineage = {
    origin: { node_type: "activity", node_id: "e-1:t-0", depth: 0 },
    nodes: [entity("a", 1, { chip_id: "" }), activity("custom-a", "e-1", "t-a", { chip_id: "other" })],
    edges: [{ relation_type: "wasGeneratedBy", source_id: "a", target_id: "custom-a" }],
    max_depth: 4,
  };
  const result = summarizeInputLineage(lineage, { chipId: "chip", executionId: "e-1", maxInputs: 10 });
  assert.deepEqual(result.inputs, []);
  // The foreign activity and the entity it produced.
  assert.equal(result.dropped_other_chip, 2);
});

test("an entity without a chip is dropped when its execution:task producer is on another chip", () => {
  const lineage = {
    origin: { node_type: "activity", node_id: "e-1:t-0", depth: 0 },
    nodes: [
      entity("b", 1, { execution_id: "e-0", task_id: "t-b" }),
      activity("e-0:t-b", "e-0", "t-b", { chip_id: "other" }),
    ],
    edges: [],
    max_depth: 4,
  };
  const result = summarizeInputLineage(lineage, { chipId: "chip", executionId: "e-1", maxInputs: 10 });
  assert.deepEqual(result.inputs, []);
  assert.equal(result.dropped_other_chip, 2);
});

test("a legacy entity is kept when neither it nor its producer names a chip, or the producer is on this chip", () => {
  const lineage = {
    origin: { node_type: "activity", node_id: "e-1:t-0", depth: 0 },
    nodes: [
      entity("legacy", 1, { execution_id: "e-0", task_id: "t-l" }),
      activity("e-0:t-l", "e-0", "t-l"),
      entity("own", 1, { execution_id: "e-0", task_id: "t-o" }),
      activity("e-0:t-o", "e-0", "t-o", { chip_id: "chip" }),
    ],
    edges: [],
    max_depth: 4,
  };
  const result = summarizeInputLineage(lineage, { chipId: "chip", executionId: "e-1", maxInputs: 10 });
  assert.deepEqual(
    result.inputs.map((input) => [input.parameter_name, input.producer_status]),
    [
      ["legacy", "completed"],
      ["own", "completed"],
    ],
  );
  assert.equal(result.dropped_other_chip, undefined);
});
