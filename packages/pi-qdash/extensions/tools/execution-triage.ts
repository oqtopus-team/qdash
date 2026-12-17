/**
 * `qdash_build_execution_triage_context`: everything a triage of one execution
 * needs in one read-only call. For each flagged qubit (a failed task, or a
 * completed one with warnings) it joins the Execution Tree (upstream tasks,
 * MUX siblings with their unclaimed resonator candidates, downstream skips),
 * the chip-scoped provenance history and lineage of its key parameters, the
 * input lineage of its flagged tasks (the parameters each consumed and the
 * upstream tasks, possibly of earlier executions, that produced them), the
 * cooldown wiring around it, and the figure handles to evaluate.
 *
 * Each part reports ok, failed, or why it does not apply; nothing is
 * substituted. Provenance is read only for the execution's own chip, so a
 * history never mixes values from another chip with the same qubit IDs.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { QDashApi } from "@oqtopus-team/qdash-sdk";
import { Type } from "typebox";

import type { CooldownResponse, QDashConnection } from "../lib/connection/qdash-connection.js";
import { CONFIG_PATH_DESCRIPTION, PROFILE_DESCRIPTION } from "../lib/connection/connection.js";
import { errorText, statusCodeOrStatus } from "../lib/connection/errors.js";
import {
  buildQidTree,
  DEFAULT_HISTORY_PARAMETERS,
  figureHandles,
  flaggedByQid,
  type FigureHandle,
  type FlaggedTask,
  type QidTree,
} from "../lib/analysis/execution-tree.js";
import { summarizeInputLineage, type InputLineageResult } from "../lib/analysis/input-lineage.js";
import { analyzeWiringMarkdown, type AttenuationEntry } from "../lib/analysis/wiring-analysis.js";
import { qdashObjectLinks, qdashWebBaseUrl } from "../lib/render/links.js";
import { toTextToolResult } from "../lib/query/results.js";

export const EXECUTION_TRIAGE_TOOL = "qdash_build_execution_triage_context";

export type ExecutionTriageParams = {
  profile?: string;
  configPath?: string;
  useEnv?: boolean;
  executionId: string;
  qid?: string;
  historyParameters?: string[];
  historyLimit?: number;
  maxQids?: number;
  /** Read chip-scoped provenance history and lineage. Defaults to true; false omits them for an ablation. */
  includeProvenance?: boolean;
};

export type ExecutionTriageDependencies = {
  makeClient(params: ExecutionTriageParams): Promise<QDashConnection>;
};

export const TRIAGE_BOUNDS = {
  defaultHistoryLimit: 5,
  maxHistoryLimit: 20,
  defaultMaxQids: 8,
  maxQids: 24,
  maxHistoryParameters: 10,
  /** Lineage reads per qubit, for its newest upstream resonator and qubit parameters. */
  lineagePerQid: 2,
  lineageNodes: 10,
  /** Flagged tasks per qubit whose input lineage is traced from their activity. */
  activityLineagePerQid: 3,
  activityLineageDepth: 4,
  activityLineageNodes: 12,
} as const;

/** Parameters whose newest version's lineage is traced, in this order. */
const LINEAGE_PARAMETERS = ["resonator_frequency", "readout_frequency", "qubit_frequency", "coarse_qubit_frequency"];

const PROVENANCE_DISABLED_REASON = "Disabled for this diagnosis (includeProvenance=false).";

type Part<T extends object> =
  | (T & { status: "ok" })
  | { status: "failed"; error: string }
  | { status: "not_applicable" | "not_configured"; reason: string };

type VersionSummary = {
  version: number;
  value: QDashApi.ParameterVersionResponseValue;
  unit?: string;
  error?: number;
  valid_from?: string | null;
  execution_id: string;
  task_id: string;
  task_name?: string;
  entity_id: string;
};

