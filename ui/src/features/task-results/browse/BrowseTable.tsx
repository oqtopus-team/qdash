import { observeElementRect, useVirtualizer } from "@tanstack/react-virtual";
import { type RefObject, useCallback, useEffect, useMemo, useState } from "react";

import { BrowseTableRow } from "@/features/task-results/browse/BrowseTableRow";
import { FigureHoverPreview } from "@/features/task-results/browse/FigureHoverPreview";
import type { FigurePreviewTarget } from "@/features/task-results/browse/FigureThumbnailStrip";
import {
  usePreviewPrefetch,
  useScrollPrefetch,
} from "@/features/task-results/browse/useFigurePrefetch";
import { useBrowseKeyboardNavigation } from "@/features/task-results/browse/useBrowseKeyboardNavigation";
import type { TaskResultListItem } from "@/schemas";

/** Every row has this height, whatever its content, so positions never need measuring. */
export const BROWSE_ROW_HEIGHT = 56;
const OVERSCAN = 6;
// Used until the scroll element reports a size, and whenever it reports none (hidden or
// layout-less environments), so the table never collapses to zero rendered rows.
const FALLBACK_VIEWPORT_HEIGHT = 600;

const COLUMNS = [
  { label: "Status", width: "w-28" },
  { label: "Task", width: "w-56" },
  { label: "Target", width: "w-24" },
  { label: "Execution", width: "w-40" },
  { label: "Started / Duration", width: "w-44" },
  { label: "Figures", width: "w-64" },
  { label: "Message", width: "" },
] as const;

interface BrowseTableProps {
  items: TaskResultListItem[];
  scopeKey: string;
  scrollRef: RefObject<HTMLDivElement | null>;
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
  onScroll: () => void;
  /** Called when the last rows come into view; absent when there is nothing more to load. */
  onEndInView?: () => void;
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
}: BrowseTableProps) {
  const [preview, setPreview] = useState<FigurePreviewTarget | null>(null);
  const previewTaskId = preview?.taskId;
  const previewedItem = useMemo(
    () => (previewTaskId ? items.find((item) => item.task_id === previewTaskId) : undefined),
    [items, previewTaskId],
  );
  // An update removed the result or this figure of it, which reports no leave or blur.
  if (preview && preview.figureIndex >= (previewedItem?.figure_count ?? 0)) setPreview(null);
  const closePreview = useCallback(() => setPreview(null), []);
  const endPreview = useCallback(
    (taskId: string) => setPreview((current) => (current?.taskId === taskId ? null : current)),
    [],
  );
  const { activeTaskId, setActiveTaskId } = useBrowseKeyboardNavigation({
    items,
    scrollRef,
    rowHeight: BROWSE_ROW_HEIGHT,
    fallbackViewportHeight: FALLBACK_VIEWPORT_HEIGHT,
    selectedTaskId,
    onSelect,
    onNavigate: closePreview,
    escapeTaken: preview !== null,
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

  return (
    <>
      <div
        ref={scrollRef}
        // `useBrowsePosition` keeps the row in view when rows are added above it; the browser's
        // own scroll anchoring would move the list a second time.
        className="min-h-80 flex-1 overflow-auto rounded-lg border border-base-300 bg-base-100 [overflow-anchor:none]"
        onScroll={onScroll}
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
              {COLUMNS.map(({ label, width }) => (
                <th key={label} className={width}>
                  {label}
                </th>
              ))}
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
                onPreview={setPreview}
                onPreviewEnd={endPreview}
              />
            ))}
            {paddingBottom > 0 && <SpacerRow height={paddingBottom} />}
          </tbody>
        </table>
      </div>
      {preview && previewedItem && (
        <FigureHoverPreview
          item={previewedItem}
          figureIndex={preview.figureIndex}
          anchor={preview.anchor}
          scopeKey={scopeKey}
          onDismiss={closePreview}
        />
      )}
    </>
  );
}

function SpacerRow({ height }: { height: number }) {
  return (
    <tr aria-hidden="true">
      <td colSpan={COLUMNS.length} className="p-0" style={{ height }} />
    </tr>
  );
}
