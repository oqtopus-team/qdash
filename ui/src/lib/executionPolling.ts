import type { ExecutionGroupItem } from "@/schemas";

import {
  isExecutionInProgress,
  isExecutionTerminal,
  isTaskResultTerminal,
} from "@/lib/executionStatus";

/*
 * How often execution screens poll. An execution in flight changes every few seconds; a list
 * or lock with none settles, so it is checked slowly enough not to load the API while a tab
 * sits open. Background tabs never poll (TanStack Query's default).
 */
const ACTIVE_EXECUTION_POLL_MS = 5_000;
const IDLE_EXECUTION_LIST_POLL_MS = 30_000;
const LOCKED_POLL_MS = 3_000;
const UNLOCKED_POLL_MS = 15_000;

type Status = string | null | undefined;

/** Poll a list fast while any of its executions is in flight, slowly otherwise. */
export function executionListPollInterval(statuses: Iterable<Status>): number {
  for (const status of statuses) {
    if (isExecutionInProgress(status)) return ACTIVE_EXECUTION_POLL_MS;
  }
  return IDLE_EXECUTION_LIST_POLL_MS;
}

/** Poll one execution until it ends; a terminal execution does not change again. */
export function executionDetailPollInterval(status: Status): number | false {
  return isExecutionTerminal(status) ? false : ACTIVE_EXECUTION_POLL_MS;
}

/** Poll one loaded task result until it ends; one that could not be loaded is left alone. */
export function taskResultPollInterval(status: Status): number | false {
  return status == null || isTaskResultTerminal(status) ? false : ACTIVE_EXECUTION_POLL_MS;
}

/** Poll the project lock fast while it is held, so its release shows promptly. */
export function lockStatusPollInterval(locked: boolean | undefined): number {
  return locked ? LOCKED_POLL_MS : UNLOCKED_POLL_MS;
}

/** Statuses of every execution a grouped list page carries, collapsed rows included. */
export function groupedExecutionStatuses(items: readonly ExecutionGroupItem[]): Status[] {
  return items.flatMap((item) => [
    ...(item.execution ? [item.execution.status] : []),
    ...(item.children ?? []).map((child) => child.execution.status),
    ...(item.runs ?? []).flatMap((run) => (run.executions ?? []).map((e) => e.status)),
    ...(item.nested_agent_sessions ?? []).flatMap((group) =>
      (group.children ?? []).map((child) => child.execution.status),
    ),
  ]);
}
