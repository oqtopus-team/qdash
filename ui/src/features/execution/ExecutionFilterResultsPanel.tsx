import { useId } from "react";

import { filterResultText } from "@/lib/filterResult";

import type { StepFilterResult } from "./executionFilterResults";
import { ExcludedReasons, TargetList } from "./ExecutionTargetPlanPanel";
import { conditionText } from "./workflowOverview";
import { WorkflowStepIcon } from "./WorkflowStepIcon";

function FilterResult({ result }: { result: StepFilterResult }) {
  const { stepKey, condition, counts, eligible, excluded, pending } = result;
  const source = [condition.source_key, condition.source_call_id].filter(Boolean).join(".");
  return (
    <li className="space-y-3 rounded-box border border-base-300 p-4">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <WorkflowStepIcon kind="filter" className="text-base-content/60" />
        <h3 className="min-w-0 text-sm font-medium wrap-anywhere">{stepKey}</h3>
        <span className="min-w-0 text-xs text-base-content/60 wrap-anywhere">
          <span className="font-mono">{conditionText(condition)}</span>, reads{" "}
          <span className="font-mono">{source}</span>
        </span>
        <span className="ml-auto text-xs tabular-nums">{filterResultText(counts)}</span>
      </div>
      {eligible.length > 0 && (
        <section>
          <h4 className="mb-1 text-xs text-base-content/60">Passed ({eligible.length})</h4>
          <TargetList label={`${stepKey} passed qubits`} targets={eligible} />
        </section>
      )}
      {excluded.length > 0 && (
        <section>
          <h4 className="mb-1 text-xs text-base-content/60">Excluded ({counts.excluded_count})</h4>
          <ExcludedReasons stepKey={stepKey} excluded={excluded} />
        </section>
      )}
      {pending.length > 0 && (
        <section>
          <h4 className="mb-1 text-xs text-base-content/60">
            Undecided when the run ended ({pending.length})
          </h4>
          <TargetList label={`${stepKey} undecided qubits`} targets={pending} />
        </section>
      )}
    </li>
  );
}

/** What each filter of the execution decided and why; nothing for an execution without one. */
export function ExecutionFilterResultsPanel({ results }: { results: readonly StepFilterResult[] }) {
  const headingId = useId();
  if (results.length === 0) return null;
  return (
    <section aria-labelledby={headingId} className="card bg-base-100 p-6">
      <h2 id={headingId} className="text-sm font-medium">
        Filter results
      </h2>
      <p className="mt-1 mb-3 text-xs text-base-content/60">
        Which qubits went on to the later steps. An excluded qubit skips them, which is no failure.
      </p>
      <ul className="space-y-2">
        {results.map((result) => (
          <FilterResult key={result.stepKey} result={result} />
        ))}
      </ul>
    </section>
  );
}
