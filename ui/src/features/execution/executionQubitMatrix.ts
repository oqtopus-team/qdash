import type { ExecutionGraphTask } from "@/schemas";

import { buildQubitFilterPredicate, type MuxQubitGroup } from "./executionQubitFilter";

/** One qubit's task in one graph node, as the matrix draws it. */
export interface MatrixCell {
  taskId: string;
  qid: string;
  name: string;
  status: string;
  warningCount: number;
  elapsedTime: string | null;
}

/**
 * An execution's tasks arranged for the qubit matrix on every graph node. `qids` is the one
 * order every node uses, so a qubit keeps its cell from one card to the next; `byNode` lists the
 * cells of a node by that index, with a hole where the node never ran on the qubit.
 */
export interface QubitMatrix {
  qids: readonly string[];
  byNode: ReadonlyMap<string, readonly (MatrixCell | undefined)[]>;
  /** Every failed task recorded for each node, in `qids` order (survives retries). */
  failedByNode: ReadonlyMap<string, readonly MatrixCell[]>;
  /** Qubits with a failed task in any node. */
  failedQids: ReadonlySet<string>;
}

/** Qubits in numeric order; other targets, such as couplings, after them by name. */
function compareQid(a: string, b: string): number {
  const numericA = Number(a);
  const numericB = Number(b);
  const isNumberA = a !== "" && Number.isFinite(numericA);
  const isNumberB = b !== "" && Number.isFinite(numericB);
  if (isNumberA && isNumberB) return numericA - numericB;
  if (isNumberA !== isNumberB) return isNumberA ? -1 : 1;
  return a.localeCompare(b, undefined, { numeric: true });
}

/**
 * The matrix of `tasks`, or null when none of them names a target. A node that ran a task twice
 * on a qubit shows the later one.
 */
export function buildQubitMatrix(tasks: readonly ExecutionGraphTask[]): QubitMatrix | null {
  const targeted = tasks.filter((task) => task.qid);
  if (targeted.length === 0) return null;
  const qids = [...new Set(targeted.map((task) => task.qid!))].sort(compareQid);
  const indexOf = new Map(qids.map((qid, index) => [qid, index]));
  const byNode = new Map<string, (MatrixCell | undefined)[]>();
  const failedByNode = new Map<string, MatrixCell[]>();
  const failedQids = new Set<string>();
  for (const task of targeted) {
    const qid = task.qid!;
    let cells = byNode.get(task.node_id);
    if (!cells) {
      cells = new Array<MatrixCell | undefined>(qids.length).fill(undefined);
      byNode.set(task.node_id, cells);
    }
    const cell: MatrixCell = {
      taskId: task.task_id,
      qid,
      name: task.name,
      status: task.status,
      warningCount: task.warning_count ?? 0,
      elapsedTime: task.elapsed_time ?? null,
    };
    cells[indexOf.get(qid)!] = cell;
    if (task.status === "failed") {
      failedQids.add(qid);
      const list = failedByNode.get(task.node_id);
      if (list) list.push(cell);
      else failedByNode.set(task.node_id, [cell]);
    }
  }
  for (const list of failedByNode.values()) {
    list.sort((a, b) => indexOf.get(a.qid)! - indexOf.get(b.qid)!);
  }
  return { qids, byNode, failedByNode, failedQids };
}

/**
 * Which qubits the filter keeps, by index in `matrix.qids`, or null when it keeps every one.
 * `failedOnly` keeps the qubits that failed in any node; `query` is a `buildQubitFilterPredicate`
 * filter. Both together keep the failed qubits the query names.
 */
export function matrixVisibility(
  matrix: QubitMatrix,
  query: string,
  failedOnly: boolean,
  muxGroups?: readonly MuxQubitGroup[],
): readonly boolean[] | null {
  const predicate = buildQubitFilterPredicate(query, muxGroups);
  if (!predicate && !failedOnly) return null;
  return matrix.qids.map(
    (qid) => (!predicate || predicate(qid)) && (!failedOnly || matrix.failedQids.has(qid)),
  );
}
