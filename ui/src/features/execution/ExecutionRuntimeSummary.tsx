import { useId, useMemo } from "react";

import { Info, TriangleAlert } from "lucide-react";

import { isExecutionInProgress } from "@/lib/executionStatus";

import { type ExecutionRuntime, readExecutionRuntime } from "./executionRuntimeNote";

const NOT_RECORDED = "Not recorded";

function Fact({ label, value, hint }: { label: string; value: number | null; hint: string }) {
  return (
    <div title={hint}>
      <dt className="text-xs text-base-content/60">{label}</dt>
      <dd className="text-sm font-medium tabular-nums">{value ?? NOT_RECORDED}</dd>
    </div>
  );
}

function RuntimeFacts({ runtime }: { runtime: ExecutionRuntime }) {
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
      <Fact
        label="Batches executed"
        value={runtime.batchesExecuted}
        hint="Groups of tasks measured together; one batch can hold many tasks"
      />
      <Fact
        label="Peak batches in flight"
        value={runtime.peakConcurrency}
        hint="The most batches handed out at the same moment, waiting for a worker or executing"
      />
      <Fact
        label="Peak batches executing"
        value={runtime.peakActive}
        hint="The most batches that executed at the same moment"
      />
      {runtime.workerCount === null && runtime.processCount !== null ? (
        <Fact
          label="Distinct processes over time"
          value={runtime.processCount}
          hint="Every worker process that ran at least one batch; the peaks tell how many worked at once"
        />
      ) : (
        <Fact
          label="Distinct workers over time"
          value={runtime.workerCount}
          hint="Every worker that ran at least one batch; the peaks tell how many worked at once"
        />
      )}
      <Fact
        label="Prefect task runs"
        value={runtime.taskRuns}
        hint="Batches that ran as a Prefect task run of their own"
      />
      <Fact
        label="Sessions recreated"
        value={runtime.sessionsRecreated}
        hint="How often the backend sessions were set up again between batches"
      />
      {runtime.statusCounts.length > 0 && (
        <div className="col-span-2" title="Every planned call on every target, by how it ended">
          <dt className="text-xs text-base-content/60">Planned calls</dt>
          <dd className="text-sm font-medium tabular-nums">
            {runtime.statusCounts.map(([status, count]) => `${count} ${status}`).join(" · ")}
          </dd>
        </div>
      )}
    </dl>
  );
}

interface ExecutionRuntimeSummaryProps {
  status?: string | null;
  note?: Record<string, unknown> | null;
}

/**
 * How the engine's batches and workers carried out a segment. The engine records this once, after
 * the last batch, so while the execution runs it says that nothing is known instead of deriving
 * workers from the number of active tasks. Renders nothing for an ended execution that recorded
 * none, such as one from before the engine did.
 */
export function ExecutionRuntimeSummary({ status, note }: ExecutionRuntimeSummaryProps) {
  const headingId = useId();
  const runtime = useMemo(() => readExecutionRuntime(note), [note]);
  const inProgress = isExecutionInProgress(status);

  if (!runtime) {
    return inProgress ? (
      <p
        role="note"
        className="flex items-start gap-2 text-xs text-base-content/60"
        data-testid="runtime-unavailable"
      >
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        Live batch and worker telemetry is unavailable while this execution runs. Active tasks are
        not workers: one batch can measure many tasks at once.
      </p>
    ) : null;
  }
  const { quarantinedResources } = runtime;
  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 rounded-box border border-base-300 bg-base-100 p-4"
    >
      <h2 id={headingId} className="text-sm font-medium">
        {/* The engine records the summary shortly before the execution takes its final status. */}
        Segment Summary ({inProgress ? "batches ended" : status})
      </h2>
      <RuntimeFacts runtime={runtime} />
      {quarantinedResources.length > 0 && (
        <div role="alert" className="alert alert-warning alert-soft text-sm">
          <TriangleAlert className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 wrap-anywhere">
            {quarantinedResources.length} quarantined{" "}
            {quarantinedResources.length === 1 ? "resource" : "resources"}:{" "}
            <span className="font-mono text-xs">{quarantinedResources.join(", ")}</span>. Calls that
            still needed {quarantinedResources.length === 1 ? "it" : "them"} did not run.
          </span>
        </div>
      )}
    </section>
  );
}
