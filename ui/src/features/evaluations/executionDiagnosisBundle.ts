/**
 * Readable summaries of a diagnosis's evidence bundle: the triage context the Agent was given
 * (`qdash_build_execution_triage_context`) and its tool trace. The context is free-form JSON
 * from the pi-qdash tool, so every field is read defensively and a missing one is skipped.
 */

import type { ExecutionTriageEvaluationSummary } from "@/schemas";

type Json = Record<string, unknown>;

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown): string | undefined =>
  typeof value === "string" && value ? value : undefined;
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const strings = (value: unknown): string[] =>
  list(value).filter((item): item is string => typeof item === "string");

/** One parameter's chip-scoped history, as the provenance part reported it. */
interface ParameterHistorySummary {
  name: string;
  status: string;
  versions?: number;
  latest?: unknown;
  previous?: unknown;
  /** The previous value's own unit, when it differs from the newest's. */
  previousUnit?: string;
  delta?: number;
  unit?: string;
  error?: string;
}

/** One upstream parameter a flagged task consumed, with the task that produced it. */
export interface InputLineageInput {
  depth: number;
  parameterName: string;
  qid?: string;
  value: unknown;
  unit?: string;
  version?: number;
  /** The producing task; it links to its task result page. */
  taskName?: string;
  taskId?: string;
  executionId?: string;
  sameExecution: boolean;
  producerStatus?: string;
}

/** The input lineage of one flagged task, as the provenance part reported it. */
export interface InputLineageTaskSummary {
  taskId?: string;
  taskName: string;
  taskStatus?: string;
  status: string;
  /** Why the lineage does not apply, or why its read failed. */
  note?: string;
  inputs: InputLineageInput[];
  omitted?: number;
  droppedOtherChip?: number;
}

/** What the triage context held for one flagged qubit. */
export interface QubitContextSummary {
  qid: string;
  flagged: string[];
  provenanceStatus: string;
  /** Why provenance does not apply, or why it failed. */
  provenanceNote?: string;
  parameters: ParameterHistorySummary[];
  missingParameters: string[];
  lineageCount: number;
  inputLineage: InputLineageTaskSummary[];
  figureCount: number;
}

export interface TriageContextSummary {
  /** The execution's chip, for links to the executions of upstream producers. */
  chipId?: string;
  flaggedQids: string[];
  omittedQids: string[];
  cooldown: { status: string; label: string };
  qubits: QubitContextSummary[];
}

function partNote(part: Json): string | undefined {
  return text(part.reason) ?? text(part.error);
}

function parameterSummary(entry: Json): ParameterHistorySummary | null {
  const status = text(entry.status) ?? "unknown";
  if (status !== "ok") {
    return { name: text(entry.parameter_name) ?? "parameter", status, error: partNote(entry) };
  }
  const name = text(entry.parameter_name);
  if (!name) return null;
  const versions = list(entry.versions);
  const newest = isObject(versions[0]) ? versions[0] : undefined;
  return {
    name,
    status,
    versions: typeof entry.total_versions === "number" ? entry.total_versions : versions.length,
    ...(entry.latest_value !== undefined ? { latest: entry.latest_value } : {}),
    ...(entry.previous_value !== undefined ? { previous: entry.previous_value } : {}),
    ...(typeof entry.previous_unit === "string" ? { previousUnit: entry.previous_unit } : {}),
    ...(typeof entry.delta_from_previous === "number" ? { delta: entry.delta_from_previous } : {}),
    ...(text(newest?.unit) ? { unit: text(newest?.unit) } : {}),
  };
}

const count = (value: unknown): number | undefined =>
  typeof value === "number" && value > 0 ? value : undefined;

function lineageInput(entry: Json): InputLineageInput | null {
  const parameterName = text(entry.parameter_name);
  if (!parameterName) return null;
  return {
    depth: typeof entry.depth === "number" ? entry.depth : 0,
    parameterName,
    value: entry.value,
    sameExecution: entry.same_execution === true,
    ...(text(entry.qid) ? { qid: text(entry.qid) } : {}),
    ...(text(entry.unit) ? { unit: text(entry.unit) } : {}),
    ...(typeof entry.version === "number" ? { version: entry.version } : {}),
    ...(text(entry.task_name) ? { taskName: text(entry.task_name) } : {}),
    ...(text(entry.task_id) ? { taskId: text(entry.task_id) } : {}),
    ...(text(entry.execution_id) ? { executionId: text(entry.execution_id) } : {}),
    ...(text(entry.producer_status) ? { producerStatus: text(entry.producer_status) } : {}),
  };
}

