import type { FilterResultSummary, StepCondition } from "@/schemas";

import { isRecord } from "./executionRuntimeNote";
import {
  compareTargetId,
  type ExcludedReasonGroup,
  isText,
  readExcluded,
} from "./executionTargetPlan";

/** What one filter of an execution decided, qubit by qubit. */
export interface StepFilterResult {
  stepKey: string;
  condition: StepCondition;
  counts: FilterResultSummary;
  eligible: string[];
  /** Largest group first. */
  excluded: ExcludedReasonGroup[];
  /** Qubits it never decided on, because the run ended first. */
  pending: string[];
}

const readTargets = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter(isText).sort(compareTargetId) : [];

function readResult(stepKey: string, record: unknown): StepFilterResult | null {
  if (!isRecord(record) || !Array.isArray(record.input_qids) || !isText(record.source_step)) {
    return null;
  }
  const eligible = readTargets(record.eligible_qids);
  const excluded = readExcluded(record.excluded);
  const pending = readTargets(record.pending_qids);
  return {
    stepKey,
    condition: {
      kind: record.condition === "metric" ? "metric" : "status",
      source_key: record.source_step,
      source_call_id: isText(record.source_call_id) ? record.source_call_id : null,
      metric: isText(record.metric) ? record.metric : null,
      threshold: typeof record.threshold === "number" ? record.threshold : null,
    },
    counts: {
      input_count: readTargets(record.input_qids).length,
      eligible_count: eligible.length,
      excluded_count: excluded.reduce((total, { targets }) => total + targets.length, 0),
      pending_count: pending.length,
    },
    eligible,
    excluded,
    pending,
  };
}

/** Reads `note.filter_results`, one result per filter; empty when the execution recorded none. */
export function readFilterResults(note: unknown): StepFilterResult[] {
  const results = isRecord(note) ? note.filter_results : null;
  if (!isRecord(results)) return [];
  return Object.entries(results).flatMap(([stepKey, record]) => readResult(stepKey, record) ?? []);
}
