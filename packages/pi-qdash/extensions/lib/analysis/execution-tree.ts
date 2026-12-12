/**
 * The Execution Tree of a flagged qubit, read from one execution's task list:
 * the tasks that ran before it on the same qubit, the same tasks on its MUX
 * siblings, the resonator candidates no mapped sibling claimed, and what was
 * skipped or failed after it.
 *
 * Pure: it reads the execution QDash returned and calls nothing. It reports
 * how it found each part (for example how the MUX was resolved) instead of
 * filling gaps, so the diagnosis can tell a measured fact from a fallback.
 */

import type { QDashApi } from "@oqtopus-team/qdash-sdk";

export type ExecutionTask = QDashApi.Task;

/** Parameters whose chip-scoped history a triage reads by default. */
export const DEFAULT_HISTORY_PARAMETERS = [
  "resonator_frequency",
  "readout_frequency",
  "optimal_power",
  "qubit_frequency",
  "coarse_qubit_frequency",
  "t1",
] as const;

/** MUX-level tasks: one measurement covers the whole MUX, then each member is judged. */
export const MUX_LEVEL_TASK_NAMES: ReadonlySet<string> = new Set([
  "CheckResonatorSpectroscopy",
  "CheckResonatorQubitMapping",
]);

const MAPPING_TASK = "CheckResonatorQubitMapping";
const RESONATOR_SPECTROSCOPY_TASK = "CheckResonatorSpectroscopy";

/** Candidates closer than this (GHz) are one resonator, as in the mapping task's deduplication. */
export const SAME_RESONATOR_TOLERANCE_GHZ = 0.0005;

/** Outputs shown for each task: the values a missing-response diagnosis compares. */
const KEY_OUTPUTS = [
  "resonator_frequency",
  "readout_frequency",
  "readout_amplitude",
  "optimal_power",
  "qubit_frequency",
  "coarse_qubit_frequency",
  "qubit_frequency_window_min",
  "qubit_frequency_window_max",
  "t1",
] as const;

const MESSAGE_LIMIT = 300;
const MAX_UPSTREAM = 12;
const MAX_DOWNSTREAM = 12;
const LEGACY_MUX_SIZE = 4;

export type KeyOutput = { value: unknown; unit?: string };

export type TaskSummary = {
  task_id: string | null;
  name: string;
  qid: string;
  status: string;
  message?: string;
  start_at?: string;
  warnings?: QDashApi.TaskWarning[];
  key_outputs?: Record<string, KeyOutput>;
  figure_count: number;
  json_figure_count: number;
  mux_level?: true;
};

export type FlagKind = "failed" | "warning";

export type FlaggedTask = TaskSummary & { flag: FlagKind };

export type ResonatorCandidate = {
  frequency_ghz: number;
  /** The MUX member that stored the candidate, or whose resonator spectroscopy found it. */
  stored_on_qid: string;
  readout_amplitude?: number | null;
  optimal_power?: number | null;
  source: "mapping_run_parameter" | "resonator_spectroscopy_output";
  source_task_id: string | null;
};

export type MuxMembership = {
  /**
   * How the members were found: exactly the qids a mapping task recorded as resonator
   * candidates; those candidates extended with MUX members the candidates left out (a member
   * without readout settings, or an explicit candidate list, is not a candidate); or qid // 4.
   */
  source: "mapping_resonator_candidates" | "mapping_resonator_candidates_extended" | "legacy_qid_div_4";
  mux_id?: number;
  members: string[];
  /** The qids the mapping recorded as candidates, when the members extend them. */
  candidate_qids?: string[];
  note?: string;
};

export type SiblingStatus = {
  qid: string;
  tasks: TaskSummary[];
  /** The resonator this sibling's completed mapping assigned to it (GHz). */
  claimed_frequency_ghz?: number;
};

export type MuxContext = MuxMembership & {
  siblings: SiblingStatus[];
  candidates: ResonatorCandidate[];
  /** Candidates no mapped member claimed; absent when the execution ran no mapping for the MUX. */
  unclaimed_candidates?: ResonatorCandidate[];
  unclaimed_note: string;
};

export type QidTree = {
  qid: string;
  flagged: FlaggedTask[];
  upstream: TaskSummary[];
  upstream_omitted?: number;
  mux: MuxContext;
  downstream: TaskSummary[];
  downstream_omitted?: number;
};

export type FigureRole = "flagged" | "upstream_mux" | "sibling_mux";

