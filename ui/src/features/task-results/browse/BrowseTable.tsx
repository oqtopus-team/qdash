import { observeElementRect, useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp } from "lucide-react";
import { type RefObject, useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";

import { BrowseTableRow } from "@/features/task-results/browse/BrowseTableRow";
import { FigureHoverPreview } from "@/features/task-results/browse/FigureHoverPreview";
import type { FigurePreviewTarget } from "@/features/task-results/browse/FigureThumbnailStrip";
import {
  usePreviewPrefetch,
  useScrollPrefetch,
} from "@/features/task-results/browse/useFigurePrefetch";
import { useBrowseKeyboardNavigation } from "@/features/task-results/browse/useBrowseKeyboardNavigation";
import type { TaskResultsCriteria } from "@/features/task-results/browse/taskResultsFilter";
import type { TaskResultListItem } from "@/schemas";

/** Every row has this height, whatever its content, so positions never need measuring. */
export const BROWSE_ROW_HEIGHT = 56;
const OVERSCAN = 6;
// Used until the scroll element reports a size, and whenever it reports none (hidden or
// layout-less environments), so the table never collapses to zero rendered rows.
const FALLBACK_VIEWPORT_HEIGHT = 600;

const STARTED_COLUMN = "Started / Duration";
const COLUMNS = [
  { label: "Status", width: "w-28" },
  { label: "Task", width: "w-56" },
  { label: "Target", width: "w-24" },
  { label: "Execution", width: "w-40" },
  { label: STARTED_COLUMN, width: "w-44" },
  { label: "Figures", width: "w-64" },
  { label: "Message", width: "" },
] as const;

interface OpenPreview extends Omit<FigurePreviewTarget, "anchor"> {
  /**
   * The thumbnail under the pointer or the focus. Null when opened from the keyboard: that
   * preview stands beside its row, which may only be rendered once the table has scrolled to it.
   */
  anchor: HTMLElement | null;
}

/** Where the preview of a row opened from the keyboard stands; null while it is not rendered. */
function rowAnchor(scroller: HTMLElement | null, taskId: string): HTMLElement | null {
  const row = scroller?.querySelector<HTMLElement>(`tr[data-task-id="${CSS.escape(taskId)}"]`);
  return row?.querySelector<HTMLElement>('[data-testid="figure-strip"] button') ?? row ?? null;
}

type SortOrder = TaskResultsCriteria["sortOrder"];

interface BrowseTableProps {
  items: TaskResultListItem[];
  scopeKey: string;
  scrollRef: RefObject<HTMLDivElement | null>;
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
  onScroll: () => void;
  /** Called when the last rows come into view; absent when there is nothing more to load. */
  onEndInView?: () => void;
  /** Reports whether a figure is enlarged. */
  onPreviewOpenChange: (isOpen: boolean) => void;
  /** The order of the start times. */
  sortOrder: SortOrder;
  onSortOrderChange: (sortOrder: SortOrder) => void;
}

/** The compact table: only the rows near the viewport are rendered, between two spacer rows. */
export function BrowseTable({
  items,
  scopeKey,
  scrollRef,
  selectedTaskId,
  onSelect,
  onScroll,
  onEndInView,
  onPreviewOpenChange,
  sortOrder,
  onSortOrderChange,
}: BrowseTableProps) {
  const [preview, setPreview] = useState<OpenPreview | null>(null);
  const previewTaskId = preview?.taskId;
  const previewedItem = useMemo(
    () => (previewTaskId ? items.find((item) => item.task_id === previewTaskId) : undefined),
    [items, previewTaskId],
  );
  // An update removed the result or this figure of it, which reports no leave or blur.
  if (preview && preview.figureIndex >= (previewedItem?.figure_count ?? 0)) setPreview(null);
  const isPreviewOpen = preview !== null;
  useEffect(() => {
    if (!isPreviewOpen) return;
    onPreviewOpenChange(true);
    return () => onPreviewOpenChange(false);
  }, [isPreviewOpen, onPreviewOpenChange]);
  const closePreview = useCallback(() => setPreview(null), []);
  // Rows that scroll under a resting pointer must not take over a preview the keyboard moves.
  const isKeyboardPreview = preview?.anchor === null;
  const pointAt = useCallback(
    (target: FigurePreviewTarget) =>
      setPreview((current) => (current?.anchor === null ? current : target)),
    [],
  );
  const endPreview = useCallback(
    (taskId: string) =>
      setPreview((current) =>
        current?.taskId === taskId && current.anchor !== null ? null : current,
      ),
    [],
  );
  const enlarge = useCallback(
    (taskId: string | null) => setPreview(taskId ? { taskId, figureIndex: 0, anchor: null } : null),
    [],
  );
  const followCursor = useCallback((item: TaskResultListItem) => {
    setPreview((current) => {
      if (current?.anchor !== null || !item.figure_count) return null;
      return current.taskId === item.task_id
        ? current
        : { taskId: item.task_id, figureIndex: 0, anchor: null };
    });
  }, []);
  const figureCount = previewedItem?.figure_count ?? 0;
  const stepFigure = useCallback(
    (step: 1 | -1) =>
      setPreview((current) => {
        if (!current) return null;
        const figureIndex = Math.max(0, Math.min(current.figureIndex + step, figureCount - 1));
        return { ...current, figureIndex };
      }),
    [figureCount],
  );
  const { activeTaskId, setActiveTaskId } = useBrowseKeyboardNavigation({
    items,
    scrollRef,
    rowHeight: BROWSE_ROW_HEIGHT,
    fallbackViewportHeight: FALLBACK_VIEWPORT_HEIGHT,
    selectedTaskId,
    onSelect,
    onMove: followCursor,
    onOpen: closePreview,
    enlargedTaskId: previewTaskId ?? null,
    onEnlarge: enlarge,
    onStepFigure: figureCount > 1 ? stepFigure : undefined,
  });
  const open = useCallback(
    (taskId: string) => {
      setPreview(null);
      setActiveTaskId(taskId);
      onSelect(taskId);
    },
    [onSelect, setActiveTaskId],
  );

  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => BROWSE_ROW_HEIGHT,
    overscan: OVERSCAN,
    getItemKey: (index) => items[index].task_id,
    initialRect: { width: 0, height: FALLBACK_VIEWPORT_HEIGHT },
    observeElementRect: (instance, callback) =>
      observeElementRect(instance, (rect) =>
        callback(rect.height > 0 ? rect : { ...rect, height: FALLBACK_VIEWPORT_HEIGHT }),
      ),
  });
  const rows = virtualizer.getVirtualItems();
  const paddingTop = rows.length > 0 ? rows[0].start : 0;
  const paddingBottom =
    rows.length > 0 ? virtualizer.getTotalSize() - rows[rows.length - 1].end : 0;

  useScrollPrefetch(scopeKey, items, rows[0]?.index ?? 0, rows[rows.length - 1]?.index ?? 0);
  usePreviewPrefetch(scopeKey, items, preview);

  const endInView = rows.length > 0 && rows[rows.length - 1].index === items.length - 1;
  useEffect(() => {
    if (endInView) onEndInView?.();
  }, [endInView, onEndInView]);

  const keyboardTaskId = isKeyboardPreview ? previewTaskId : undefined;
  const [rowPlace, setRowPlace] = useState<{ taskId: string; anchor: HTMLElement } | null>(null);
  const firstRow = rows[0]?.index;
  const lastRow = rows[rows.length - 1]?.index;
  // Scrolling to the row renders it later, and an update may replace its thumbnails.
  useLayoutEffect(() => {
    const anchor = keyboardTaskId ? rowAnchor(scrollRef.current, keyboardTaskId) : null;
    setRowPlace((current) => {
      if (!keyboardTaskId || !anchor) return null;
      const isSame = current?.taskId === keyboardTaskId && current.anchor === anchor;
      return isSame ? current : { taskId: keyboardTaskId, anchor };
    });
  }, [keyboardTaskId, items, firstRow, lastRow, scrollRef]);
  const previewAnchor =
    preview?.anchor ?? (rowPlace && rowPlace.taskId === keyboardTaskId ? rowPlace.anchor : null);

  const handleScroll = () => {
    onScroll();
    const scroller = scrollRef.current;
    if (!keyboardTaskId || !scroller) return;
    // The cursor scrolls its row into view first, so here the user has scrolled away from it.
    const top = items.findIndex((item) => item.task_id === keyboardTaskId) * BROWSE_ROW_HEIGHT;
    const viewport =
      (scroller.clientHeight || FALLBACK_VIEWPORT_HEIGHT) -
      (scroller.querySelector("thead")?.offsetHeight ?? 0);
    const isInView =
      top + BROWSE_ROW_HEIGHT > scroller.scrollTop && top < scroller.scrollTop + viewport;
    if (!isInView) closePreview();
  };

  return (
    <>
      <div
        ref={scrollRef}
        // `useBrowsePosition` keeps the row in view when rows are added above it; the browser's
        // own scroll anchoring would move the list a second time.
        className="min-h-80 flex-1 overflow-auto rounded-lg border border-base-300 bg-base-100 [overflow-anchor:none]"
        onScroll={handleScroll}
      >
        <table
          // The app clips tables to their rounded corners, which would pin the header to the
          // table instead of the scroll container.
          className="table table-sm w-full min-w-[76rem] table-fixed overflow-visible!"
          aria-label="Task results"
          aria-rowcount={items.length + 1}
        >
          <thead className="sticky top-0 z-10 bg-base-100">
            <tr aria-rowindex={1}>
              {COLUMNS.map(({ label, width }) =>
                label === STARTED_COLUMN ? (
                  <th
                    key={label}
                    className={width}
                    aria-sort={sortOrder === "asc" ? "ascending" : "descending"}
                  >
                    <StartedSortButton sortOrder={sortOrder} onChange={onSortOrderChange} />
                  </th>
                ) : (
                  <th key={label} className={width}>
                    {label}
                  </th>
                ),
              )}
            </tr>
          </thead>
          <tbody>
            {paddingTop > 0 && <SpacerRow height={paddingTop} />}
            {rows.map(({ index, key }) => (
              <BrowseTableRow
                key={key}
                item={items[index]}
                scopeKey={scopeKey}
                // The header row is aria-rowindex 1, so body rows start at 2.
                ariaRowIndex={index + 2}
                isSelected={selectedTaskId === items[index].task_id}
                isActive={activeTaskId === items[index].task_id}
                onOpen={open}
                onPreview={pointAt}
                onPreviewEnd={endPreview}
              />
            ))}
            {paddingBottom > 0 && <SpacerRow height={paddingBottom} />}
          </tbody>
        </table>
      </div>
      {preview && previewedItem && previewAnchor && (
        <FigureHoverPreview
          item={previewedItem}
          figureIndex={preview.figureIndex}
          anchor={previewAnchor}
          scopeKey={scopeKey}
          onDismiss={closePreview}
        />
      )}
    </>
  );
}

function StartedSortButton({
  sortOrder,
  onChange,
}: {
  sortOrder: SortOrder;
  onChange: (sortOrder: SortOrder) => void;
}) {
  const isNewestFirst = sortOrder === "desc";
  const Icon = isNewestFirst ? ArrowDown : ArrowUp;
  return (
    <button
      type="button"
      className="inline-flex cursor-pointer items-center gap-1 rounded hover:text-base-content focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
      title={
        isNewestFirst
          ? "Newest first — click to sort oldest first"
          : "Oldest first — click to sort newest first"
      }
      onClick={() => onChange(isNewestFirst ? "asc" : "desc")}
    >
      {STARTED_COLUMN}
      <Icon className="h-3 w-3" aria-hidden="true" />
    </button>
  );
}

function SpacerRow({ height }: { height: number }) {
  return (
    <tr aria-hidden="true">
      <td colSpan={COLUMNS.length} className="p-0" style={{ height }} />
    </tr>
  );
}