/** A failed read names its parameter, so the error stays attributable in the compact output. */
type ParameterHistory =
  | { status: "failed"; parameter_name: string; error: string }
  | Part<{
      parameter_name: string;
      total_versions: number;
      versions: VersionSummary[];
      /** Versions the server returned for another chip, dropped here. */
      dropped_other_chip?: number;
      /** The newest version's value. */
      latest_value?: QDashApi.ParameterVersionResponseValue;
      /** The second-newest version's value, when there are at least two. */
      previous_value?: QDashApi.ParameterVersionResponseValue;
      /** The second-newest version's own unit, set only when it differs from the newest's. */
      previous_unit?: string;
      /**
       * latest_value - previous_value in the newest version's unit, when both are finite numbers
       * and their units match or convert (Hz to GHz, ns to s, ...).
       */
      delta_from_previous?: number;
    }>;

type LineageSummary = Part<{
  entity_id: string;
  parameter_name: string;
  ancestors: Array<{
    depth: number;
    parameter_name: string;
    qid?: string;
    value: QDashApi.ParameterVersionResponseValue;
    unit?: string;
    task_name?: string;
    task_id: string;
    execution_id: string;
    version: number;
  }>;
  ancestors_omitted?: number;
  activity_count: number;
}>;

/** Which flagged task a lineage belongs to, kept on every outcome so a failure stays attributable. */
type TracedTask = { task_id: string | null; task_name: string; task_status: string };

type InputLineageSummary =
  | (TracedTask & InputLineageResult & { status: "ok" })
  | (TracedTask & { status: "failed"; error: string })
  | (TracedTask & { status: "not_applicable"; reason: string });

type ProvenanceSnapshot = Part<{
  chip_id: string;
  /** Parameters with versions on this chip, and parameters whose read failed. */
  parameter_history: ParameterHistory[];
  /** Parameters read successfully that have no version on this chip. */
  missing_parameters?: string[];
  lineage: LineageSummary[];
  /** Per flagged task: the parameters it used, traced back to the tasks that produced them. */
  input_lineage: InputLineageSummary[];
}>;

type QidContext = QidTree & {
  provenance: ProvenanceSnapshot;
  figure_handles: FigureHandle[];
};

type WiringEntry = AttenuationEntry & { anomaly: boolean };

type WiringPart = Part<{
  common_control_total_db?: number;
  common_readout_send_total_db?: number;
  entries: WiringEntry[];
  note: string;
}>;

type CooldownContext = Part<{
  cooldown_id: string;
  cryo_id: string;
  started_at: string;
  ended_at: string | null;
  wiring: WiringPart;
}>;

export type ExecutionTriageContext = {
  execution: {
    execution_id: string;
    chip_id: string | null;
    name: string;
    status: string;
    start_at: string | null;
    end_at: string | null;
    task_count: number;
  };
  flagged_qids: string[];
  qids_omitted: string[];
  qubits: QidContext[];
  cooldown: CooldownContext;
  links: Record<string, string>;
  next_steps: string[];
};

function clampInteger(value: number | undefined, fallback: number, max: number): number {
  if (value === undefined || !Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(1, Math.trunc(value)));
}

