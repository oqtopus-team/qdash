import { qubitHref } from "@/components/layout/command-palette/qubitJump";
import type {
  ExecutionTriageResponse,
  ExecutionTriagesResponse,
  ExecutionTriageUsage,
  RunTriageStatus,
} from "@/schemas";

/** How a read-only AI diagnosis of an execution is labeled, by its status. */
export const EXECUTION_TRIAGE_STATUS: Record<RunTriageStatus, { label: string; badge: string }> = {
  pending: { label: "Pending", badge: "badge-ghost" },
  evaluating_gate: { label: "Diagnosing", badge: "badge-info" },
  running: { label: "Diagnosing", badge: "badge-info" },
  skipped_clean: { label: "Nothing to triage", badge: "badge-success" },
  completed: { label: "Completed", badge: "badge-success" },
  failed: { label: "Failed", badge: "badge-error" },
};

const ACTIVE: ReadonlySet<RunTriageStatus> = new Set(["pending", "evaluating_gate", "running"]);

/** Polling interval while a diagnosis may still change. */
export const EXECUTION_TRIAGE_POLL_MS = 3_000;

export function executionTriageStatus(triage: ExecutionTriageResponse): RunTriageStatus {
  return triage.status ?? "pending";
}

/** Whether a diagnosis may still change, so its reader keeps polling. */
export function executionTriageActive(triage: ExecutionTriageResponse | null | undefined): boolean {
  return triage != null && ACTIVE.has(executionTriageStatus(triage));
}

/**
 * Whether any diagnosis of an execution may still change. `latest` is read on its own, so a
 * whole-execution diagnosis older than every listed one still counts.
 */
export function anyExecutionTriageActive(data: ExecutionTriagesResponse | undefined): boolean {
  return (
    executionTriageActive(data?.latest) || (data?.evaluations?.some(executionTriageActive) ?? false)
  );
}

/** The newest diagnosis of exactly this qubit and task result, if any. */
export function latestScopedTriage(
  data: ExecutionTriagesResponse | undefined,
  qid: string,
  taskId: string,
): ExecutionTriageResponse | null {
  return data?.evaluations?.find((item) => item.qid === qid && item.task_id === taskId) ?? null;
}

/** The report page of one diagnosis. */
export function executionDiagnosisHref(evaluationId: string): string {
  return `/evaluations/executions/${encodeURIComponent(evaluationId)}`;
}

/** The page of one task result. */
export function taskResultHref(taskId: string): string {
  return `/task-results/${encodeURIComponent(taskId)}`;
}

/** A task's knowledge page (its task.md). */
export function knowledgeHref(taskName: string): string {
  return `/knowledge/${encodeURIComponent(taskName)}`;
}

/** The qubit page of a qubit on the chip; null for a coupling, which has no such page. */
export function qubitPageHref(chipId: string, qid: string): string | null {
  return /^\d+$/.test(qid) ? qubitHref(chipId, qid) : null;
}

/** What part of the execution a diagnosis covered, for a list row. */
export function executionTriageScopeLabel(triage: ExecutionTriageResponse): string {
  if (triage.task_id) return `Task ${triage.task_id}`;
  if (triage.qid) return `Qubit ${triage.qid}`;
  return "Whole execution";
}

/** The first non-empty line of a summary that is not a heading or a table rule, for a preview. */
export function executionTriageSummaryPreview(summary: string | null | undefined): string | null {
  if (!summary) return null;
  for (const raw of summary.split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || /^\|?[\s:|-]+\|?$/.test(line)) continue;
    if (line.startsWith("|")) {
      const cells = line
        .split("|")
        .map((cell) => cell.trim())
        .filter(Boolean);
      // The table header names the columns; a data row says what the Agent found.
      if (cells[0] === "Qubit") continue;
      return cells.join(" · ");
    }
    return line;
  }
  return null;
}

/** "Provenance: On" or "Provenance: Off" when the diagnosis recorded the choice, else null. */
export function provenanceLabel(triage: ExecutionTriageResponse): string | null {
  if (triage.include_provenance == null) return null;
  return triage.include_provenance ? "Provenance: On" : "Provenance: Off";
}

/** How long a diagnosis's Agent turn ran: "850ms", "24.3s", "1m 12s", "1h 5m". */
export function formatDiagnosisDuration(ms: number | null | undefined): string | null {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1_000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1_000).toFixed(1)}s`;
  const totalSeconds = Math.round(ms / 1_000);
  const hours = Math.floor(totalSeconds / 3_600);
  const minutes = Math.floor((totalSeconds % 3_600) / 60);
  const seconds = totalSeconds % 60;
  return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m ${seconds}s`;
}

function withoutTrailingZero(value: string): string {
  return value.endsWith(".0") ? value.slice(0, -2) : value;
}

/** A token count at a glance: "950", "18.4k", "1.2M". */
export function formatTokenCount(count: number): string {
  if (count < 1_000) return String(count);
  if (count < 1_000_000) return `${withoutTrailingZero((count / 1_000).toFixed(1))}k`;
  return `${withoutTrailingZero((count / 1_000_000).toFixed(1))}M`;
}

/** A cost in US dollars, with enough digits that a cheap turn does not show as $0.00. */
export function formatCostUsd(cost: number): string {
  return `$${cost < 0.01 ? cost.toFixed(4) : cost.toFixed(2)}`;
}

/** "18.4k tokens": the turn's total. */
export function diagnosisTokensLabel(usage: ExecutionTriageUsage): string {
  return `${formatTokenCount(usage.total_tokens)} tokens`;
}

/**
 * The turn's tokens by kind, and its cost when reported, one per line for a tooltip.
 *
 * Pi reports only uncached input in `input_tokens` and cached input apart, so the input line
 * shows the total the model read, with the uncached and cached parts after it.
 */
export function diagnosisUsageDetail(usage: ExecutionTriageUsage): string {
  const count = (value: number) => value.toLocaleString("en-US");
  const cacheRead = usage.cache_read_tokens ?? null;
  const cacheWrite = usage.cache_write_tokens ?? null;
  const cached = cacheRead != null || cacheWrite != null;
  const input = cached
    ? `Input: ${count(usage.input_tokens + (cacheRead ?? 0) + (cacheWrite ?? 0))} (${[
        `${count(usage.input_tokens)} uncached`,
        cacheRead != null ? `${count(cacheRead)} cache read` : null,
        cacheWrite != null ? `${count(cacheWrite)} cache write` : null,
      ]
        .filter(Boolean)
        .join(", ")})`
    : `Input: ${count(usage.input_tokens)}`;
  return [
    input,
    `Output: ${count(usage.output_tokens)}`,
    `Total: ${count(usage.total_tokens)}`,
    usage.cost_usd != null ? `Cost: ${formatCostUsd(usage.cost_usd)}` : null,
  ]
    .filter(Boolean)
    .join("\n");
}
