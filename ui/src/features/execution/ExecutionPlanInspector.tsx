import { X } from "lucide-react";

import type { PlanExclusion } from "./executionTargetPlan";

interface ExecutionPlanInspectorProps {
  isCoupling: boolean;
  entityId: string;
  exclusions: readonly PlanExclusion[];
  /** The plan selected the entity, in one direction of a coupling at least. */
  isSelected: boolean;
  onClose: () => void;
}

/** Side panel for a qubit or coupling the target plan names but the selected call has no result of. */
export function ExecutionPlanInspector({
  isCoupling,
  entityId,
  exclusions,
  isSelected,
  onClose,
}: ExecutionPlanInspectorProps) {
  return (
    <aside
      aria-label={`${isCoupling ? "Coupling" : "Qubit"} ${entityId} inspector`}
      className="min-w-0 space-y-4 rounded-box border border-base-300 bg-base-100 p-4"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="badge badge-primary font-medium tabular-nums">
            {isCoupling ? entityId : `Q${entityId}`}
          </span>
          <span className={`badge badge-sm ${isSelected ? "badge-info" : "badge-outline"}`}>
            {isSelected ? "selected" : "excluded"}
          </span>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close inspector"
          onClick={onClose}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>
      <p className="text-xs text-base-content/70">
        {isSelected
          ? "The target plan selected this target, but this call has no result on it."
          : "The target plan left this target out, so the step did not run on it."}
      </p>
      {exclusions.length > 0 && (
        <dl className="space-y-2 text-xs">
          {exclusions.map(({ target, reason }) => (
            <div key={`${target}:${reason}`}>
              <dt className="text-base-content/60">
                {isCoupling ? `Why ${target} was excluded` : "Why it was excluded"}
              </dt>
              <dd className="font-medium wrap-anywhere">{reason}</dd>
            </div>
          ))}
        </dl>
      )}
    </aside>
  );
}