export type FigureHandle = {
  role: FigureRole;
  task_id: string;
  task_name: string;
  qid: string;
  status: string;
  figure_count: number;
  json_figure_count: number;
  /** The tool call that fetches the figure for qcal_evaluate. */
  fetch_with: string;
};

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function nullableNumber(value: unknown): number | null | undefined {
  if (value === null) return null;
  return finiteNumber(value);
}

function truncate(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max)}… (+${text.length - max} chars)`;
}

export function taskQid(task: ExecutionTask): string {
  return typeof task.qid === "string" ? task.qid : "";
}

function taskName(task: ExecutionTask): string {
  return task.name ?? "";
}

function taskStatus(task: ExecutionTask): string {
  return (task.status ?? "unknown").toLowerCase();
}

/**
 * The execution's tasks in run order: started tasks by start time, then tasks that never
 * started (a skipped task has no start time) in their listed, scheduled order. The listed
 * order also breaks ties.
 */
export function orderedTasks(tasks: readonly ExecutionTask[]): ExecutionTask[] {
  const time = (task: ExecutionTask): number | undefined => {
    const parsed = task.start_at ? Date.parse(task.start_at) : Number.NaN;
    return Number.isFinite(parsed) ? parsed : undefined;
  };
  return tasks
    .map((task, index) => ({ task, index, time: time(task) }))
    .sort((a, b) => {
      if (a.time === undefined || b.time === undefined) {
        if (a.time !== b.time) return a.time === undefined ? 1 : -1;
        return a.index - b.index;
      }
      return a.time - b.time || a.index - b.index;
    })
    .map(({ task }) => task);
}

/** The numeric value of an output parameter, which QDash stores as `{ value, unit, ... }` or bare. */
export function outputNumber(task: ExecutionTask, name: string): number | undefined {
  const raw = task.output_parameters?.[name];
  return finiteNumber(isObject(raw) ? raw.value : raw);
}

function keyOutputs(task: ExecutionTask): Record<string, KeyOutput> | undefined {
  const outputs = task.output_parameters;
  if (!outputs) return undefined;
  const picked: Record<string, KeyOutput> = {};
  for (const name of KEY_OUTPUTS) {
    const raw = outputs[name];
    if (raw === undefined || raw === null) continue;
    if (isObject(raw)) {
      picked[name] = { value: raw.value, ...(typeof raw.unit === "string" && raw.unit ? { unit: raw.unit } : {}) };
    } else {
      picked[name] = { value: raw };
    }
  }
  return Object.keys(picked).length > 0 ? picked : undefined;
}

export function summarizeTask(task: ExecutionTask): TaskSummary {
  const message = typeof task.message === "string" && task.message ? truncate(task.message, MESSAGE_LIMIT) : undefined;
  const outputs = keyOutputs(task);
  const warnings = task.warnings ?? [];
  return {
    task_id: task.task_id ?? null,
    name: taskName(task),
    qid: taskQid(task),
    status: taskStatus(task),
    ...(message ? { message } : {}),
    ...(task.start_at ? { start_at: task.start_at } : {}),
    ...(warnings.length > 0 ? { warnings } : {}),
    ...(outputs ? { key_outputs: outputs } : {}),
    figure_count: task.figure_path?.length ?? 0,
    json_figure_count: task.json_figure_path?.length ?? 0,
    ...(MUX_LEVEL_TASK_NAMES.has(taskName(task)) ? { mux_level: true as const } : {}),
  };
}

function flagOf(task: ExecutionTask): FlagKind | undefined {
  const status = taskStatus(task);
  if (status === "failed") return "failed";
  if (status === "completed" && (task.warnings?.length ?? 0) > 0) return "warning";
  return undefined;
}

/**
 * Failed tasks and completed tasks with warnings, grouped by qid in the order
 * each qid was first flagged, each qid's tasks in run order. `qid` keeps one qubit.
 */
export function flaggedByQid(tasks: readonly ExecutionTask[], qid?: string): Map<string, FlaggedTask[]> {
  const groups = new Map<string, FlaggedTask[]>();
  for (const task of orderedTasks(tasks)) {
    const flag = flagOf(task);
    const target = taskQid(task);
    if (!flag || !target || (qid !== undefined && target !== qid)) continue;
    const group = groups.get(target) ?? [];
    group.push({ ...summarizeTask(task), flag });
    groups.set(target, group);
  }
  return groups;
}

/** A run parameter's value, which QDash records as `{ value, unit, ... }`. */
function runParameterValue(task: ExecutionTask, name: string): unknown {
  const raw = task.run_parameters?.[name];
  return isObject(raw) && "value" in raw ? raw.value : raw;
}

type RecordedReadout = { qid: string; frequency: number | null; amplitude: number | null; optimalPower: number | null };

/**
 * The `resonator_candidates` the mapping task recorded: a JSON array (or its
 * text) of `{ qid, readout_frequency, readout_amplitude, optimal_power }`.
 * Undefined when the task recorded none or a malformed list.
 */
export function recordedResonatorCandidates(task: ExecutionTask): RecordedReadout[] | undefined {
  let value = runParameterValue(task, "resonator_candidates");
  if (typeof value === "string") {
    try {
      value = JSON.parse(value);
    } catch {
      return undefined;
    }
  }
  if (!Array.isArray(value)) return undefined;
  const readouts: RecordedReadout[] = [];
  for (const entry of value) {
    if (!isObject(entry)) return undefined;
    const qid = typeof entry.qid === "number" ? String(entry.qid) : entry.qid;
    if (typeof qid !== "string" || qid === "") return undefined;
    readouts.push({
      qid,
      frequency: nullableNumber(entry.readout_frequency) ?? null,
      amplitude: nullableNumber(entry.readout_amplitude) ?? null,
      optimalPower: nullableNumber(entry.optimal_power) ?? null,
    });
  }
  return readouts;
}

function mappingTasks(tasks: readonly ExecutionTask[]): ExecutionTask[] {
  return tasks.filter((task) => taskName(task) === MAPPING_TASK);
}

function legacyMuxId(qid: string): number | undefined {
  const numeric = Number(qid);
  return qid !== "" && Number.isInteger(numeric) && numeric >= 0 ? Math.floor(numeric / LEGACY_MUX_SIZE) : undefined;
}

function byQid(a: string, b: string): number {
  const [x, y] = [Number(a), Number(b)];
  return Number.isInteger(x) && Number.isInteger(y) ? x - y : a.localeCompare(b);
}

/**
 * The candidate qids a mapping task recorded for the MUX of `qid`: the qubit's own mapping
 * result first (the qubit may not be a candidate itself), else any mapping listing it.
 */
function recordedCandidateQids(tasks: readonly ExecutionTask[], qid: string): string[] | undefined {
  const mappings = mappingTasks(tasks);
  const own = mappings.filter((task) => taskQid(task) === qid);
  for (const task of [...own, ...mappings]) {
    const recorded = recordedResonatorCandidates(task);
    if (recorded?.length && (taskQid(task) === qid || recorded.some((readout) => readout.qid === qid))) {
      return recorded.map((readout) => readout.qid);
    }
  }
  return undefined;
}

/**
 * The MUX of `qid`. A mapping task's `resonator_candidates` name only the members that had
 * readout settings (or the candidates passed explicitly), so they are extended with the
 * qubit itself, the qids whose mapping recorded an overlapping candidate list (one mapping
 * run fans out to every member), and, when every known member falls in one group of four
 * consecutive qids, that group's qids that ran in this execution. Without any mapping, the
 * members are the legacy group of four consecutive qids.
 */
export function muxMembership(tasks: readonly ExecutionTask[], qid: string): MuxMembership {
  const candidateQids = recordedCandidateQids(tasks, qid);
  if (candidateQids) {
    const members = new Set([...candidateQids, qid]);
    const candidates = new Set(candidateQids);
    const added: string[] = [];
    for (const task of mappingTasks(tasks)) {
      const recorded = recordedResonatorCandidates(task);
      if (recorded?.some((readout) => candidates.has(readout.qid)) && !members.has(taskQid(task)) && taskQid(task)) {
        members.add(taskQid(task));
      }
    }
    const groups = new Set([...members].map(legacyMuxId));
    const [group] = groups;
    const legacy = groups.size === 1 && group !== undefined;
    if (legacy) {
      for (const task of tasks) {
        const target = taskQid(task);
        if (legacyMuxId(target) === group) members.add(target);
      }
    }
    for (const member of members) if (!candidates.has(member)) added.push(member);
    const sorted = [...members].sort(byQid);
    if (added.length === 0) return { source: "mapping_resonator_candidates", members: sorted };
    return {
      source: "mapping_resonator_candidates_extended",
      ...(legacy ? { mux_id: group } : {}),
      members: sorted,
      candidate_qids: [...candidateQids].sort(byQid),
      note: `The mapping recorded candidates for ${[...candidateQids].sort(byQid).join(", ")} only; ${added.sort(byQid).join(", ")} ${added.length === 1 ? "was" : "were"} added from this execution's mapping results${legacy ? " and the group of four consecutive qids (qid // 4)" : ""}. A member that ran nothing in this execution is still missing.`,
    };
  }
  const muxId = legacyMuxId(qid);
  if (muxId === undefined) {
    return {
      source: "legacy_qid_div_4",
      members: [qid],
      note: `qid ${qid} is not a qubit number and no mapping recorded its MUX; siblings are unknown.`,
    };
  }
  return {
    source: "legacy_qid_div_4",
    mux_id: muxId,
    members: Array.from({ length: LEGACY_MUX_SIZE }, (_, offset) => String(muxId * LEGACY_MUX_SIZE + offset)),
    note: "No mapping task of this execution recorded this qubit's MUX; members assume four consecutive qids (qid // 4), which a chip with an explicit topology may not follow.",
  };
}

