import { RefreshCw, Sparkles } from "lucide-react";

import type { PendingUpdates } from "@/features/task-results/browse/loadedResults";
import type { TaskResultsCriteria } from "@/features/task-results/browse/taskResultsFilter";
import { HEAD_SIZE } from "@/features/task-results/browse/taskResultsQueries";
import type { TaskResultsIndex } from "@/features/task-results/browse/useTaskResultsIndex";
import { STATUS_TABS, statusTabLabel } from "@/features/task-results/TaskResultFilterFields";
import { formatTime } from "@/lib/utils/datetime";

const SORT_ORDERS = [
  { sortOrder: "desc", label: "Newest" },
  { sortOrder: "asc", label: "Oldest" },
] as const;

const count = (value: number) => value.toLocaleString("en-US");

/** Where the rows come from and whether they are every match. */
function sourceLabel(index: TaskResultsIndex): string {
  const shown = count(index.items.length);
  if (index.source === "index") return `Local index · ${shown} results`;
  if (index.source === "loading") {
    return index.scopeTotal === null
      ? "Loading index…"
      : `Loading index (${count(index.indexedCount)}/${count(index.scopeTotal)})…`;
  }
  if (index.exhaustive) return `Server filtered · ${shown} results`;
  const total = index.serverTotal === null ? "…" : count(index.serverTotal);
  return `Server filtered · showing ${shown} of ${total} (provisional)`;
}

function matchLabel(index: TaskResultsIndex): string | null {
  if (index.scopeTotal === null) return null;
  const shown = count(index.items.length);
  if (index.exhaustive) return `${shown} of ${count(index.scopeTotal)}`;
  // The server's badge already says how much of its answer is on screen.
  if (index.source === "server") return `${count(index.scopeTotal)} in project`;
  const total = index.serverTotal === null ? "…" : count(index.serverTotal);
  return `Showing ${shown} of ${total} (provisional)`;
}

/** Such as "2 new, 1 updated"; null when the rows are up to date. */
function updatesLabel({ newCount, updatedCount }: PendingUpdates): string | null {
  const parts: string[] = [];
  if (newCount > 0) parts.push(`${newCount >= HEAD_SIZE ? `${HEAD_SIZE}+` : newCount} new`);
  if (updatedCount > 0) parts.push(`${updatedCount} updated`);
  return parts.length > 0 ? parts.join(", ") : null;
}

interface BrowseStatusBarProps {
  index: TaskResultsIndex;
  criteria: TaskResultsCriteria;
  onChange: (patch: Partial<TaskResultsCriteria>) => void;
  onRefresh: () => void;
  /** Whether updates join the rows by themselves instead of being offered here. */
  autoUpdate: boolean;
  onAutoUpdateChange: (autoUpdate: boolean) => void;
}

/**
 * Status tabs, sort order, and how complete and recent the rows are. They share one row
 * where it is wide enough. The status line has a fixed height and wraps at a fixed width, whatever
 * it says, so the table stays in place when updates are offered there.
 */
export function BrowseStatusBar({
  index,
  criteria,
  onChange,
  onRefresh,
  autoUpdate,
  onAutoUpdateChange,
}: BrowseStatusBarProps) {
  const matches = matchLabel(index);
  const updates = autoUpdate ? null : updatesLabel(index.updates);
  return (
    <div className="mb-2 flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5">
        <div
          className="tabs tabs-boxed tabs-sm w-fit max-w-full overflow-x-auto"
          role="group"
          aria-label="Status"
        >
          {STATUS_TABS.map((status) => {
            const matching = index.statusCounts?.[status];
            return (
              <button
                key={status}
                type="button"
                aria-pressed={criteria.status === status}
                className={`tab tab-sm ${criteria.status === status ? "tab-active" : ""}`}
                onClick={() => onChange({ status })}
              >
                {statusTabLabel(status)}
                {status !== "all" && index.statusCounts && (
                  <span className="ml-1 font-mono text-xs opacity-70">{count(matching ?? 0)}</span>
                )}
              </button>
            );
          })}
        </div>
        <div className="join" role="group" aria-label="Sort by start time">
          {SORT_ORDERS.map(({ sortOrder, label }) => (
            <button
              key={sortOrder}
              type="button"
              aria-pressed={criteria.sortOrder === sortOrder}
              className={`btn btn-xs join-item ${criteria.sortOrder === sortOrder ? "btn-primary" : ""}`}
              onClick={() => onChange({ sortOrder })}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div
        className="flex h-8 min-w-0 grow basis-[30rem] items-center gap-3 overflow-hidden text-xs whitespace-nowrap text-base-content/70"
        data-testid="browse-status-line"
      >
        <div className="flex min-w-0 items-center gap-3" role="status">
          <span className="badge badge-sm badge-soft min-w-0 shrink">
            <span className="truncate" title={sourceLabel(index)}>
              {sourceLabel(index)}
            </span>
          </span>
          {matches && <span className="hidden font-mono 2xl:inline">{matches}</span>}
        </div>
        <div className="flex flex-1 shrink-0 items-center gap-2" role="status">
          {updates && (
            <>
              <Sparkles className="h-4 w-4 shrink-0 text-info" aria-hidden="true" />
              <span className="text-base-content">{updates}</span>
            </>
          )}
        </div>
        {updates && (
          <button
            type="button"
            className="btn btn-info btn-soft btn-sm shrink-0"
            onClick={onRefresh}
            disabled={!index.canRefresh || index.isRefreshing}
          >
            Apply updates
          </button>
        )}
        {!updates && (
          <span className="hidden min-[90rem]:inline" title="Press ? for every keyboard shortcut">
            j/k · Space · Enter · gg/G
          </span>
        )}
        {index.updatedAt > 0 && (
          <span className={updates ? "hidden 2xl:inline" : "hidden sm:inline"}>
            Updated {formatTime(new Date(index.updatedAt).toISOString())}
          </span>
        )}
        <button
          type="button"
          aria-pressed={autoUpdate}
          className={`btn btn-sm shrink-0 ${autoUpdate ? "btn-primary btn-soft" : "btn-ghost"}`}
          title="Add new and updated results to the list automatically"
          onClick={() => onAutoUpdateChange(!autoUpdate)}
        >
          Auto
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-sm shrink-0"
          onClick={onRefresh}
          disabled={!index.canRefresh || index.isRefreshing}
        >
          <RefreshCw
            data-icon="inline-start"
            className={index.isRefreshing ? "animate-spin" : ""}
            aria-hidden="true"
          />
          <span className="sr-only sm:not-sr-only">Refresh</span>
        </button>
      </div>
    </div>
  );
}
