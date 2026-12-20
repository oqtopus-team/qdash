import { GitBranch, History, Keyboard, X } from "lucide-react";

import { LineageButton } from "@/features/provenance/ParameterLineageDialog";

import type { MetricValue } from "./CouplingMetricsGrid";
import { MetricInspectorFigure } from "./MetricInspectorFigure";
import { formatMetricValue } from "./QubitMetricsInspector";

interface CouplingMetricsInspectorProps {
  chipId: string;
  couplingId: string;
  title: string;
  metricKey: string;
  unit: string;
  /** The coupling's value, or null when the metric has none for it. */
  metric: MetricValue | null;
  onOpenHistory: () => void;
  onClose: () => void;
}

/**
 * Side panel for the coupling selected on the metrics canvas. It stays open while the arrow
 * keys step the selection, so neighboring couplings can be compared without a dialog.
 */
export function CouplingMetricsInspector({
  chipId,
  couplingId,
  title,
  metricKey,
  unit,
  metric,
  onOpenHistory,
  onClose,
}: CouplingMetricsInspectorProps) {
  const hasValue = metric?.value != null;

  return (
    <aside
      aria-label={`Coupling ${couplingId} inspector`}
      className="flex flex-col gap-4 rounded-box border border-base-300 bg-base-100 p-4"
    >
      <div className="flex items-start justify-between gap-2">
        <span className="badge badge-primary font-medium tabular-nums">
          {couplingId.replace("-", " → ")}
        </span>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close inspector"
          onClick={onClose}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      <div className="space-y-1">
        <h3 className="text-xs font-medium text-base-content/60">{title}</h3>
        <p
          className={`text-lg font-medium tabular-nums ${hasValue ? "" : "text-base-content/50"}`}
          data-testid="inspector-value"
        >
          {formatMetricValue(metric, unit)}
        </p>
      </div>

      <MetricInspectorFigure metric={metric} figureId={couplingId} />

      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-sm" onClick={onOpenHistory}>
          <History data-icon="inline-start" aria-hidden="true" />
          History
        </button>
        <LineageButton
          target={{ parameterName: metricKey, qid: couplingId, chipId }}
          className="btn btn-sm"
        >
          <GitBranch data-icon="inline-start" aria-hidden="true" />
          Lineage
        </LineageButton>
      </div>

      <p className="flex items-center gap-1.5 text-xs text-base-content/60">
        <Keyboard className="size-3.5 shrink-0" aria-hidden="true" />
        Arrow keys to step between couplings
      </p>
    </aside>
  );
}