function summarizeVersion(version: QDashApi.ParameterVersionResponse): VersionSummary {
  return {
    version: version.version,
    value: version.value,
    ...(version.unit ? { unit: version.unit } : {}),
    ...(version.error !== undefined ? { error: version.error } : {}),
    valid_from: version.valid_from ?? null,
    execution_id: version.execution_id,
    task_id: version.task_id,
    ...(version.task_name ? { task_name: version.task_name } : {}),
    entity_id: version.entity_id,
  };
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/** Each convertible unit's factor to its base unit (Hz or s); units outside a table never convert. */
const UNIT_FACTORS: ReadonlyArray<Readonly<Record<string, number>>> = [
  { Hz: 1, kHz: 1e3, MHz: 1e6, GHz: 1e9 },
  { s: 1, ms: 1e-3, us: 1e-6, µs: 1e-6, μs: 1e-6, ns: 1e-9 },
];

/** How many `to` units one `from` unit is, when both are in one table; 1 for the same unit. */
function unitRatio(from: string | undefined, to: string | undefined): number | undefined {
  if ((from ?? "") === (to ?? "")) return 1;
  if (!from || !to) return undefined;
  const table = UNIT_FACTORS.find((factors) => from in factors && to in factors);
  return table ? table[from] / table[to] : undefined;
}

/**
 * The newest value, the one before it, and their difference, so a reader sees a drift without
 * scanning versions. Values in different units keep their own unit (`previous_unit`), and are
 * subtracted only after converting the previous one to the newest's unit.
 */
function historySummary(
  versions: readonly VersionSummary[],
): Pick<
  Extract<ParameterHistory, { status: "ok" }>,
  "latest_value" | "previous_value" | "previous_unit" | "delta_from_previous"
> {
  const [latest, previous] = versions;
  if (!latest) return {};
  if (!previous) return { latest_value: latest.value };
  const ratio = unitRatio(previous.unit, latest.unit);
  // Two finite numbers can still overflow (1e308 - -1e308), so the difference is checked too.
  const delta =
    ratio !== undefined && isFiniteNumber(latest.value) && isFiniteNumber(previous.value)
      ? latest.value - previous.value * ratio
      : Number.NaN;
  return {
    latest_value: latest.value,
    previous_value: previous.value,
    ...((previous.unit ?? "") !== (latest.unit ?? "") ? { previous_unit: previous.unit ?? "" } : {}),
    ...(Number.isFinite(delta) ? { delta_from_previous: delta } : {}),
  };
}

async function parameterHistory(
  client: QDashConnection,
  chipId: string,
  qid: string,
  parameterName: string,
  limit: number,
): Promise<ParameterHistory> {
  try {
    const response = await client.getParameterHistory({ parameterName, qid, chipId, limit });
    // A server without the chip filter returns every chip: keep only this chip's versions.
    const own = response.versions.filter((version) => version.chip_id === chipId);
    const dropped = response.versions.length - own.length;
    const versions = own.map(summarizeVersion);
    return {
      status: "ok",
      parameter_name: parameterName,
      total_versions: own.length,
      versions,
      ...(dropped > 0 ? { dropped_other_chip: dropped } : {}),
      ...historySummary(versions),
    };
  } catch (error) {
    return { status: "failed", parameter_name: parameterName, error: errorText(error) };
  }
}

async function lineageOf(client: QDashConnection, entityId: string, parameterName: string): Promise<LineageSummary> {
  try {
    const lineage = await client.getProvenanceLineage(entityId);
    const ancestors = lineage.nodes
      .filter((node) => node.node_type === "entity" && node.entity && node.node_id !== lineage.origin.node_id)
      .sort((a, b) => (a.depth ?? 0) - (b.depth ?? 0))
      .flatMap((node) => {
        const entity = node.entity;
        if (!entity) return [];
        return [
          {
            depth: node.depth ?? 0,
            parameter_name: entity.parameter_name,
            ...(entity.qid ? { qid: entity.qid } : {}),
            value: entity.value,
            ...(entity.unit ? { unit: entity.unit } : {}),
            ...(entity.task_name ? { task_name: entity.task_name } : {}),
            task_id: entity.task_id,
            execution_id: entity.execution_id,
            version: entity.version,
          },
        ];
      });
    const shown = ancestors.slice(0, TRIAGE_BOUNDS.lineageNodes);
    return {
      status: "ok",
      entity_id: entityId,
      parameter_name: parameterName,
      ancestors: shown,
      ...(ancestors.length > shown.length ? { ancestors_omitted: ancestors.length - shown.length } : {}),
      activity_count: lineage.nodes.filter((node) => node.node_type === "activity").length,
    };
  } catch (error) {
    return { status: "failed", error: errorText(error) };
  }
}

async function inputLineageOf(
  client: QDashConnection,
  chipId: string,
  executionId: string,
  task: FlaggedTask,
): Promise<InputLineageSummary> {
  const traced: TracedTask = { task_id: task.task_id, task_name: task.name, task_status: task.status };
  if (!task.task_id) {
    return {
      ...traced,
      status: "not_applicable",
      reason: "The task records no task_id, so its activity cannot be looked up.",
    };
  }
  try {
    const lineage = await client.getProvenanceActivityLineage({
      executionId,
      taskId: task.task_id,
      maxDepth: TRIAGE_BOUNDS.activityLineageDepth,
    });
    return {
      ...traced,
      status: "ok",
      ...summarizeInputLineage(lineage, { chipId, executionId, maxInputs: TRIAGE_BOUNDS.activityLineageNodes }),
    };
  } catch (error) {
    if (statusCodeOrStatus(error) === 404) {
      return {
        ...traced,
        status: "not_applicable",
        reason:
          "No provenance activity is recorded for this task (a task run before provenance was recorded, or one that never started).",
      };
    }
    return { ...traced, status: "failed", error: errorText(error) };
  }
}

async function provenanceSnapshot(
  client: QDashConnection,
  chipId: string | null,
  executionId: string,
  qid: string,
  flagged: readonly FlaggedTask[],
  parameters: readonly string[],
  limit: number,
): Promise<ProvenanceSnapshot> {
  if (!chipId) {
    return {
      status: "not_applicable",
      reason:
        "The execution records no chip_id, so no chip-scoped history can be read; an unscoped history would mix chips.",
    };
  }
  const histories = await Promise.all(parameters.map((name) => parameterHistory(client, chipId, qid, name, limit)));
  const newest = new Map<string, string>();
  for (const history of histories) {
    if (history.status === "ok" && history.versions[0])
      newest.set(history.parameter_name, history.versions[0].entity_id);
  }
  const traced = LINEAGE_PARAMETERS.filter((name) => newest.has(name)).slice(0, TRIAGE_BOUNDS.lineagePerQid);
  const lineage = await Promise.all(traced.map((name) => lineageOf(client, newest.get(name) ?? "", name)));
  const inputLineage = await Promise.all(
    flagged
      .slice(0, TRIAGE_BOUNDS.activityLineagePerQid)
      .map((task) => inputLineageOf(client, chipId, executionId, task)),
  );
  // An empty history carries no signal beyond its name; a failed read stays in full so it is reported.
  const shown = histories.filter((history) => history.status !== "ok" || history.versions.length > 0);
  const missing = histories.flatMap((history) =>
    history.status === "ok" && history.versions.length === 0 ? [history.parameter_name] : [],
  );
  return {
    status: "ok",
    chip_id: chipId,
    parameter_history: shown,
    ...(missing.length ? { missing_parameters: missing } : {}),
    lineage,
    input_lineage: inputLineage,
  };
}

/** The cooldown of the chip that covers the execution's start: started before it, not ended before it. */
export function coveringCooldown(
  cooldowns: readonly CooldownResponse[],
  startAt: string | null,
): CooldownResponse | undefined {
  const start = startAt ? Date.parse(startAt) : Number.NaN;
  if (!Number.isFinite(start)) return undefined;
  return cooldowns
    .filter((cooldown) => {
      const began = Date.parse(cooldown.started_at);
      const ended = cooldown.ended_at ? Date.parse(cooldown.ended_at) : Number.POSITIVE_INFINITY;
      return Number.isFinite(began) && began <= start && start <= ended;
    })
    .sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at))[0];
}