function latestByName(tasks: readonly ExecutionTask[], name: string): ExecutionTask | undefined {
  let latest: ExecutionTask | undefined;
  for (const task of tasks) if (taskName(task) === name) latest = task;
  return latest;
}

function sameResonator(a: number, b: number): boolean {
  return Math.abs(a - b) < SAME_RESONATOR_TOLERANCE_GHZ;
}

/** Resonator candidates of the MUX: recorded by its mapping task and found by its resonator spectroscopy. */
function muxCandidates(ordered: readonly ExecutionTask[], members: readonly string[]): ResonatorCandidate[] {
  const memberSet = new Set(members);
  const candidates: ResonatorCandidate[] = [];
  const add = (candidate: ResonatorCandidate) => {
    if (!candidates.some((known) => sameResonator(known.frequency_ghz, candidate.frequency_ghz)))
      candidates.push(candidate);
  };
  for (const task of ordered) {
    if (taskName(task) !== MAPPING_TASK || !memberSet.has(taskQid(task))) continue;
    for (const readout of recordedResonatorCandidates(task) ?? []) {
      if (readout.frequency === null || readout.frequency <= 0) continue;
      add({
        frequency_ghz: readout.frequency,
        stored_on_qid: readout.qid,
        readout_amplitude: readout.amplitude,
        optimal_power: readout.optimalPower,
        source: "mapping_run_parameter",
        source_task_id: task.task_id ?? null,
      });
    }
  }
  for (const task of ordered) {
    if (taskName(task) !== RESONATOR_SPECTROSCOPY_TASK || !memberSet.has(taskQid(task))) continue;
    const frequency = outputNumber(task, "resonator_frequency");
    if (frequency === undefined || frequency <= 0) continue;
    add({
      frequency_ghz: frequency,
      stored_on_qid: taskQid(task),
      ...(outputNumber(task, "readout_amplitude") !== undefined
        ? { readout_amplitude: outputNumber(task, "readout_amplitude") }
        : {}),
      ...(outputNumber(task, "optimal_power") !== undefined
        ? { optimal_power: outputNumber(task, "optimal_power") }
        : {}),
      source: "resonator_spectroscopy_output",
      source_task_id: task.task_id ?? null,
    });
  }
  return candidates.sort((a, b) => a.frequency_ghz - b.frequency_ghz);
}

