/**
 * The input lineage of one task run, read from an activity-origin provenance
 * lineage: the parameter versions the task used, the tasks that generated
 * them (possibly in earlier executions), and recursively their inputs.
 *
 * A failed task usually generated nothing, so an entity-origin lineage has no
 * starting point; starting at the task's activity still reaches its inputs.
 */

import type { QDashApi } from "@oqtopus-team/qdash-sdk";

const GENERATED_BY = "wasGeneratedBy";

export type InputLineageEntry = {
  /** Hops from the task's activity: 1 is a parameter the task used directly. */
  depth: number;
  parameter_name: string;
  qid?: string;
  value: QDashApi.ParameterVersionResponseValue;
  unit?: string;
  /** The task that generated this version. */
  task_name?: string;
  task_id: string;
  execution_id: string;
  version: number;
  /** Whether the producing task ran in the same execution as the traced task. */
  same_execution: boolean;
  /** Status of the producing task's activity, when the lineage reached it. */
  producer_status?: string;
};

export type InputLineageResult = {
  inputs: InputLineageEntry[];
  inputs_omitted?: number;
  /** Entities and activities recorded on another chip, dropped here. */
  dropped_other_chip?: number;
};

function otherChip(chipId: string | undefined, ownChip: string): boolean {
  return Boolean(chipId) && chipId !== ownChip;
}

/**
 * The traced task's inputs ordered by depth, each with the task that produced it.
 * A node recorded on another chip than `chipId` is dropped and counted, and so is
 * an entity whose producing activity is on another chip, even when the entity
 * itself records no chip. A legacy node without a chip is kept only when its
 * producer does not name another chip either.
 */
export function summarizeInputLineage(
  lineage: QDashApi.LineageResponse,
  options: { chipId: string; executionId: string; maxInputs: number },
): InputLineageResult {
  let dropped = 0;
  // Every activity stays here with its chip, so an entity can be checked against its producer.
  const activities = new Map<string, QDashApi.ActivityResponse>();
  for (const node of lineage.nodes) {
    if (node.node_type !== "activity" || !node.activity) continue;
    activities.set(node.node_id, node.activity);
    if (node.node_id !== lineage.origin.node_id && otherChip(node.activity.chip_id, options.chipId)) dropped += 1;
  }
  const producerOf = new Map<string, string>();
  for (const edge of lineage.edges) {
    if (edge.relation_type === GENERATED_BY) producerOf.set(edge.source_id, edge.target_id);
  }

  const inputs: InputLineageEntry[] = [];
  for (const node of lineage.nodes) {
    const entity = node.entity;
    if (node.node_type !== "entity" || !entity) continue;
    // An activity's id is `execution_id:task_id`; the generatedBy edge wins when present.
    const producer = activities.get(producerOf.get(node.node_id) ?? `${entity.execution_id}:${entity.task_id}`);
    if (otherChip(entity.chip_id, options.chipId) || otherChip(producer?.chip_id, options.chipId)) {
      dropped += 1;
      continue;
    }
    const producerStatus = producer?.status;
    inputs.push({
      depth: node.depth ?? 0,
      parameter_name: entity.parameter_name,
      ...(entity.qid ? { qid: entity.qid } : {}),
      value: entity.value,
      ...(entity.unit ? { unit: entity.unit } : {}),
      ...(entity.task_name ? { task_name: entity.task_name } : {}),
      task_id: entity.task_id,
      execution_id: entity.execution_id,
      version: entity.version,
      same_execution: entity.execution_id === options.executionId,
      ...(producerStatus ? { producer_status: producerStatus } : {}),
    });
  }
  // Stable sort: equal depths keep the server's traversal order.
  inputs.sort((a, b) => a.depth - b.depth);
  const shown = inputs.slice(0, options.maxInputs);
  return {
    inputs: shown,
    ...(inputs.length > shown.length ? { inputs_omitted: inputs.length - shown.length } : {}),
    ...(dropped > 0 ? { dropped_other_chip: dropped } : {}),
  };
}