function wiringContext(cooldown: CooldownResponse, qids: ReadonlySet<string>): WiringPart {
  const insights = analyzeWiringMarkdown(cooldown.wiring_info?.trim() || undefined);
  if (!insights) {
    return {
      status: "not_configured",
      reason: `Cooldown ${cooldown.cooldown_id} has no wiring table to read attenuation from.`,
    };
  }
  // The wiring table numbers control lines MUX×4 + index; readout lines by MUX.
  const muxes = new Set(
    [...qids]
      .map((qid) => Number(qid))
      .filter(Number.isInteger)
      .map((qid) => String(Math.floor(qid / 4)).padStart(2, "0")),
  );
  const controlAnomalies = new Set(insights.control.anomalies);
  const readoutAnomalies = new Set(insights.readoutSend.anomalies);
  const entries = insights.entries
    .filter((entry) =>
      entry.line === "control" ? entry.qid !== undefined && qids.has(entry.qid) : muxes.has(entry.mux),
    )
    .map((entry) => ({ ...entry, anomaly: controlAnomalies.has(entry) || readoutAnomalies.has(entry) }));
  return {
    status: "ok",
    ...(insights.control.commonTotalDb !== undefined
      ? { common_control_total_db: insights.control.commonTotalDb }
      : {}),
    ...(insights.readoutSend.commonTotalDb !== undefined
      ? { common_readout_send_total_db: insights.readoutSend.commonTotalDb }
      : {}),
    entries,
    note: "Entries for the flagged qubits' control lines and their MUXes' readout lines; anomaly means the total differs from the most common total of that line type. Control rows assume the MUX×4 numbering of the wiring table.",
  };
}

