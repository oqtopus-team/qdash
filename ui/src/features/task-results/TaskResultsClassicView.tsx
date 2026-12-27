import { useLocation, useNavigate } from "@tanstack/react-router";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";
import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown, RefreshCw, Search, SlidersHorizontal, XCircle } from "lucide-react";

import { useDefaultBackendTaskInfo } from "@/hooks/useDefaultBackendTaskInfo";
import { useListTaskResults } from "@/client/task-result/task-result";
import { ChipSelector } from "@/components/selectors/ChipSelector";
import { TaskSelector } from "@/components/selectors/TaskSelector";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import { useBrowseProject } from "@/hooks/useBrowseQueries";
import { scopedTaskResultsListQueryOptions } from "@/lib/browse/queryOptions";
import type { ListTaskResultsParams, TaskInfo } from "@/schemas";
import {
  ExecutionFilter,
  FilterField,
  STATUS_TABS,
  statusTabLabel,
} from "@/features/task-results/TaskResultFilterFields";
import { TaskResultsClassicRow } from "@/features/task-results/TaskResultsClassicRow";
import {
  TASK_RESULTS_PAGE_SIZE,
  readTaskResultFilters,
  readTaskResultsSkip,
  taskResultsListParams,
  type SearchParamReader,
  type TaskResultFilters,
} from "@/features/task-results/taskResultsQuery";

const EMPTY_TASKS: TaskInfo[] = [];

function updateParamsFromFilters(
  searchParams: SearchParamReader,
  filters: TaskResultFilters,
  skip: number,
): URLSearchParams {
  const next = new URLSearchParams(searchParams.toString());
  const entries: Array<[string, string]> = [
    ["status", filters.status === "all" ? "" : filters.status],
    ["chip_id", filters.chipId],
    ["task_name", filters.taskName],
    ["qid", filters.qid],
    ["execution_id", filters.executionId],
    ["username", filters.username],
    ["message_contains", filters.message],
    ["skip", skip > 0 ? String(skip) : ""],
  ];
  for (const [key, value] of entries) {
    const trimmed = value.trim();
    if (trimmed) {
      next.set(key, trimmed);
    } else {
      next.delete(key);
    }
  }
  return next;
}

function filtersEqual(a: TaskResultFilters, b: TaskResultFilters): boolean {
  return (Object.keys(a) as Array<keyof TaskResultFilters>).every(
    (key) => a[key].trim() === b[key].trim(),
  );
}

interface TaskResultsClassicViewProps {
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
}

/**
 * Paged table of task results whose filters are applied together with the Apply button
 */
