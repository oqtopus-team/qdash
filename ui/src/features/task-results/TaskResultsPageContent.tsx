import { useNavigate } from "@tanstack/react-router";
import { useCallback, useState } from "react";

import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { TaskResultPreviewSidebar } from "@/features/task-results/TaskResultPreviewSidebar";
import { TaskResultsClassicView } from "@/features/task-results/TaskResultsClassicView";
import { hasCompactOnlyFilters } from "@/features/task-results/browse/browseSearchParams";
import { TaskResultsBrowseView } from "@/features/task-results/browse/TaskResultsBrowseView";
import {
  type TaskResultsViewMode,
  readTaskResultsViewMode,
  selectTaskResultsViewMode,
} from "@/features/task-results/taskResultsViewMode";
import { usePageSearchParams } from "@/features/task-results/usePageSearchParams";

const VIEW_MODES: Array<{ mode: TaskResultsViewMode; label: string }> = [
  { mode: "compact", label: "Compact preview" },
  { mode: "classic", label: "Classic" },
];

/**
 * Task results page listing outcomes across executions, as a compact list with live filters
 * and figure previews or as the Classic paged table. Both share the URL's filters and the
 * preview sidebar.
 */
export function TaskResultsPageContent() {
  const navigate = useNavigate();
  const { pathname, searchParams } = usePageSearchParams();
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const closePreview = useCallback(() => setSelectedTaskId(null), []);
  const viewMode = readTaskResultsViewMode(searchParams);
  const isCompact = viewMode === "compact";

  const selectView = (mode: TaskResultsViewMode) => {
    void navigate({
      href: `${pathname}?${selectTaskResultsViewMode(searchParams, mode)}`,
      replace: true,
      resetScroll: false,
    });
  };

  return (
    <PageContainer maxWidth={!isCompact} fill={isCompact}>
      <PageHeader
        title="Task Results"
        description={isCompact ? undefined : "Outcomes of every task across executions"}
        className={isCompact ? "mb-2! flex-row! flex-wrap items-center! gap-2!" : undefined}
        actions={
          <div className="join" role="group" aria-label="View">
            {VIEW_MODES.map(({ mode, label }) => (
              <button
                key={mode}
                type="button"
                aria-pressed={viewMode === mode}
                className={`btn join-item ${isCompact ? "btn-xs" : "btn-sm"} ${viewMode === mode ? "btn-primary" : ""}`}
                onClick={() => selectView(mode)}
              >
                {label}
              </button>
            ))}
          </div>
        }
      />
      {isCompact ? (
        <TaskResultsBrowseView selectedTaskId={selectedTaskId} onSelect={setSelectedTaskId} />
      ) : (
        <>
          {hasCompactOnlyFilters(searchParams) && (
            <p role="note" className="mb-3 text-xs text-base-content/70">
              The time range and the include and exclude filters apply only in Compact preview.
            </p>
          )}
          <TaskResultsClassicView selectedTaskId={selectedTaskId} onSelect={setSelectedTaskId} />
        </>
      )}
      <TaskResultPreviewSidebar taskId={selectedTaskId} onClose={closePreview} />
    </PageContainer>
  );
}