async function cooldownContext(
  client: QDashConnection,
  chipId: string | null,
  startAt: string | null,
  qids: ReadonlySet<string>,
): Promise<CooldownContext> {
  if (!chipId) return { status: "not_applicable", reason: "The execution records no chip_id." };
  let cooldowns: CooldownResponse[];
  try {
    cooldowns = (await client.listCooldowns({ chipId })).cooldowns ?? [];
  } catch (error) {
    return { status: "failed", error: errorText(error) };
  }
  const cooldown = coveringCooldown(cooldowns, startAt);
  if (!cooldown) {
    return {
      status: "not_configured",
      reason:
        cooldowns.length === 0
          ? `No cooldown is configured for chip ${chipId}; cooldown and wiring context is omitted.`
          : `No cooldown of chip ${chipId} covers this execution's start; cooldown and wiring context is omitted.`,
    };
  }
  // The cooldown list leaves the wiring document out; it is read from the cooldown itself.
  let wiring: WiringPart;
  try {
    wiring = wiringContext(await client.getCooldown(cooldown.cooldown_id), qids);
  } catch (error) {
    wiring = { status: "failed", error: errorText(error) };
  }
  return {
    status: "ok",
    cooldown_id: cooldown.cooldown_id,
    cryo_id: cooldown.cryo_id,
    started_at: cooldown.started_at,
    ended_at: cooldown.ended_at,
    wiring,
  };
}

const NEXT_STEPS = [
  "Evaluate each figure handle with qdash_build_qcal_evidence (or qdash_get_task_figures) and then qcal_evaluate with use_examples false, flagged task and its upstream MUX task together.",
  "When provenance.input_lineage traces a flagged task's inputs, inspect a suspect upstream producer by its task_id (qdash_query task_result, or its figures); a producer from an earlier execution means the input was carried over, not re-measured in this run.",
  "For a qubit without a response: check the upstream resonator spectroscopy for a punch-out of its resonator, then an unclaimed candidate or a sibling claiming it (crosstalk or control line), then its chip-scoped history, before calling it DEAD.",
  "To separate a multiplexing effect from the qubit itself, compare a multiplexed and a single-pair measurement of that qubit and candidate.",
];

