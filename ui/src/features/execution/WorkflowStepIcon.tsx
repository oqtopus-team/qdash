import { ArrowDownUp, Cpu, Filter, Layers, type LucideIcon, Milestone, Route } from "lucide-react";

const ICONS: Record<string, LucideIcon> = {
  filter: Filter,
  explicit: Milestone,
  planning: Route,
  policy: ArrowDownUp,
  hardware_mode: Cpu,
};

/**
 * The icon of a filter or of a reason why every target waits, the same wherever a run's workflow
 * is drawn; any other kind is a group of calibration steps.
 */
export function WorkflowStepIcon({ kind, className = "" }: { kind: string; className?: string }) {
  const Icon = ICONS[kind] ?? Layers;
  return <Icon className={`h-4 w-4 shrink-0 ${className}`} aria-hidden="true" />;
}
