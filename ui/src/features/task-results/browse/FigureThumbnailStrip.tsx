import { memo, useEffect, useState } from "react";

import { FigureImage } from "@/features/task-results/browse/FigureImage";
import { useFigurePreviewUrl } from "@/features/task-results/browse/useFigurePreviewUrl";
import type { TaskResultListItem } from "@/schemas";

/** Rendered sizes of `w-56`, `w-16` and `gap-1`, which decide the thumbnails in view. */
const STRIP_WIDTH = 224;
const THUMBNAIL_PITCH = 68;

/**
 * The figure the enlarged preview shows and the thumbnail it opens beside. It names the result
 * instead of holding it, as a refresh may replace the result while the preview is open.
 */
export interface FigurePreviewTarget {
  taskId: string;
  figureIndex: number;
  anchor: HTMLElement;
}

export interface FigureStripHandlers {
  onPreview: (target: FigurePreviewTarget) => void;
  /** The pointer or the focus left a thumbnail of this result, or its row was removed. */
  onPreviewEnd: (taskId: string) => void;
  onOpen: (taskId: string) => void;
}

interface FigureThumbnailProps extends FigureStripHandlers {
  item: TaskResultListItem;
  figureIndex: number;
  figureCount: number;
  scopeKey: string;
  inView: boolean;
}

const FigureThumbnail = memo(function FigureThumbnail({
  item,
  figureIndex,
  figureCount,
  scopeKey,
  inView,
  onPreview,
  onPreviewEnd,
  onOpen,
}: FigureThumbnailProps) {
  const figure = useFigurePreviewUrl({
    scopeKey,
    item,
    figureIndex,
    variant: "thumbnail",
    enabled: inView,
  });
  const preview = (anchor: HTMLElement) => onPreview({ taskId: item.task_id, figureIndex, anchor });

  return (
    <button
      type="button"
      aria-label={`Figure ${figureIndex + 1} of ${figureCount}, ${item.task_name || "unnamed"} for ${item.qid || "unknown target"}`}
      className="h-10 w-16 shrink-0 cursor-pointer overflow-hidden rounded border border-base-300 bg-base-100 hover:border-primary focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
      onMouseEnter={(event) => preview(event.currentTarget)}
      onMouseLeave={() => onPreviewEnd(item.task_id)}
      onFocus={(event) => preview(event.currentTarget)}
      onBlur={() => onPreviewEnd(item.task_id)}
      onClick={(event) => {
        event.stopPropagation();
        onOpen(item.task_id);
      }}
    >
      <FigureImage figure={figure} alt="" />
    </button>
  );
});

interface FigureThumbnailStripProps extends FigureStripHandlers {
  item: TaskResultListItem;
  scopeKey: string;
}

/**
 * The figures of one result in stored order, in a strip of fixed size that scrolls sideways, so
 * the number of figures never changes the row. Only the thumbnails in view are loaded.
 */
export function FigureThumbnailStrip({ item, scopeKey, ...handlers }: FigureThumbnailStripProps) {
  const figureCount = item.figure_count ?? 0;
  const [firstInView, setFirstInView] = useState(0);
  const [lastInView, setLastInView] = useState(() => lastThumbnailInView(0));
  const { onPreviewEnd } = handlers;

  // A removed element reports no leave or blur, so its preview would stay open.
  useEffect(() => () => onPreviewEnd(item.task_id), [item.task_id, onPreviewEnd]);

  if (figureCount === 0) {
    return <span className="text-xs text-base-content/60">No figures</span>;
  }
  return (
    <div
      className="flex h-[52px] w-56 items-center gap-1 overflow-x-auto overflow-y-hidden [scrollbar-width:thin]"
      data-testid="figure-strip"
      onScroll={(event) => {
        const { scrollLeft } = event.currentTarget;
        setFirstInView(Math.max(0, Math.floor(scrollLeft / THUMBNAIL_PITCH)));
        setLastInView(lastThumbnailInView(scrollLeft));
      }}
    >
      {Array.from({ length: figureCount }, (_, figureIndex) => (
        <FigureThumbnail
          key={figureIndex}
          item={item}
          figureIndex={figureIndex}
          figureCount={figureCount}
          scopeKey={scopeKey}
          inView={figureIndex >= firstInView && figureIndex <= lastInView}
          {...handlers}
        />
      ))}
    </div>
  );
}

function lastThumbnailInView(scrollLeft: number): number {
  return Math.floor((scrollLeft + STRIP_WIDTH - 1) / THUMBNAIL_PITCH);
}