/** Read and assemble the triage context of one execution. */
export async function buildExecutionTriageContext(
  client: QDashConnection,
  params: ExecutionTriageParams,
  signal?: AbortSignal,
): Promise<ExecutionTriageContext> {
  const parameters = [
    ...new Set(params.historyParameters?.length ? params.historyParameters : DEFAULT_HISTORY_PARAMETERS),
  ].slice(0, TRIAGE_BOUNDS.maxHistoryParameters);
  const historyLimit = clampInteger(
    params.historyLimit,
    TRIAGE_BOUNDS.defaultHistoryLimit,
    TRIAGE_BOUNDS.maxHistoryLimit,
  );
  const maxQids = clampInteger(params.maxQids, TRIAGE_BOUNDS.defaultMaxQids, TRIAGE_BOUNDS.maxQids);
  const includeProvenance = params.includeProvenance !== false;

  const execution = await client.getExecution(params.executionId, signal);
  const tasks = execution.task ?? [];
  const chipId = execution.chip_id ? execution.chip_id : null;
  const groups = flaggedByQid(tasks, params.qid);
  const flaggedQids = [...groups.keys()];
  const shown = flaggedQids.slice(0, maxQids);

  const qubits: QidContext[] = [];
  for (const qid of shown) {
    const tree = buildQidTree(tasks, qid, groups.get(qid) ?? []);
    const provenance: ProvenanceSnapshot = includeProvenance
      ? await provenanceSnapshot(client, chipId, params.executionId, qid, tree.flagged, parameters, historyLimit)
      : { status: "not_applicable", reason: PROVENANCE_DISABLED_REASON };
    qubits.push({ ...tree, provenance, figure_handles: figureHandles(tree) });
  }
  const wiringQids = new Set(qubits.flatMap((qubit) => [qubit.qid, ...qubit.mux.members]));
  const cooldown = await cooldownContext(client, chipId, execution.start_at ?? null, wiringQids);

  return {
    execution: {
      execution_id: params.executionId,
      chip_id: chipId,
      name: execution.name,
      status: execution.status,
      start_at: execution.start_at ?? null,
      end_at: execution.end_at ?? null,
      task_count: tasks.length,
    },
    flagged_qids: flaggedQids,
    qids_omitted: flaggedQids.slice(shown.length),
    qubits,
    cooldown,
    links: qdashObjectLinks(client, { execution_id: params.executionId, ...(chipId ? { chip_id: chipId } : {}) }),
    next_steps: NEXT_STEPS,
  };
}

function formatGhz(value: number): string {
  return `${value.toFixed(4)} GHz`;
}

function formatDelta(delta: number): string {
  const text = Number(delta.toPrecision(6)).toString();
  return delta > 0 ? `+${text}` : text;
}

function historyLine(history: ParameterHistory): string | undefined {
  if (history.status === "failed") {
    return `  history${"parameter_name" in history ? ` ${history.parameter_name}` : ""}: read failed (${history.error})`;
  }
  if (history.status !== "ok") return undefined;
  const latest = history.versions[0];
  if (!latest) return `  history ${history.parameter_name}: no versions on this chip`;
  const unit = latest.unit ? ` ${latest.unit}` : "";
  // The previous value is shown in its own unit; the delta is in the newest's.
  const previousUnit =
    history.previous_unit !== undefined ? (history.previous_unit ? ` ${history.previous_unit}` : "") : unit;
  const previous =
    history.previous_value !== undefined
      ? `; previous ${JSON.stringify(history.previous_value)}${previousUnit}${history.delta_from_previous !== undefined ? `, delta ${formatDelta(history.delta_from_previous)}${unit}` : ""}`
      : "";
  return `  history ${history.parameter_name}: ${history.total_versions} shown, newest ${JSON.stringify(latest.value)}${unit} (v${latest.version}, ${latest.task_name ?? "?"}, execution ${latest.execution_id})${previous}`;
}

function inputLineageLine(entry: InputLineageSummary): string {
  const head = `  input lineage of ${entry.task_name} (task ${entry.task_id ?? "?"}, ${entry.task_status})`;
  if (entry.status !== "ok") return `${head}: ${partReason(entry)}`;
  if (entry.inputs.length === 0) return `${head}: no recorded inputs`;
  const inputs = entry.inputs.map((input) => {
    const unit = input.unit ? ` ${input.unit}` : "";
    const origin = input.same_execution ? "this execution" : `execution ${input.execution_id}`;
    const status = input.producer_status ? `, ${input.producer_status}` : "";
    return `d${input.depth} ${input.parameter_name}=${JSON.stringify(input.value)}${unit} <- ${input.task_name ?? "?"} ${input.task_id} (${origin}${status})`;
  });
  const omitted = entry.inputs_omitted ? `; ${entry.inputs_omitted} more omitted` : "";
  const dropped = entry.dropped_other_chip ? `; ${entry.dropped_other_chip} other-chip node(s) dropped` : "";
  return `${head}: ${inputs.join("; ")}${omitted}${dropped}`;
}