function inputLineageSummary(entry: Json): InputLineageTaskSummary {
  const status = text(entry.status) ?? "unknown";
  return {
    taskName: text(entry.task_name) ?? "task",
    status,
    inputs: list(entry.inputs)
      .filter(isObject)
      .flatMap((input) => {
        const summary = lineageInput(input);
        return summary ? [summary] : [];
      }),
    ...(text(entry.task_id) ? { taskId: text(entry.task_id) } : {}),
    ...(text(entry.task_status) ? { taskStatus: text(entry.task_status) } : {}),
    ...(status !== "ok" && partNote(entry) ? { note: partNote(entry) } : {}),
    ...(count(entry.inputs_omitted) ? { omitted: count(entry.inputs_omitted) } : {}),
    ...(count(entry.dropped_other_chip)
      ? { droppedOtherChip: count(entry.dropped_other_chip) }
      : {}),
  };
}

function qubitSummary(qubit: Json): QubitContextSummary | null {
  const qid = text(qubit.qid);
  if (!qid) return null;
  const provenance = isObject(qubit.provenance) ? qubit.provenance : {};
  const status = text(provenance.status) ?? "unknown";
  return {
    qid,
    flagged: list(qubit.flagged)
      .filter(isObject)
      .flatMap((flag) => {
        const name = text(flag.name);
        return name ? [`${text(flag.flag) ?? "flagged"} ${name}`] : [];
      }),
    provenanceStatus: status,
    ...(status !== "ok" && partNote(provenance) ? { provenanceNote: partNote(provenance) } : {}),
    parameters: list(provenance.parameter_history)
      .filter(isObject)
      .flatMap((entry) => {
        const summary = parameterSummary(entry);
        return summary ? [summary] : [];
      }),
    missingParameters: strings(provenance.missing_parameters),
    lineageCount: list(provenance.lineage).length,
    inputLineage: list(provenance.input_lineage).filter(isObject).map(inputLineageSummary),
    figureCount: list(qubit.figure_handles).length,
  };
}

function cooldownSummary(cooldown: unknown): { status: string; label: string } {
  if (!isObject(cooldown)) return { status: "unknown", label: "Not reported" };
  const status = text(cooldown.status) ?? "unknown";
  if (status !== "ok") return { status, label: partNote(cooldown) ?? status.replace("_", " ") };
  const wiring = isObject(cooldown.wiring) ? cooldown.wiring : {};
  const entries = list(wiring.entries).filter(isObject);
  const wiringLabel =
    text(wiring.status) === "ok"
      ? `${entries.filter((entry) => entry.anomaly === true).length} anomalous of ${entries.length} wiring line(s)`
      : (partNote(wiring) ?? "wiring not reported");
  const name = text(cooldown.cooldown_id) ?? "cooldown";
  const cryo = text(cooldown.cryo_id);
  return { status, label: `${name}${cryo ? ` (${cryo})` : ""}; ${wiringLabel}` };
}

/** The triage context as the report page shows it; null when there is none. */
export function summarizeTriageContext(context: unknown): TriageContextSummary | null {
  if (!isObject(context)) return null;
  const chipId = isObject(context.execution) ? text(context.execution.chip_id) : undefined;
  return {
    ...(chipId ? { chipId } : {}),
    flaggedQids: strings(context.flagged_qids),
    omittedQids: strings(context.qids_omitted),
    cooldown: cooldownSummary(context.cooldown),
    qubits: list(context.qubits)
      .filter(isObject)
      .flatMap((qubit) => {
        const summary = qubitSummary(qubit);
        return summary ? [summary] : [];
      }),
  };
}

/** A parameter value at a glance: a number to six significant digits, anything else as JSON. */
export function formatEvidenceValue(value: unknown): string {
  if (typeof value === "number" && Number.isFinite(value))
    return String(Number(value.toPrecision(6)));
  if (typeof value === "string") return value;
  return JSON.stringify(value) ?? "-";
}

/** "+0.05", "-1.2": a signed change. */
export function formatDelta(delta: number): string {
  const shown = formatEvidenceValue(delta);
  return delta > 0 ? `+${shown}` : shown;
}

/** "status SUCCESS · outcome expected · fit reliable", from what qcal_evaluate judged. */
export function evaluationVerdictLabel(
  evaluation: ExecutionTriageEvaluationSummary,
): string | null {
  const parts = [
    evaluation.status ? `status ${evaluation.status}` : null,
    evaluation.outcome ? `outcome ${evaluation.outcome}` : null,
    evaluation.fit_reliability ? `fit ${evaluation.fit_reliability}` : null,
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** The file a bundle downloads as: `diagnosis-<execution_id>-<evaluation_id>.json`. */
export function diagnosisBundleFilename(executionId: string, evaluationId: string): string {
  const safe = (value: string) => value.replace(/[^A-Za-z0-9._-]/g, "_");
  return `diagnosis-${safe(executionId)}-${safe(evaluationId)}.json`;
}
