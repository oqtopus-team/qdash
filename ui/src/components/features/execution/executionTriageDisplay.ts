import type { ExecutionTriageResponse, ExecutionTriagesResponse, RunTriageStatus } from "@/schemas";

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