function partReason(part: { status: string; reason?: string; error?: string }): string {
  return part.status === "failed" ? `read failed (${part.error})` : `${part.status.replace("_", " ")}: ${part.reason}`;
}

/** A short summary of the context, followed by its JSON. */
export function triageContextText(context: ExecutionTriageContext): string {
  const { execution } = context;
  const lines = [
    `Execution ${execution.execution_id} (${execution.name}) on chip ${execution.chip_id ?? "unknown"}: status ${execution.status}, ${execution.task_count} tasks.`,
    context.flagged_qids.length === 0
      ? "No failed task or warning in this execution."
      : `Flagged qubits: ${context.flagged_qids.join(", ")}${context.qids_omitted.length ? ` (detail for the first ${context.qubits.length}; omitted: ${context.qids_omitted.join(", ")})` : ""}.`,
  ];
  for (const qubit of context.qubits) {
    lines.push("", `Qubit ${qubit.qid}:`);
    for (const flag of qubit.flagged) {
      const detail =
        flag.flag === "failed"
          ? (flag.message ?? "no message")
          : (flag.warnings ?? []).map((warning) => warning.code).join(", ");
      lines.push(`  ${flag.flag} ${flag.name} (task ${flag.task_id ?? "?"}): ${detail}`);
    }
    if (qubit.upstream.length)
      lines.push(`  upstream: ${qubit.upstream.map((task) => `${task.name}=${task.status}`).join(", ")}`);
    const siblings = qubit.mux.siblings.map((sibling) => {
      const failed = sibling.tasks.filter((task) => task.status === "failed").map((task) => task.name);
      const claim =
        sibling.claimed_frequency_ghz !== undefined ? ` claims ${formatGhz(sibling.claimed_frequency_ghz)}` : "";
      return `${sibling.qid}${failed.length ? ` failed ${failed.join("/")}` : " ok"}${claim}`;
    });
    lines.push(
      `  MUX (${qubit.mux.source}) members ${qubit.mux.members.join(", ")}; siblings: ${siblings.join("; ") || "none"}`,
    );
    if (qubit.mux.unclaimed_candidates) {
      lines.push(
        `  unclaimed resonator candidates: ${qubit.mux.unclaimed_candidates.map((candidate) => `${formatGhz(candidate.frequency_ghz)} (stored on ${candidate.stored_on_qid})`).join(", ") || "none"}`,
      );
    }
    if (qubit.downstream.length)
      lines.push(`  downstream: ${qubit.downstream.map((task) => `${task.name}=${task.status}`).join(", ")}`);
    if (qubit.provenance.status === "ok") {
      for (const history of qubit.provenance.parameter_history) {
        const line = historyLine(history);
        if (line) lines.push(line);
      }
      if (qubit.provenance.missing_parameters) {
        lines.push(`  no history on this chip: ${qubit.provenance.missing_parameters.join(", ")}`);
      }
      for (const entry of qubit.provenance.input_lineage) lines.push(inputLineageLine(entry));
    } else {
      lines.push(`  provenance: ${partReason(qubit.provenance)}`);
    }
    lines.push(
      `  figures: ${qubit.figure_handles.map((figure) => `${figure.role} ${figure.task_name} ${figure.task_id}`).join(", ") || "none"}`,
    );
  }
  const cooldown = context.cooldown;
  lines.push(
    "",
    cooldown.status === "ok"
      ? `Cooldown ${cooldown.cooldown_id} (${cooldown.started_at} – ${cooldown.ended_at ?? "active"}); wiring: ${cooldown.wiring.status === "ok" ? `${cooldown.wiring.entries.filter((entry) => entry.anomaly).length} anomalous line(s) among ${cooldown.wiring.entries.length}` : partReason(cooldown.wiring)}`
      : `Cooldown: ${partReason(cooldown)}`,
    "",
    JSON.stringify(context, null, 2),
  );
  return lines.join("\n");
}

