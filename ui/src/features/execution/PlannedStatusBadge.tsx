import { getStatusBadgeClass, getStatusIcon } from "./ExecutionListCard";
import { plannedStatusLabel } from "./workflowOverview";

/** The status of a planned segment or step; one that has not started is muted, not a warning. */
export function PlannedStatusBadge({
  status,
  size = "badge-sm",
}: {
  status: string;
  size?: "badge-xs" | "badge-sm";
}) {
  const Icon = getStatusIcon(status);
  return (
    <span
      className={`badge badge-soft shrink-0 gap-1 ${size} ${
        status === "pending" ? "badge-ghost" : getStatusBadgeClass(status)
      }`}
    >
      <Icon className="h-3 w-3" aria-hidden="true" />
      {plannedStatusLabel(status)}
    </span>
  );
}
