/** How a segment's batches executed, as the workflow engine recorded it once they had all ended. */
export interface ExecutionRuntime {
  batchesExecuted: number;
  /** The most batches handed out at the same moment, waiting for a worker or executing. */
  peakConcurrency: number | null;
  /** The most batches that executed at the same moment. */
  peakActive: number | null;
  sessionsRecreated: number | null;
  /** Distinct Dask workers that ran a batch at any time, or null when batches ran but none was recorded. */
  workerCount: number | null;
  /** Like `workerCount`, for worker processes. */
  processCount: number | null;
  /** Batches that ran as a Prefect task run of their own. */
  taskRuns: number | null;
  /** Planned calls by how they ended. */
  statusCounts: [status: string, count: number][];
  quarantinedResources: string[];
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function readCount(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

/** How many workers a recorded list names. Batches without any named worker leave it unknown, not 0. */
function readWorkers(value: unknown, batches: number | null): number | null {
  if (!Array.isArray(value)) return null;
  return value.length > 0 || batches === 0 ? value.length : null;
}

/** Reads `note.runtime` field by field; null when the execution recorded none. */
export function readExecutionRuntime(note: unknown): ExecutionRuntime | null {
  const runtime = isRecord(note) ? note.runtime : null;
  if (!isRecord(runtime)) return null;
  const batchesExecuted = readCount(runtime.batches_executed);
  // Another `runtime` note, one of a lab's own say, is not the engine's.
  if (batchesExecuted === null) return null;
  return {
    batchesExecuted,
    peakConcurrency: readCount(runtime.peak_concurrency),
    peakActive: readCount(runtime.peak_active),
    sessionsRecreated: readCount(runtime.sessions_recreated),
    workerCount: readWorkers(runtime.worker_ids, batchesExecuted),
    processCount: readWorkers(runtime.worker_pids, batchesExecuted),
    taskRuns: readCount(runtime.task_runs),
    statusCounts: isRecord(runtime.status_counts)
      ? Object.entries(runtime.status_counts).flatMap(([status, value]) => {
          const count = readCount(value);
          return count ? [[status, count] as [string, number]] : [];
        })
      : [],
    quarantinedResources: Array.isArray(runtime.quarantined_resources)
      ? runtime.quarantined_resources.filter(
          (resource): resource is string => typeof resource === "string",
        )
      : [],
  };
}