/** The resonator a completed mapping assigned to the member, if any. */
function claimedFrequency(memberTasks: readonly ExecutionTask[]): number | undefined {
  const mapping = latestByName(memberTasks, MAPPING_TASK);
  if (!mapping || taskStatus(mapping) !== "completed") return undefined;
  return outputNumber(mapping, "resonator_frequency") ?? outputNumber(mapping, "readout_frequency");
}

/** The Execution Tree of one flagged qubit. `flagged` must be that qubit's flagged tasks in run order. */
export function buildQidTree(tasks: readonly ExecutionTask[], qid: string, flagged: readonly FlaggedTask[]): QidTree {
  const ordered = orderedTasks(tasks);
  const own = ordered.filter((task) => taskQid(task) === qid);
  const firstFlagged = flagged[0]?.task_id ?? null;
  const firstIndex = firstFlagged === null ? -1 : own.findIndex((task) => (task.task_id ?? null) === firstFlagged);
  const flaggedIds = new Set(flagged.map((task) => task.task_id).filter((id): id is string => id !== null));

  const before = firstIndex < 0 ? [] : own.slice(0, firstIndex);
  const after = firstIndex < 0 ? [] : own.slice(firstIndex + 1).filter((task) => !flaggedIds.has(task.task_id ?? ""));
  const upstream = before.slice(-MAX_UPSTREAM).map(summarizeTask);
  const downstreamAll = after.filter((task) => {
    const status = taskStatus(task);
    return status === "skipped" || status === "failed" || status === "cancelled";
  });
  const downstream = downstreamAll.slice(0, MAX_DOWNSTREAM).map(summarizeTask);

  const membership = muxMembership(tasks, qid);
  // Siblings are compared on the tasks this qubit ran up to and including its flags.
  const comparedNames = new Set([...before, ...own.filter((task) => flaggedIds.has(task.task_id ?? ""))].map(taskName));
  for (const name of MUX_LEVEL_TASK_NAMES) comparedNames.add(name);
  const siblings: SiblingStatus[] = membership.members
    .filter((member) => member !== qid)
    .map((member) => {
      const memberTasks = ordered.filter((task) => taskQid(task) === member);
      const claimed = claimedFrequency(memberTasks);
      return {
        qid: member,
        tasks: memberTasks.filter((task) => comparedNames.has(taskName(task))).map(summarizeTask),
        ...(claimed !== undefined ? { claimed_frequency_ghz: claimed } : {}),
      };
    });

  const candidates = muxCandidates(ordered, membership.members);
  const memberSet = new Set(membership.members);
  const ranMapping = ordered.some((task) => taskName(task) === MAPPING_TASK && memberSet.has(taskQid(task)));
  const ownClaim = claimedFrequency(own);
  const claims = [...siblings.map((sibling) => sibling.claimed_frequency_ghz), ownClaim].filter(
    (frequency): frequency is number => frequency !== undefined,
  );
  const unclaimed = ranMapping
    ? candidates.filter((candidate) => !claims.some((claim) => sameResonator(claim, candidate.frequency_ghz)))
    : undefined;

  return {
    qid,
    flagged: [...flagged],
    upstream,
    ...(before.length > upstream.length ? { upstream_omitted: before.length - upstream.length } : {}),
    mux: {
      ...membership,
      siblings,
      candidates,
      ...(unclaimed ? { unclaimed_candidates: unclaimed } : {}),
      unclaimed_note: ranMapping
        ? "Candidates no member's completed CheckResonatorQubitMapping assigned. A candidate left unclaimed next to a qubit without a response is the first place to look for its resonator."
        : "No CheckResonatorQubitMapping ran for this MUX in this execution, so claimed candidates cannot be told apart; compare the members' resonator spectroscopy outputs instead.",
    },
    downstream,
    ...(downstreamAll.length > downstream.length
      ? { downstream_omitted: downstreamAll.length - downstream.length }
      : {}),
  };
}

