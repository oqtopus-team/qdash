import { ChevronDown, Search, SlidersHorizontal, XCircle } from "lucide-react";
import { type ReactNode, useRef, useState } from "react";

import { ChipSelector } from "@/components/selectors/ChipSelector";
import { TaskSelector } from "@/components/selectors/TaskSelector";
import type { TaskResultsCriteria } from "@/features/task-results/browse/taskResultsFilter";
import type { LiveCriteria } from "@/features/task-results/browse/useLiveCriteria";
import {
  FilterField,
  STATUS_TABS,
  statusTabLabel,
} from "@/features/task-results/TaskResultFilterFields";
import { useDefaultBackendTaskInfo } from "@/hooks/useDefaultBackendTaskInfo";
import { usePageSearchHotkey } from "@/hooks/usePageSearchHotkey";
import { dateTimeLocalToDate, toDateTimeLocal } from "@/lib/utils/datetime";
import type { TaskInfo } from "@/schemas";

const NO_TASKS: TaskInfo[] = [];

type TextFilter =
  | "executionId"
  | "qid"
  | "includeText"
  | "excludeText"
  | "message"
  | "startFrom"
  | "startTo";

const MORE_FILTERS = ["startFrom", "startTo", "message", "username"] as const;

const SORT_ORDERS = [
  { sortOrder: "desc", label: "Newest" },
  { sortOrder: "asc", label: "Oldest" },
] as const;

/** Such as "Failed (3)"; without the number while it is not known. */
function statusOptionLabel(status: string, counts: Record<string, number> | null): string {
  const label = statusTabLabel(status);
  if (status === "all" || !counts) return label;
  return `${label} (${(counts[status] ?? 0).toLocaleString("en-US")})`;
}

interface BrowseFilterBarProps {
  live: LiveCriteria;
  hasFilters: boolean;
  /** Matches by status before the status filter; null while unknown. */
  statusCounts: Record<string, number> | null;
  /** What the toolbar below the filters ends with. */
  children: ReactNode;
}

/**
 * The filters of the compact view, each change of which applies at once, and one toolbar row
 * below them.
 */