export function TaskResultsClassicView({ selectedTaskId, onSelect }: TaskResultsClassicViewProps) {
  const navigate = useNavigate();
  const pathname = useLocation({ select: (location) => location.pathname });
  const searchParams = useSearchParams();
  const { taskInfoData } = useDefaultBackendTaskInfo();
  const filters = useMemo(() => readTaskResultFilters(searchParams), [searchParams]);
  const [draftFilters, setDraftFilters] = useState<TaskResultFilters>(filters);
  const [showMoreFilters, setShowMoreFilters] = useState(
    () => !!filters.qid || !!filters.message || !!filters.username,
  );
  const skip = readTaskResultsSkip(searchParams);
  const tasks = taskInfoData?.data?.tasks ?? EMPTY_TASKS;

  useEffect(() => {
    setDraftFilters(filters);
  }, [filters]);

  const params: ListTaskResultsParams = useMemo(
    () => taskResultsListParams(filters, skip),
    [filters, skip],
  );

  const { projectId, isPending: projectPending } = useBrowseProject();
  const {
    data: response,
    isLoading: listLoading,
    isError,
    isFetching,
    errorUpdateCount,
    refetch,
  } = useListTaskResults(params, {
    query: {
      ...(projectId && scopedTaskResultsListQueryOptions(projectId, params)),
      enabled: !projectPending,
    },
  });
  const isLoading = listLoading || projectPending;
  // The query key carries the project, every filter and the page, so another scope never shows this data. A
  // failed background refetch keeps the last data of the same scope on screen.
  const data = projectPending ? undefined : response?.data;
  const retry = () => void refetch();
  // Retrying a failed first load puts the query back to pending; keep the error in place with
  // its retry disabled rather than swapping it for the initial loading spinner.
  const retryingFirstLoad = isLoading && errorUpdateCount > 0;
  const totalPages = Math.max(1, Math.ceil((data?.total ?? 0) / TASK_RESULTS_PAGE_SIZE));
  const currentPage = Math.floor(skip / TASK_RESULTS_PAGE_SIZE) + 1;

  const navigateWithFilters = (nextFilters: TaskResultFilters, nextSkip = 0) => {
    const next = updateParamsFromFilters(searchParams, nextFilters, nextSkip);
    void navigate({ href: `${pathname}${next.toString() ? `?${next.toString()}` : ""}` });
    setDraftFilters(nextFilters);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    navigateWithFilters(draftFilters);
  };

  const clearFilters = () => {
    const empty = {
      status: "all",
      chipId: "",
      taskName: "",
      qid: "",
      executionId: "",
      username: "",
      message: "",
    };
    navigateWithFilters(empty);
  };

  const hasFilters =
    filters.status !== "all" ||
    !!filters.chipId ||
    !!filters.taskName ||
    !!filters.qid ||
    !!filters.executionId ||
    !!filters.username ||
    !!filters.message;
  const hasPendingChanges = !filtersEqual(draftFilters, filters);

  const rangeLabel =
    data && data.items.length > 0
      ? `Showing ${skip + 1}-${Math.min(skip + data.items.length, data.total)} of ${data.total}`
      : data
        ? `${data.total} results`
        : null;

  return (
    <>
      <form onSubmit={handleSubmit} aria-label="Task result filters" className="mb-4">
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-[repeat(3,minmax(0,18rem))_1fr] xl:items-end">
          <FilterField
            id="task-result-filter-chip"
            label="Chip"
            clearLabel="Clear chip filter"
            onClear={
              draftFilters.chipId
                ? () => setDraftFilters((current) => ({ ...current, chipId: "", executionId: "" }))
                : undefined
            }
          >
            <ChipSelector
              inputId="task-result-filter-chip"
              selectedChip={draftFilters.chipId}
              onChipSelect={(chipId) =>
                setDraftFilters((current) => ({ ...current, chipId, executionId: "" }))
              }
            />
          </FilterField>
          <FilterField
            id="task-result-filter-execution"
            label="Execution"
            clearLabel="Clear execution filter"
            onClear={
              draftFilters.executionId
                ? () => setDraftFilters((current) => ({ ...current, executionId: "" }))
                : undefined
            }
          >
            <ExecutionFilter
              inputId="task-result-filter-execution"
              chipId={draftFilters.chipId}
              selectedExecutionId={draftFilters.executionId}
              onExecutionSelect={(executionId) =>
                setDraftFilters((current) => ({ ...current, executionId }))
              }
            />
          </FilterField>
          <FilterField
            id="task-result-filter-task"
            label="Task"
            clearLabel="Clear task filter"
            onClear={
              draftFilters.taskName
                ? () => setDraftFilters((current) => ({ ...current, taskName: "" }))
                : undefined
            }
          >
            <TaskSelector
              inputId="task-result-filter-task"
              tasks={tasks}
              selectedTask={draftFilters.taskName}
              onTaskSelect={(taskName) => setDraftFilters((current) => ({ ...current, taskName }))}
              disabled={tasks.length === 0}
            />
          </FilterField>
          <div className="flex flex-wrap items-center gap-2 sm:col-span-2 xl:col-span-1 xl:justify-end">
            {hasPendingChanges && (
              <span className="text-xs text-base-content/60" role="status">
                Unapplied changes
              </span>
            )}
            <button
              type="button"
              className={`btn ${showMoreFilters ? "btn-neutral" : "btn-ghost"}`}
              aria-expanded={showMoreFilters}
              aria-controls="task-result-more-filters"
              onClick={() => setShowMoreFilters((value) => !value)}
            >
              <SlidersHorizontal data-icon="inline-start" aria-hidden="true" />
              More filters
              {(filters.qid || filters.message || filters.username) && (
                <span className="badge badge-xs badge-primary">Active</span>
              )}
              <ChevronDown
                data-icon="inline-end"
                className={`h-3.5 w-3.5 transition-transform ${showMoreFilters ? "rotate-180" : ""}`}
                aria-hidden="true"
              />
            </button>
            <button type="submit" className="btn btn-primary">
              Apply
            </button>
            {(hasFilters || hasPendingChanges) && (
              <button type="button" className="btn btn-ghost" onClick={clearFilters}>
                <XCircle data-icon="inline-start" aria-hidden="true" />
                Clear
              </button>
            )}
          </div>
        </div>
        {showMoreFilters && (
          <div
            id="task-result-more-filters"
            className="mt-3 grid gap-3 rounded-box border border-base-300 bg-base-200/40 p-4 sm:grid-cols-[minmax(8rem,12rem)_minmax(16rem,1fr)]"
          >
            <label className="form-control">
              <span className="mb-1 text-xs font-medium text-base-content/60">QID</span>
              <input
                className="input w-full"
                value={draftFilters.qid}
                onChange={(event) =>
                  setDraftFilters((current) => ({ ...current, qid: event.target.value }))
                }
                placeholder="0 or 0-1"
              />
            </label>
            <label className="form-control">
              <span className="mb-1 text-xs font-medium text-base-content/60">
                Message contains
              </span>
              <span className="input w-full">
                <Search className="h-3.5 w-3.5 text-base-content/40" aria-hidden="true" />
                <input
                  className="grow"
                  value={draftFilters.message}
                  onChange={(event) =>
                    setDraftFilters((current) => ({ ...current, message: event.target.value }))
                  }
                  placeholder="Search result messages"
                />
              </span>
            </label>
          </div>
        )}
      </form>

      <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <div
          className="tabs tabs-boxed w-fit max-w-full overflow-x-auto"
          role="group"
          aria-label="Status"
        >
          {STATUS_TABS.map((status) => (
            <button
              key={status}
              type="button"
              aria-pressed={filters.status === status}
              className={`tab tab-sm ${filters.status === status ? "tab-active" : ""}`}
              onClick={() => navigateWithFilters({ ...filters, status })}
            >
              {statusTabLabel(status)}
              {status !== "all" && data?.status_counts?.[status] != null && (
                <span className="ml-1 font-mono text-xs opacity-70">
                  {data.status_counts[status]}
                </span>
              )}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-3 text-xs text-base-content/60" aria-live="polite">
          {isFetching && !isLoading && (
            <span className="inline-flex items-center gap-1">
              <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              Refreshing
            </span>
          )}
          {rangeLabel && data && <span className="font-mono">{rangeLabel}</span>}
        </div>
      </div>

      {isError && data && (
        <RefreshErrorAlert
          className="mb-3"
          message="Could not refresh task results. This list may be out of date."
          onRetry={retry}
          retrying={isFetching}
        />
      )}

      {isLoading && !retryingFirstLoad ? (
        <div className="flex justify-center py-16">
          <span className="loading loading-spinner loading-lg" />
        </div>
      ) : !data ? (
        isError || retryingFirstLoad ? (
          <ErrorCard
            title="Could not load task results"
            message="The request failed. Check the connection and try again."
            onRetry={retry}
            retrying={isFetching}
          />
        ) : null
      ) : data.items.length === 0 ? (
        hasFilters ? (
          <EmptyState
            title="No task results match these filters"
            description="Change the status or filters, or clear them to see every result"
            emoji="magnifying-glass"
            action={
              <button type="button" className="btn btn-sm" onClick={clearFilters}>
                <XCircle data-icon="inline-start" aria-hidden="true" />
                Clear filters
              </button>
            }
          />
        ) : (
          <EmptyState
            title="No task results yet"
            description="Results appear here after an execution runs a task"
            emoji="empty"
          />
        )
      ) : (
        <>
          <div className="overflow-x-auto rounded-lg border border-base-300 bg-base-100">
            <table className="table table-sm">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Task</th>
                  <th>Target</th>
                  <th>Execution</th>
                  <th>Started</th>
                  <th>Message</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((item) => (
                  <TaskResultsClassicRow
                    key={item.task_id}
                    item={item}
                    isSelected={selectedTaskId === item.task_id}
                    onSelect={() => onSelect(item.task_id)}
                  />
                ))}
              </tbody>
            </table>
          </div>

          {totalPages > 1 && (
            <div className="mt-6 flex items-center justify-center gap-3">
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={skip === 0}
                onClick={() =>
                  navigateWithFilters(filters, Math.max(0, skip - TASK_RESULTS_PAGE_SIZE))
                }
              >
                Previous
              </button>
              <span className="text-sm text-base-content/60">
                Page {currentPage} of {totalPages}
              </span>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={currentPage >= totalPages}
                onClick={() => navigateWithFilters(filters, skip + TASK_RESULTS_PAGE_SIZE)}
              >
                Next
              </button>
            </div>
          )}
        </>
      )}
    </>
  );
}
