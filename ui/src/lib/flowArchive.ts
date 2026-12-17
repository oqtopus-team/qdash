import type { QueryClient } from "@tanstack/react-query";

import { getListFlowsQueryKey } from "@/client/flow/flow";

/** What archiving does, shown in every archive confirmation. */
export const ARCHIVE_EXPLANATION =
  "Archived workflows become read-only and are hidden from the active list. You can still " +
  "view them and restore them later. Active cron schedules are paused and scheduled one-time " +
  "runs are cancelled automatically.";

/** The message for a workflow edit that is refused because the workflow is archived. */
export const ARCHIVED_READ_ONLY_REASON = "This workflow is archived. Restore it to make changes.";

export function workflowCount(count: number): string {
  return `${count} ${count === 1 ? "workflow" : "workflows"}`;
}

/** Refresh every list, document and schedule view that shows these flows' archive state. */
export function invalidateArchivedFlows(
  queryClient: QueryClient,
  names: readonly string[],
): Promise<unknown> {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ["flows"] }),
    queryClient.invalidateQueries({ queryKey: getListFlowsQueryKey() }),
    queryClient.invalidateQueries({ queryKey: ["flow-schedules"] }),
    ...names.map((name) => queryClient.invalidateQueries({ queryKey: ["flow", name] })),
  ]);
}

/**
 * A toast line for the schedules an archive stopped (cron schedules paused plus one-time runs
 * cancelled), or null when none were.
 */
export function pausedSchedulesMessage(paused: number): string | null {
  if (paused <= 0) return null;
  return `Stopped ${paused} ${paused === 1 ? "schedule" : "schedules"}`;
}
