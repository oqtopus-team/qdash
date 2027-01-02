import { useId } from "react";

import { ChevronLeft, ChevronRight, RotateCw } from "lucide-react";

import type { TaskResultListResponse } from "@/schemas";

/** Status chips that filter a list of a node's tasks; the reset shows every status. */
export function NodeTaskStatusFilter({
  statuses,
  statusCounts,
  selected,
  onSelect,
  className = "",
}: {
  statuses: readonly string[];
  statusCounts: Readonly<Record<string, number>>;
  selected: string | null;
  onSelect: (status: string | null) => void;
  className?: string;
}) {
  const filterName = useId();
  return (
    <div role="radiogroup" aria-label="Filter by status" className={`filter ${className}`}>
      <input
        type="radio"
        name={filterName}
        // `.btn` would print the whole label in this square, over DaisyUI's own "×".
        className="btn btn-xs btn-square filter-reset after:content-['×']"
        aria-label="All statuses"
        // DaisyUI shows the reset only while a status is picked, so it is never checked itself.
        checked={false}
        onChange={() => onSelect(null)}
      />
      {statuses.map((status) => (
        <input
          key={status}
          type="radio"
          name={filterName}
          className="btn btn-xs"
          aria-label={`${status} (${statusCounts[status] ?? 0})`}
          checked={selected === status}
          onChange={() => onSelect(status)}
        />
      ))}
    </div>
  );
}

export function NodeTaskLoadError({
  onRetry,
  message = "Could not load the tasks.",
  className = "",
}: {
  onRetry: () => void;
  message?: string;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={`flex items-center justify-between gap-2 bg-error/10 p-3 text-xs ${className}`}
    >
      <span>{message}</span>
      <button type="button" className="btn btn-xs" onClick={onRetry}>
        <RotateCw data-icon="inline-start" aria-hidden="true" />
        Retry
      </button>
    </div>
  );
}

/** "51–100 of 1024" with the buttons that step through the pages. */
export function NodeTaskPager({
  list,
  page,
  lastPage,
  onPageChange,
  className = "",
}: {
  list: TaskResultListResponse | undefined;
  page: number;
  lastPage: number;
  onPageChange: (page: number) => void;
  className?: string;
}) {
  return (
    <div className={`flex items-center justify-between gap-2 ${className}`}>
      <span className="text-xs text-base-content/60" aria-live="polite">
        {list &&
          (list.items.length === 0
            ? "0 tasks"
            : `${list.skip + 1}–${list.skip + list.items.length} of ${list.total}`)}
      </span>
      <div className="join">
        <button
          type="button"
          className="btn btn-xs btn-square join-item"
          aria-label="Previous page"
          disabled={page === 0}
          onClick={() => onPageChange(page - 1)}
        >
          <ChevronLeft className="h-4 w-4" aria-hidden="true" />
        </button>
        <button
          type="button"
          className="btn btn-xs btn-square join-item"
          aria-label="Next page"
          disabled={page >= lastPage}
          onClick={() => onPageChange(page + 1)}
        >
          <ChevronRight className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
