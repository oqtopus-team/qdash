"use client";

import { useEffect, useState } from "react";

import type { ExecutionResponseSummary } from "@/schemas";

import { formatElapsedTime, normalizeUtcInput } from "@/lib/utils/datetime";

interface LiveElapsedTimeInput {
  status?: string | null;
  startAt?: string | null;
  /** The recorded duration; once present it is shown as is and the clock stops. */
  elapsedTime?: string | null;
}

interface LiveElapsedTime {
  /** `H:MM:SS`, or null when there is neither a recorded nor a running duration. */
  display: string | null;
  /** Milliseconds since the start while counting up; null otherwise. */
  elapsedMs: number | null;
  isLive: boolean;
}

const LIVE_STATUSES: ReadonlySet<string> = new Set(["running", "cancelling"]);

function parseStartMs(startAt?: string | null): number {
  return startAt ? Date.parse(normalizeUtcInput(startAt)) : Number.NaN;
}

function isLiveExecution({ status, startAt, elapsedTime }: LiveElapsedTimeInput): boolean {
  return (
    status != null &&
    LIVE_STATUSES.has(status) &&
    !elapsedTime &&
    Number.isFinite(parseStartMs(startAt))
  );
}

/**
 * The execution whose duration is counting up among `executions`: one that is running or
 * cancelling, has a start time, and has no recorded duration yet. When several are, the most
 * recently started one wins. Returns null when none is.
 */
export function pickActiveExecution(
  executions: readonly ExecutionResponseSummary[],
): ExecutionResponseSummary | null {
  let active: ExecutionResponseSummary | null = null;
  let activeStartMs = Number.NEGATIVE_INFINITY;
  for (const execution of executions) {
    const live = isLiveExecution({
      status: execution.status,
      startAt: execution.start_at,
      elapsedTime: execution.elapsed_time,
    });
    if (!live) continue;
    const startMs = parseStartMs(execution.start_at);
    if (startMs > activeStartMs) {
      active = execution;
      activeStartMs = startMs;
    }
  }
  return active;
}

/**
 * The duration of an execution, counting up once a second while it runs and has no recorded
 * `elapsed_time` yet. No timer runs for any other execution.
 */
export function useLiveElapsedTime({
  status,
  startAt,
  elapsedTime,
}: LiveElapsedTimeInput): LiveElapsedTime {
  const isActive = isLiveExecution({ status, startAt, elapsedTime });
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!isActive) return;
    const sync = () => setNow(Date.now());
    // A component mounted before the run started holds its mount time; refresh it right away
    // rather than showing a stale duration until the first tick.
    const immediate = window.setTimeout(sync, 0);
    const interval = window.setInterval(sync, 1000);
    return () => {
      window.clearTimeout(immediate);
      window.clearInterval(interval);
    };
  }, [isActive]);

  if (elapsedTime) return { display: elapsedTime, elapsedMs: null, isLive: false };
  if (!isActive) return { display: null, elapsedMs: null, isLive: false };
  const elapsedMs = Math.max(0, now - parseStartMs(startAt));
  return { display: formatElapsedTime(elapsedMs), elapsedMs, isLive: true };
}
