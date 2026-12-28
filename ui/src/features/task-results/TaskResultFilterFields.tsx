import { useMemo } from "react";
import type { ReactNode } from "react";
import { XCircle } from "lucide-react";

import { useListExecutions } from "@/client/execution/execution";
import { Combobox } from "@/components/ui/Combobox";
import { compactId } from "@/features/task-results/TaskResultPreviewSidebar";
import { formatDateTime } from "@/lib/utils/datetime";
import type { ExecutionResponseSummary } from "@/schemas";

export const STATUS_TABS = ["all", "failed", "running", "completed", "cancelled"] as const;

export function statusTabLabel(status: string): string {
  return status === "all" ? "All" : status.charAt(0).toUpperCase() + status.slice(1);
}

type ExecutionOption = {
  value: string;
  label: string;
};

function executionOptionLabel(execution: ExecutionResponseSummary): string {
  const started = formatDateTime(execution.start_at, "MM/dd HH:mm");
  return `${execution.name || "Execution"} / ${execution.status} / ${started} / ${compactId(
    execution.execution_id,
  )}`;
}

/**
 * Dropdown for filtering task results by execution within a selected chip
 */
export function ExecutionFilter({
  chipId,
  selectedExecutionId,
  onExecutionSelect,
  inputId,
}: {
  chipId: string;
  selectedExecutionId: string;
  onExecutionSelect: (executionId: string) => void;
  inputId?: string;
}) {
  const { data: executionData, isLoading } = useListExecutions(
    { chip_id: chipId || "__none__", skip: 0, limit: 100 },
    {
      query: {
        enabled: !!chipId,
        staleTime: 30_000,
      },
    },
  );

  const options = useMemo<ExecutionOption[]>(() => {
    const executions = executionData?.data?.executions ?? [];
    const items = executions.map((execution) => ({
      value: execution.execution_id,
      label: executionOptionLabel(execution),
    }));
    if (selectedExecutionId && !items.some((item) => item.value === selectedExecutionId)) {
      items.unshift({
        value: selectedExecutionId,
        label: `Current filter / ${compactId(selectedExecutionId)}`,
      });
    }
    return items;
  }, [executionData?.data?.executions, selectedExecutionId]);

  if (isLoading) {
    return <div className="h-10 animate-pulse rounded-lg bg-base-300" />;
  }

  return (
    <Combobox
      options={options}
      value={selectedExecutionId || null}
      onValueChange={(executionId) => onExecutionSelect(executionId ?? "")}
      placeholder={chipId ? "Select an execution" : "Select a chip first"}
      id={inputId}
      aria-label={inputId ? undefined : "Execution"}
      disabled={!chipId}
      clearable
    />
  );
}

/**
 * Labelled filter field with an optional inline clear button
 */
export function FilterField({
  id,
  label,
  clearLabel,
  onClear,
  compact = false,
  children,
}: {
  id: string;
  label: string;
  clearLabel: string;
  onClear?: () => void;
  /** Match the height of `input-sm` fields */
  compact?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0">
      <label
        htmlFor={id}
        className={`block text-xs font-medium text-base-content/60 ${compact ? "mb-0.5" : "mb-1"}`}
      >
        {label}
      </label>
      <div className="flex items-center gap-1">
        <div className="min-w-0 flex-1">{children}</div>
        {onClear && (
          <button
            type="button"
            className={`btn btn-ghost btn-square ${compact ? "btn-sm" : ""}`}
            onClick={onClear}
            aria-label={clearLabel}
            title={clearLabel}
          >
            <XCircle className="h-4 w-4" aria-hidden="true" />
          </button>
        )}
      </div>
    </div>
  );
}