export function BrowseFilterBar({
  live,
  hasFilters,
  statusCounts,
  children,
}: BrowseFilterBarProps) {
  const { criteria, update, type, flush, clearAll } = live;
  const { taskInfoData } = useDefaultBackendTaskInfo();
  const tasks = taskInfoData?.data?.tasks ?? NO_TASKS;
  const moreCount = MORE_FILTERS.filter((name) => criteria[name]).length;
  const [showMore, setShowMore] = useState(moreCount > 0);

  // The URL may name a status the list does not offer.
  const statuses = [...new Set<string>([...STATUS_TABS, criteria.status])];

  const includeRef = useRef<HTMLInputElement>(null);
  const pageSearchProps = usePageSearchHotkey(includeRef);

  const clear = (name: keyof TaskResultsCriteria) =>
    criteria[name] ? () => update({ [name]: "" }) : undefined;
  const textField = (
    name: TextFilter,
    label: string,
    placeholder: string,
    icon?: ReactNode,
  ): ReactNode => {
    const id = `task-results-browse-${name}`;
    return (
      <FilterField
        compact
        id={id}
        label={label}
        clearLabel={`Clear ${label.toLowerCase()} filter`}
        onClear={clear(name)}
      >
        <span className="input input-sm w-full">
          {icon}
          <input
            {...(name === "includeText" ? { ref: includeRef, ...pageSearchProps } : {})}
            id={id}
            className="grow"
            autoComplete="off"
            spellCheck={false}
            value={criteria[name]}
            placeholder={placeholder}
            onChange={(event) => type({ [name]: event.target.value })}
            onBlur={flush}
          />
        </span>
      </FilterField>
    );
  };
  const timeField = (name: "startFrom" | "startTo", label: string) => {
    const id = `task-results-browse-${name}`;
    return (
      <FilterField
        compact
        id={id}
        label={label}
        clearLabel={`Clear ${label.toLowerCase()} filter`}
        onClear={clear(name)}
      >
        <input
          id={id}
          type="datetime-local"
          className="input input-sm w-full"
          value={toDateTimeLocal(criteria[name])}
          onChange={(event) =>
            type({ [name]: dateTimeLocalToDate(event.target.value)?.toISOString() ?? "" })
          }
          onBlur={flush}
        />
      </FilterField>
    );
  };
  const searchIcon = <Search className="h-3.5 w-3.5 text-base-content/60" aria-hidden="true" />;

  return (
    <div role="search" aria-label="Task result filters" className="mb-2">
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7">
        <FilterField
          compact
          id="task-results-browse-status"
          label="Status"
          clearLabel="Clear status filter"
          onClear={criteria.status === "all" ? undefined : () => update({ status: "all" })}
        >
          <select
            id="task-results-browse-status"
            className="select select-sm w-full"
            value={criteria.status}
            onChange={(event) => update({ status: event.target.value })}
          >
            {statuses.map((status) => (
              <option key={status} value={status}>
                {statusOptionLabel(status, statusCounts)}
              </option>
            ))}
          </select>
        </FilterField>
        <FilterField
          compact
          id="task-results-browse-chip"
          label="Chip"
          clearLabel="Clear chip filter"
          onClear={clear("chipId")}
        >
          <ChipSelector
            inputId="task-results-browse-chip"
            size="sm"
            selectedChip={criteria.chipId}
            onChipSelect={(chipId) => update({ chipId })}
          />
        </FilterField>
        {textField("executionId", "Execution", "Exact execution ID")}
        <FilterField
          compact
          id="task-results-browse-task"
          label="Task"
          clearLabel="Clear task filter"
          onClear={clear("taskName")}
        >
          <TaskSelector
            inputId="task-results-browse-task"
            size="sm"
            tasks={tasks}
            selectedTask={criteria.taskName}
            onTaskSelect={(taskName) => update({ taskName })}
            disabled={tasks.length === 0}
          />
        </FilterField>
        {textField("qid", "QID", "Exact, such as 0 or 0-1")}
        {textField("includeText", "Include", "Words or ID parts", searchIcon)}
        {textField("excludeText", "Exclude", "Words or ID parts", searchIcon)}
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <button
            type="button"
            className={`btn btn-xs ${showMore ? "btn-neutral" : "btn-ghost"}`}
            aria-expanded={showMore}
            aria-controls="task-results-browse-more"
            onClick={() => setShowMore((value) => !value)}
          >
            <SlidersHorizontal data-icon="inline-start" aria-hidden="true" />
            More filters
            {moreCount > 0 && <span className="badge badge-xs badge-primary">{moreCount}</span>}
            <ChevronDown
              data-icon="inline-end"
              className={`transition-transform ${showMore ? "rotate-180" : ""}`}
              aria-hidden="true"
            />
          </button>
          {criteria.username && (
            <button type="button" className="btn btn-xs" onClick={() => update({ username: "" })}>
              <span className="sr-only">Clear user filter</span>
              User: {criteria.username}
              <XCircle data-icon="inline-end" aria-hidden="true" />
            </button>
          )}
          {hasFilters && (
            <button type="button" className="btn btn-ghost btn-xs" onClick={clearAll}>
              <XCircle data-icon="inline-start" aria-hidden="true" />
              Clear all
            </button>
          )}
          <div className="join" role="group" aria-label="Sort by start time">
            {SORT_ORDERS.map(({ sortOrder, label }) => (
              <button
                key={sortOrder}
                type="button"
                aria-pressed={criteria.sortOrder === sortOrder}
                className={`btn btn-xs join-item ${criteria.sortOrder === sortOrder ? "btn-primary" : ""}`}
                onClick={() => update({ sortOrder })}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {children}
      </div>
      <div
        id="task-results-browse-more"
        hidden={!showMore}
        className="mt-1.5 grid gap-2 rounded-box border border-base-300 bg-base-200/40 p-2 sm:grid-cols-2 lg:grid-cols-[14rem_14rem_minmax(16rem,1fr)]"
      >
        {timeField("startFrom", "Started from")}
        {timeField("startTo", "Started until")}
        {textField("message", "Message", "Search result messages", searchIcon)}
      </div>
    </div>
  );
}
