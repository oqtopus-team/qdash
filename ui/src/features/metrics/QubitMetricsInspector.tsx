import { GitBranch, History, Keyboard, X } from "lucide-react";

import { AppLink } from "@/components/ui/AppLink";
import { LineageButton } from "@/features/provenance/ParameterLineageDialog";

import { MetricInspectorFigure } from "./MetricInspectorFigure";
import type { MetricValue } from "./QubitMetricsGrid";

interface QubitMetricsInspectorProps {
  chipId: string;
  qid: string;
  title: string;
  metricKey: string;
  unit: string;
  /** The qubit's value, or null when the qubit has no data for this metric. */
  metric: MetricValue | null;
  muxId: number | null;
  onOpenHistory: () => void;
  onClose: () => void;
}

/** Formats a value with its stddev and unit, as the grid's history dialog does. */
export function formatMetricValue(metric: MetricValue | null, unit: string): string {
  if (metric?.value == null) return "No data";
  const stddev = metric.stddev != null ? ` ± ${metric.stddev.toFixed(4)}` : "";
  return `${metric.value.toFixed(4)}${stddev} ${unit}`;
}

/**
 * Side panel for the qubit selected on the metrics canvas. It stays open while the arrow keys
 * step the selection, so neighboring qubits can be compared without reopening a dialog.
 */
export function QubitMetricsInspector({
  chipId,
  qid,
  title,
  metricKey,
  unit,
  metric,
  muxId,
  onOpenHistory,
  onClose,
}: QubitMetricsInspectorProps) {
  const hasValue = metric?.value != null;

  return (
    <aside
      aria-label={`Qubit ${qid} inspector`}
      className="flex flex-col gap-4 rounded-box border border-base-300 bg-base-100 p-4"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="badge badge-primary font-medium tabular-nums">Q{qid}</span>
          {muxId !== null && (
            <span className="badge badge-ghost badge-sm tabular-nums">MUX {muxId}</span>
          )}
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

      <div className="space-y-1">
        <h3 className="text-xs font-medium text-base-content/60">{title}</h3>
        <p
          className={`text-lg font-medium tabular-nums ${hasValue ? "" : "text-base-content/50"}`}
          data-testid="inspector-value"
        >
          {formatMetricValue(metric, unit)}
        </p>
      </div>

      <MetricInspectorFigure metric={metric} figureId={qid} />

      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-sm" onClick={onOpenHistory}>
          <History data-icon="inline-start" aria-hidden="true" />
          History
        </button>
        <LineageButton target={{ parameterName: metricKey, qid, chipId }} className="btn btn-sm">
          <GitBranch data-icon="inline-start" aria-hidden="true" />
          Lineage
        </LineageButton>
        <AppLink href={`/chip/${chipId}/qubit/${qid}`} className="btn btn-primary btn-sm">
          Details
        </AppLink>
      </div>

      <p className="flex items-center gap-1.5 text-xs text-base-content/60">
        <Keyboard className="size-3.5 shrink-0" aria-hidden="true" />
        Arrow keys to step between qubits
      </p>
    </aside>
  );
}