function handle(role: FigureRole, task: TaskSummary): FigureHandle | undefined {
  if (task.task_id === null || task.figure_count + task.json_figure_count === 0) return undefined;
  return {
    role,
    task_id: task.task_id,
    task_name: task.name,
    qid: task.qid,
    status: task.status,
    figure_count: task.figure_count,
    json_figure_count: task.json_figure_count,
    fetch_with: `qdash_build_qcal_evidence {"taskId":"${task.task_id}"}`,
  };
}

/**
 * Figures to evaluate for one tree: each flagged task, the MUX-level tasks
 * upstream of it on the same qubit, and the siblings' results of those MUX-level tasks.
 */
export function figureHandles(tree: QidTree): FigureHandle[] {
  const handles: FigureHandle[] = [];
  const seen = new Set<string>();
  const push = (value: FigureHandle | undefined) => {
    if (!value || seen.has(value.task_id)) return;
    seen.add(value.task_id);
    handles.push(value);
  };
  for (const task of tree.flagged) push(handle("flagged", task));
  for (const task of tree.upstream) if (task.mux_level) push(handle("upstream_mux", task));
  const flaggedMuxNames = new Set(tree.flagged.filter((task) => task.mux_level).map((task) => task.name));
  for (const sibling of tree.mux.siblings) {
    for (const task of sibling.tasks)
      if (task.mux_level && flaggedMuxNames.has(task.name)) push(handle("sibling_mux", task));
  }
  return handles;
}
