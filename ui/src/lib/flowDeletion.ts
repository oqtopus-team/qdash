import { getApiErrorMessage } from "@/lib/utils/apiError";

export interface FlowDeletionFailure {
  name: string;
  message: string;
}

export interface FlowDeletionResult {
  deleted: string[];
  failed: FlowDeletionFailure[];
}

export interface FlowBatchResult<T> {
  succeeded: { name: string; result: T }[];
  failed: FlowDeletionFailure[];
}

/**
 * Run one request per flow, one at a time, and collect the outcome of each. One request at a
 * time keeps the load on the API and Prefect bounded, and a failure never stops the rest.
 */
export async function runFlowsSequentially<T>(
  names: readonly string[],
  runOne: (name: string) => Promise<T>,
  onProgress?: (done: number) => void,
): Promise<FlowBatchResult<T>> {
  const succeeded: { name: string; result: T }[] = [];
  const failed: FlowDeletionFailure[] = [];
  for (const [index, name] of names.entries()) {
    try {
      succeeded.push({ name, result: await runOne(name) });
    } catch (error) {
      failed.push({ name, message: getApiErrorMessage(error, "Unknown error") });
    }
    onProgress?.(index + 1);
  }
  return { succeeded, failed };
}

/** Delete flows one at a time through the single-flow endpoint and collect the outcome of each. */
export async function deleteFlowsSequentially(
  names: readonly string[],
  deleteOne: (name: string) => Promise<unknown>,
  onProgress?: (done: number) => void,
): Promise<FlowDeletionResult> {
  const { succeeded, failed } = await runFlowsSequentially(names, deleteOne, onProgress);
  return { deleted: succeeded.map((entry) => entry.name), failed };
}
