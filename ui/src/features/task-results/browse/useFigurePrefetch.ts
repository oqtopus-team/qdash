import { useEffect, useRef } from "react";

import { figurePreviewCache } from "@/features/task-results/browse/figureLoader";
import {
  type FigurePreviewVariant,
  figureVersion,
} from "@/features/task-results/browse/figurePreviewCache";
import type { FigurePreviewTarget } from "@/features/task-results/browse/FigureThumbnailStrip";
import type { TaskResultListItem } from "@/schemas";

/** Rows around the enlarged figure's own, in the order the pointer or the focus may reach them. */
const NEIGHBOR_OFFSETS = [-1, 1, -2, 2];
const ROWS_AHEAD = 10;
const THUMBNAILS_PER_ROW = 2;

/** Load a figure in the background; the result may lack it or not exist. */
function prefetch(
  scopeKey: string,
  item: TaskResultListItem | undefined,
  figureIndex: number,
  variant: FigurePreviewVariant,
): void {
  if (!item || figureIndex >= (item.figure_count ?? 0)) return;
  const version = figureVersion(item);
  figurePreviewCache.prefetch(scopeKey, { taskId: item.task_id, version, figureIndex, variant });
}

/**
 * While a figure is enlarged, loads the ones likely to be enlarged next: the next figure of its
 * result, and the first figure of the rows around it.
 */
export function usePreviewPrefetch(
  scopeKey: string,
  items: readonly TaskResultListItem[],
  target: FigurePreviewTarget | null,
): void {
  useEffect(() => {
    if (!target) return;
    prefetch(scopeKey, target.item, target.figureIndex + 1, "preview");
    const row = items.findIndex((item) => item.task_id === target.item.task_id);
    if (row === -1) return;
    for (const offset of NEIGHBOR_OFFSETS) prefetch(scopeKey, items[row + offset], 0, "preview");
  }, [scopeKey, items, target]);
}

/**
 * Once the table scrolls, loads the first thumbnails of the rows that come next in that
 * direction, nearest first. `firstRow` and `lastRow` are the ends of the rendered rows.
 */
export function useScrollPrefetch(
  scopeKey: string,
  items: readonly TaskResultListItem[],
  firstRow: number,
  lastRow: number,
): void {
  const scroll = useRef({ firstRow, step: 0 });
  useEffect(() => {
    const previous = scroll.current;
    const step = Math.sign(firstRow - previous.firstRow) || previous.step;
    scroll.current = { firstRow, step };
    if (step === 0) return;
    const edge = step > 0 ? lastRow : firstRow;
    for (let ahead = 1; ahead <= ROWS_AHEAD; ahead += 1) {
      const item = items[edge + step * ahead];
      for (let figureIndex = 0; figureIndex < THUMBNAILS_PER_ROW; figureIndex += 1) {
        prefetch(scopeKey, item, figureIndex, "thumbnail");
      }
    }
  }, [scopeKey, items, firstRow, lastRow]);
}