export function registerExecutionTriageTool(
  pi: Pick<ExtensionAPI, "registerTool">,
  deps: ExecutionTriageDependencies,
): void {
  pi.registerTool({
    name: EXECUTION_TRIAGE_TOOL,
    label: "QDash Execution Triage Context",
    description:
      "Read everything a triage of one execution needs in one read-only call: the execution, its failed tasks and tasks with warnings grouped by qubit in run order, and for each flagged qubit its Execution Tree (upstream tasks, MUX siblings with their statuses and the resonator candidates no mapped sibling claimed, downstream skipped or failed tasks), the chip-scoped provenance history and lineage of its key parameters, the input lineage of each flagged task (the parameter versions it used and the upstream tasks, including ones from earlier executions, that produced them), the cooldown wiring around it, and figure handles for the flagged and upstream MUX tasks. Each part reports ok, failed, or why it does not apply.",
    promptSnippet:
      "Gather the Execution Tree, MUX sibling comparison, chip-scoped provenance, wiring, and figure handles of an execution's flagged qubits",
    promptGuidelines: [
      `Start a triage or a diagnosis of an execution's failed or warned qubits with ${EXECUTION_TRIAGE_TOOL}, then evaluate its figure handles with qcal_evaluate.`,
      "Its provenance history is limited to the execution's chip; do not compare it with history read without chipId.",
      "Follow provenance.input_lineage from a flagged task to the upstream producer task_ids it lists; do not search unrelated past executions outside that lineage.",
      "Report a part that failed or is not configured as missing; do not fill it in.",
    ],
    parameters: Type.Object({
      profile: Type.Optional(Type.String({ description: PROFILE_DESCRIPTION })),
      configPath: Type.Optional(Type.String({ description: CONFIG_PATH_DESCRIPTION })),
      useEnv: Type.Optional(Type.Boolean({ description: "Force QDASH_* environment variables instead of a profile." })),
      executionId: Type.String({
        description: "Execution ID, as in qdash_list_executions or a task result's execution_id.",
      }),
      qid: Type.Optional(
        Type.String({ description: "Only this flagged qubit. Omit for every flagged qubit, up to maxQids." }),
      ),
      historyParameters: Type.Optional(
        Type.Array(Type.String(), {
          description: `Parameters whose chip-scoped history is read for each flagged qubit. Defaults to ${DEFAULT_HISTORY_PARAMETERS.join(", ")}.`,
        }),
      ),
      historyLimit: Type.Optional(
        Type.Integer({
          minimum: 1,
          maximum: TRIAGE_BOUNDS.maxHistoryLimit,
          description: `Versions per parameter, newest first. Defaults to ${TRIAGE_BOUNDS.defaultHistoryLimit}.`,
        }),
      ),
      maxQids: Type.Optional(
        Type.Integer({
          minimum: 1,
          maximum: TRIAGE_BOUNDS.maxQids,
          description: `Flagged qubits given in detail. Defaults to ${TRIAGE_BOUNDS.defaultMaxQids}; the rest are listed by ID.`,
        }),
      ),
      includeProvenance: Type.Optional(
        Type.Boolean({
          description:
            "Read the chip-scoped provenance history, lineage and flagged-task input lineage of each flagged qubit. Defaults to true; false skips those reads and marks provenance not applicable, for a diagnosis from the execution alone.",
        }),
      ),
    }),
    async execute(_toolCallId, params: ExecutionTriageParams, signal?: AbortSignal) {
      const client = await deps.makeClient(params);
      const context = await buildExecutionTriageContext(client, params, signal);
      return toTextToolResult(triageContextText(context), context, {
        tool: EXECUTION_TRIAGE_TOOL,
        webBaseUrl: qdashWebBaseUrl(client),
      });
    },
  });
}
