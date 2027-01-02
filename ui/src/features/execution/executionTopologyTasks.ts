import type { ExecutionGraphNode, Task, TaskResultListItem } from "@/schemas";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

export type TaskGroups = Record<string, ChipTaskRow[]>;

export interface GroupedExecutionTasks {
  oneQubit: TaskGroups;
  coupling: TaskGroups;
}

function normalizeQid(qid: string): string {
  const numericQid = Number.parseInt(qid.replace(/\D/g, ""), 10);
  return Number.isNaN(numericQid) ? qid : String(numericQid);
}

function compareQid(first: string, second: string): number {
  const firstNumber = Number(first);
  const secondNumber = Number(second);
  if (!Number.isNaN(firstNumber) && !Number.isNaN(secondNumber)) {
    return firstNumber - secondNumber;
  }
  return first.localeCompare(second);
}

/** A task result list item as the row the canvas, the inspector and the detail modal read. */
export function taskRowOf(item: TaskResultListItem): ChipTaskRow {
  // The count marks the row as a summary, whose files and parameters are loaded by task ID.
  return { ...item, name: item.task_name, figure_count: item.figure_count ?? 0 };
}

/**
 * The ID of the entity the topology draws for a recorded target: the qubit, or the normalized
 * `low-high` ID of a coupling whichever direction it ran in. Null when it names neither.
 */
export function topologyEntityId(target: string, mode: TopologyMode): string | null {
  const directed = directedTarget(target, mode);
  return mode === "2q" && directed ? directed.split("-").sort(compareQid).join("-") : directed;
}

/**
 * Groups execution tasks by the entity the topology grid draws: a qubit for
 * one-qubit tasks, a normalized `low-high` id for coupling tasks. Task order
 * inside a group is the execution order the API returns.
 */
export function groupTasksByEntity(tasks: ChipTaskRow[]): GroupedExecutionTasks {
  const oneQubit: TaskGroups = {};
  const coupling: TaskGroups = {};

  for (const task of tasks) {
    if (!task.qid) continue;
    const isCoupling = task.qid.includes("-");
    const entityId = topologyEntityId(task.qid, isCoupling ? "2q" : "1q");
    if (entityId) ((isCoupling ? coupling : oneQubit)[entityId] ??= []).push(task);
  }

  return { oneQubit, coupling };
}

/**
 * The planned call a task run executed, when it is worth showing: the call id
 * if it differs from the task name (a task that runs more than once in a step),
 * else null. Results recorded before task calls existed have no call identity.
 */
export function distinctCallId(task: Task): string | null {
  const callId = task.invocation?.call_id;
  return callId && callId !== task.name ? callId : null;
}

export type TopologyMode = "1q" | "2q";

/** One selectable workflow task occurrence in the topology filter. */
interface TaskOccurrenceOption {
  key: string;
  label: string;
}

interface TaskOccurrences {
  /** Occurrences in first-seen workflow order. */
  options: TaskOccurrenceOption[];
  /** Occurrence key of every task run that belongs to the topology mode. */
  keyByTask: ReadonlyMap<Task, string>;
}

interface OccurrenceIdentity {
  key: string;
  name: string;
  stepId: string | null;
  callId: string | null;
  occurrenceIndex: number;
  /** What tells this occurrence apart from others of its task name; empty when nothing must. */
  detail: string;
}

/**
 * The target a task ran on, in the run's own direction, or null when the task
 * does not belong to the topology mode. Direction is kept so a coupling task run
 * on `0-1` and `1-0` in one pass counts as one occurrence on each target.
 */
function directedTarget(qid: string, mode: TopologyMode): string | null {
  const isCoupling = qid.includes("-");
  if (mode === "1q") return isCoupling ? null : normalizeQid(qid);
  if (!isCoupling) return null;
  const [first, second] = qid.split("-");
  if (!first || !second) return null;
  return `${normalizeQid(first)}-${normalizeQid(second)}`;
}

function invocationText(identity: OccurrenceIdentity, showStep: boolean, showCall: boolean) {
  const parts: string[] = [];
  if (showStep && identity.stepId) parts.push(identity.stepId);
  if (showCall && identity.callId && identity.callId !== identity.name) {
    parts.push(identity.callId);
  }
  return parts.join(".");
}

/** Sets the detail of each occurrence of one task name so each reads distinctly. */
function describeOccurrences(identities: OccurrenceIdentity[]): void {
  if (identities.length === 1) {
    identities[0].detail = invocationText(identities[0], false, true);
    return;
  }

  const showStep = new Set(identities.map((identity) => identity.stepId)).size > 1;
  // A distinct call id stays next to the step it ran in, so `step1.ramsey_fine` and
  // `step2.ramsey_fine` keep the call they share.
  const showCall = showStep || new Set(identities.map((identity) => identity.callId)).size > 1;
  const details = identities.map((identity) => invocationText(identity, showStep, showCall));
  identities.forEach((identity, position) => {
    const detail = details[position];
    const sameDetail = identities.filter((_, other) => details[other] === detail);
    if (sameDetail.length === 1) {
      identity.detail = detail;
      return;
    }
    // The same planned call repeated on a target is told apart by its run count; a
    // different call that still reads the same falls back to its position in the list.
    const sameCall = sameDetail.every(
      (other) => other.stepId === identity.stepId && other.callId === identity.callId,
    );
    const counter = sameCall ? identity.occurrenceIndex : position + 1;
    identity.detail = detail ? `${detail} #${counter}` : `#${counter}`;
  });
}

