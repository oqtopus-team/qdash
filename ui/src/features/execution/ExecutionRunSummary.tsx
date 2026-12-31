import { LoaderCircle } from "lucide-react";

import { AnimatedNumber, AnimatedText } from "@/components/ui/AnimatedNumber";
import { QubitTile } from "@/components/ui/QubitTile";
import { isExecutionInProgress, isExecutionTerminal } from "@/lib/executionStatus";

import { useLiveElapsedTime } from "./useLiveElapsedTime";

interface SummaryTask {
  name?: string | null;
  qid?: string | null;
  status?: string | null;
}

interface ExecutionRunSummaryProps {
  status?: string | null;
  tasks: SummaryTask[];
  /** When the run started; while it runs, the time since then counts up. */
  startAt?: string | null;
  /** The recorded duration; once present the run is no longer timed live. */
  elapsedTime?: string | null;
  className?: string;
}

/** The most targets the line names for the task being measured; the rest are counted. */
const SHOWN_TARGETS = 3;

/**
 * One line that says how far an in-flight execution has got: how many tasks have finished and
 * which one is being measured now, or that the run is waiting to start or being cancelled. When
 * several tasks run in parallel, it says how many are active and names the first one, with the
 * targets that task measures now and how many other tasks run beside it. There
 * is no total and no bar on purpose: a flow registers tasks as it goes, so a denominator would
 * shrink the apparent progress each time new tasks appear. Renders nothing once the execution has
 * finished, since the task list then tells the story.
 *
 * The elapsed time sits outside the status region so screen readers do not announce it every
 * second.
 */
export function ExecutionRunSummary({
  status,
  tasks,
  startAt,
  elapsedTime,
  className = "",
}: ExecutionRunSummaryProps) {
  const elapsed = useLiveElapsedTime({ status, startAt, elapsedTime });
  if (!isExecutionInProgress(status)) return null;

  const done = tasks.filter((task) => isExecutionTerminal(task.status)).length;
  const running = tasks.filter((task) => task.status === "running");
  const current = running[0];
  const active = running.length;
  // The targets the first running task measures now (one batch runs a task on several).
  const targets = running
    .filter((task) => task.name === current?.name)
    .flatMap((task) => (task.qid ? [task.qid] : []));
  const shownTargets = targets.slice(0, SHOWN_TARGETS);
  const hiddenTargets = targets.length - shownTargets.length;
  const otherTasks = new Set(
    running.filter((task) => task.name !== current?.name).map((task) => task.name || "a task"),
  ).size;

  let headline: string;
  if (status === "cancelling") headline = "Cancelling";
  else if (status === "running") headline = "Running";
  else headline = "Waiting to start";

  return (
    <div
      className={`flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg bg-base-200/60 p-3 text-sm ${className}`}
    >
      <LoaderCircle
        className="h-4 w-4 shrink-0 animate-spin text-primary motion-reduce:animate-none"
        aria-hidden="true"
      />
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1" role="status">
        <span className="font-medium">{headline}</span>
        {done > 0 && (
          <AnimatedText
            label={`· ${done} task${done === 1 ? "" : "s"} done`}
            className="text-base-content/60"
          >
            · <AnimatedNumber value={done} />
            {done === 1 ? " task done" : " tasks done"}
          </AnimatedText>
        )}
        {active > 1 && status === "running" && (
          <AnimatedText label={`· ${active} active`} className="text-base-content/60">
            · <AnimatedNumber value={active} /> active
          </AnimatedText>
        )}
        {current && status === "running" && (
          <span className="flex flex-wrap items-center gap-1.5 text-base-content/60">
            · now {current.name || "a task"}
            {shownTargets.map((qid) => (
              <QubitTile key={qid} qid={qid} />
            ))}
            {hiddenTargets > 0 && <span>+{hiddenTargets}</span>}
            {otherTasks > 0 && (
              <span>
                and {otherTasks} other task{otherTasks === 1 ? "" : "s"}
              </span>
            )}
          </span>
        )}
      </span>
      {elapsed.isLive && (
        <span className="tabular-nums text-base-content/60">
          · <span className="sr-only">elapsed </span>
          {elapsed.display}
        </span>
      )}
    </div>
  );
}
