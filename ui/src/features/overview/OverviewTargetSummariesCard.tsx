import { ChevronDown } from "lucide-react";

import { Card } from "@/components/ui/Card";
import { useChipGridRenderer } from "@/hooks/useChipGridRenderer";

import { CouplingMetricGrid, type CouplingMetricGridProps } from "./CouplingMetricGrid";
import { OverviewCouplingCanvas } from "./OverviewCouplingCanvas";
import { CouplingDirectionToggle } from "./OverviewMetricsCard";
import { OverviewQubitCanvas } from "./OverviewQubitCanvas";
import { QubitMetricGrid, type QubitMetricGridProps } from "./QubitMetricGrid";
import type { OverviewAnnotations } from "./useOverviewAnnotations";

const SUMMARY_TOPOLOGY_VIEWPORT_CLASS = "grow rounded-md border border-base-300 bg-base-100/60 p-3";
const SUMMARY_TOPOLOGY_HEADER_CLASS = "flex flex-wrap items-center justify-between gap-2 min-h-8";

interface OverviewTargetSummariesCardProps {
  isExpanded: boolean;
  onToggleExpanded: () => void;
  isReverseCouplingDirection: boolean;
  onToggleCouplingDirection: () => void;
  topologyId: string;
  colors: string[];
  annotations: OverviewAnnotations;
  onTargetClick: (targetId: string) => void;
}

/** Collapsible card with qubit and coupling topologies of the pinned target summaries. */
export function OverviewTargetSummariesCard({
  isExpanded,
  onToggleExpanded,
  isReverseCouplingDirection,
  onToggleCouplingDirection,
  topologyId,
  colors,
  annotations,
  onTargetClick,
}: OverviewTargetSummariesCardProps) {
  const {
    forumLabels,
    forumLinkedQids,
    forumLinkedCouplings,
    forumLinksByTarget,
    notesByTarget,
    targetNotesByTarget,
    targetNotedQids,
    targetNotedCouplings,
    noteCouplingTopologyData,
  } = annotations;
  const [renderer] = useChipGridRenderer();
  const isCanvas = renderer === "canvas";

  const qubitProps: QubitMetricGridProps = {
    metricData: null,
    unit: "",
    topologyId,
    colors,
    maxCellSize: 48,
    presentation: "summary",
    targetNotedQids,
    forumLinkedQids,
    forumLabels,
    forumLinksByTarget,
    notesByTarget,
    targetNotesByTarget,
    metricKey: "",
    onQubitClick: onTargetClick,
  };
  const couplingProps: CouplingMetricGridProps = {
    metricData: noteCouplingTopologyData,
    unit: "",
    topologyId,
    colors,
    maxCellSize: 48,
    presentation: "summary",
    reverseDirection: isReverseCouplingDirection,
    targetNotedTargets: targetNotedCouplings,
    forumLinkedTargets: forumLinkedCouplings,
    forumLabels,
    forumLinksByTarget,
    notesByTarget,
    targetNotesByTarget,
    metricKey: "",
    onCouplingClick: onTargetClick,
  };

  return (
    <Card variant="default" padding="md">
      <button
        type="button"
        className="flex w-full items-center gap-3 rounded-lg text-left focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-primary"
        aria-expanded={isExpanded}
        aria-controls="overview-target-summaries"
        onClick={onToggleExpanded}
      >
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-medium">Target Summaries</h3>
          <p className="mt-0.5 text-sm text-base-content/60">
            Pin shared context to individual qubits and couplings.
          </p>
        </div>
        <div className="hidden flex-wrap justify-end gap-2 sm:flex">
          <span className="badge badge-ghost badge-sm">
            {targetNotedQids.size} qubit {targetNotedQids.size === 1 ? "note" : "notes"}
          </span>
          <span className="badge badge-ghost badge-sm">
            {targetNotedCouplings.size} coupling{" "}
            {targetNotedCouplings.size === 1 ? "note" : "notes"}
          </span>
        </div>
        <span className="text-xs font-medium text-primary">{isExpanded ? "Hide" : "Show"}</span>
        <ChevronDown
          className={`h-4 w-4 shrink-0 transition-transform ${isExpanded ? "rotate-180" : ""}`}
          aria-hidden="true"
        />
      </button>

      {isExpanded && (
        <div
          id="overview-target-summaries"
          className="mt-5 grid grid-cols-1 items-stretch gap-6 border-t border-base-300 pt-5 xl:grid-cols-2"
        >
          <div className="flex flex-col gap-2">
            <div className={SUMMARY_TOPOLOGY_HEADER_CLASS}>
              <h4 className="text-sm font-medium">Qubit summaries</h4>
            </div>
            <div className={SUMMARY_TOPOLOGY_VIEWPORT_CLASS}>
              {isCanvas ? (
                <OverviewQubitCanvas {...qubitProps} />
              ) : (
                <QubitMetricGrid {...qubitProps} />
              )}
            </div>
          </div>
          <div className="flex flex-col gap-2">
            <div className={SUMMARY_TOPOLOGY_HEADER_CLASS}>
              <div className="flex items-center gap-2">
                <h4 className="text-sm font-medium">Coupling summaries</h4>
              </div>
              <CouplingDirectionToggle
                isReverse={isReverseCouplingDirection}
                onToggle={onToggleCouplingDirection}
              />
            </div>
            <div className={SUMMARY_TOPOLOGY_VIEWPORT_CLASS}>
              {isCanvas ? (
                <OverviewCouplingCanvas {...couplingProps} />
              ) : (
                <CouplingMetricGrid {...couplingProps} />
              )}
            </div>
          </div>
        </div>
      )}
    </Card>
  );
}