/** Sets the detail of every occurrence, compared with the others of its task name. */
function describeByName(identities: Iterable<OccurrenceIdentity>): void {
  const identitiesByName = new Map<string, OccurrenceIdentity[]>();
  for (const identity of identities) {
    const group = identitiesByName.get(identity.name);
    if (group) group.push(identity);
    else identitiesByName.set(identity.name, [identity]);
  }
  for (const group of identitiesByName.values()) describeOccurrences(group);
}

function occurrenceOption({ key, name, detail }: OccurrenceIdentity): TaskOccurrenceOption {
  return { key, label: detail ? `${name} (${detail})` : name };
}

interface CollectedOccurrences {
  keyByTask: Map<Task, string>;
  /** Occurrences in first-seen workflow order, keyed by occurrence key. */
  identities: Map<string, OccurrenceIdentity>;
}

/**
 * Assigns every named task run whose target `targetOf` accepts to an occurrence: its
 * task name and planned call (`step_id`, `call_id`) plus how many times that call
 * already ran on the same target.
 */
function collectOccurrences(
  tasks: Task[],
  targetOf: (task: Task) => string | null,
): CollectedOccurrences {
  const keyByTask = new Map<Task, string>();
  const runCounts = new Map<string, number>();
  const identities = new Map<string, OccurrenceIdentity>();

  for (const task of tasks) {
    if (!task.name) continue;
    const target = targetOf(task);
    if (target === null) continue;
    const stepId = task.invocation?.step_id ?? null;
    const callId = task.invocation?.call_id ?? null;
    const runKey = JSON.stringify([target, task.name, stepId, callId]);
    const occurrenceIndex = (runCounts.get(runKey) ?? 0) + 1;
    runCounts.set(runKey, occurrenceIndex);

    const key = JSON.stringify([task.name, stepId, callId, occurrenceIndex]);
    keyByTask.set(task, key);
    if (!identities.has(key)) {
      identities.set(key, { key, name: task.name, stepId, callId, occurrenceIndex, detail: "" });
    }
  }

  describeByName(identities.values());
  return { keyByTask, identities };
}

/**
 * The graph nodes that ran on the targets of one topology mode, in workflow order, each labeled
 * so that nodes of one task name read distinctly. Only a node's sampled targets are looked at.
 */
export function nodeOccurrenceOptions(
  nodes: readonly ExecutionGraphNode[],
  mode: TopologyMode,
): TaskOccurrenceOption[] {
  const identities = nodes
    .filter((node) => node.sample_qids?.some((qid) => directedTarget(qid, mode) !== null))
    .map((node): OccurrenceIdentity => ({
      key: node.node_id,
      name: node.task_name,
      stepId: node.step_id ?? null,
      callId: node.call_id ?? null,
      occurrenceIndex: 1,
      detail: "",
    }));
  describeByName(identities);
  return identities.map(occurrenceOption);
}

/**
 * The IDs an entity's tasks may be recorded under: those of its known `tasks`, and for a coupling
 * the opposite direction of each, which another task may have run.
 */
export function entityQids(tasks: readonly ChipTaskRow[]): string[] {
  const qids = new Set<string>();
  for (const { qid } of tasks) {
    if (!qid) continue;
    qids.add(qid);
    const [first, second] = qid.split("-");
    if (first && second) qids.add(`${second}-${first}`);
  }
  return [...qids].sort();
}

/**
 * Splits the workflow's task runs for one topology mode into occurrences, so
 * `CheckT1 -> CheckRabi -> CheckT1` yields two `CheckT1` occurrences. Tasks without
 * a qid or name are skipped.
 */
export function buildTaskOccurrences(tasks: Task[], mode: TopologyMode): TaskOccurrences {
  const { keyByTask, identities } = collectOccurrences(tasks, (task) =>
    task.qid ? directedTarget(task.qid, mode) : null,
  );
  return { options: Array.from(identities.values(), occurrenceOption), keyByTask };
}

/**
 * What tells each of one entity's task runs apart in a list, with the same wording
 * as the topology filter: a distinct call id, the step, or a run count where a task
 * name repeats. Null when the run needs no qualifier.
 */
export function taskRunLabels(tasks: Task[]): Map<Task, string | null> {
  const { keyByTask, identities } = collectOccurrences(tasks, (task) => {
    if (!task.qid) return "";
    return directedTarget(task.qid, task.qid.includes("-") ? "2q" : "1q") ?? task.qid;
  });
  return new Map(
    tasks.map((task) => {
      const key = keyByTask.get(task);
      const detail = key ? identities.get(key)?.detail : undefined;
      return [task, detail || null];
    }),
  );
}

/**
 * Keeps only the entities that ran the selected occurrence, and only those task
 * runs. This is what the grid renders, so an empty key yields no entities.
 */
export function filterTaskGroupsByOccurrence(
  groups: TaskGroups,
  keyByTask: ReadonlyMap<Task, string>,
  occurrenceKey: string,
): TaskGroups {
  if (!occurrenceKey) return {};
  const filtered: TaskGroups = {};
  for (const [entityId, entityTasks] of Object.entries(groups)) {
    const matched = entityTasks.filter((task) => keyByTask.get(task) === occurrenceKey);
    if (matched.length > 0) filtered[entityId] = matched;
  }
  return filtered;
}
