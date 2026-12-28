import { type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";

import type { TaskResultListItem } from "@/schemas";

const STORAGE_PREFIX = "qdash_task_results_position:";
/**
 * Pages loaded in search of a stored row beyond those its old place needs. The row may be further
 * down now, or gone, and looking for it must not load a whole large project.
 */
const EXTRA_RESTORE_PAGES = 5;

/** A scroll position as the first row in view and how far that row is scrolled out. */
interface ScrollPosition {
  scrollTop: number;
  anchorId: string | null;
  anchorOffset: number;
}

interface StoredPosition extends ScrollPosition {
  /** The previewed result. */
  taskId: string | null;
}

const numberOr0 = (value: unknown) => (typeof value === "number" ? value : 0);
const stringOrNull = (value: unknown) => (typeof value === "string" ? value : null);

function readPosition(key: string): StoredPosition {
  let stored: Partial<Record<keyof StoredPosition, unknown>> = {};
  try {
    const parsed: unknown = JSON.parse(window.sessionStorage.getItem(STORAGE_PREFIX + key) ?? "");
    if (typeof parsed === "object" && parsed !== null) stored = parsed;
  } catch {
    // Nothing usable is stored: start at the top.
  }
  return {
    scrollTop: numberOr0(stored.scrollTop),
    anchorId: stringOrNull(stored.anchorId),
    anchorOffset: numberOr0(stored.anchorOffset),
    taskId: stringOrNull(stored.taskId),
  };
}

function writePosition(key: string, position: StoredPosition): void {
  try {
    if (position.scrollTop > 0 || position.taskId) {
      window.sessionStorage.setItem(STORAGE_PREFIX + key, JSON.stringify(position));
    } else {
      window.sessionStorage.removeItem(STORAGE_PREFIX + key);
    }
  } catch {
    // Denied or full: the position is not remembered.
  }
}

function positionAt(
  items: readonly TaskResultListItem[],
  scrollTop: number,
  rowHeight: number,
): ScrollPosition {
  const first = Math.floor(scrollTop / rowHeight);
  return {
    scrollTop,
    anchorId: items[first]?.task_id ?? null,
    anchorOffset: scrollTop - first * rowHeight,
  };
}

/**
 * How many rows down the row at index `first` moved from `before` to `after`. When that row is
 * gone, the nearest one still listed counts instead, those below it first.
 */
function rowShift(
  before: readonly TaskResultListItem[],
  after: readonly TaskResultListItem[],
  first: number,
): number {
  const indexAfter = new Map(after.map((item, index) => [item.task_id, index]));
  for (let index = first; index < before.length; index += 1) {
    const moved = indexAfter.get(before[index].task_id);
    if (moved !== undefined) return moved - index;
  }
  for (let index = Math.min(first, before.length) - 1; index >= 0; index -= 1) {
    const moved = indexAfter.get(before[index].task_id);
    if (moved !== undefined) return moved - index;
  }
  return 0;
}

interface BrowsePositionOptions {
  /** Names the list: the project and its filters. Another list starts at its top. */
  listKey: string;
  scrollRef: RefObject<HTMLDivElement | null>;
  /** The rows known now, in order, each `rowHeight` pixels high. */
  items: readonly TaskResultListItem[];
  rowHeight: number;
  /** No further rows are on their way, so a longer list need not be waited for. */
  settled: boolean;
  /** Whether `loadMore` can bring further rows; false at the end of the list or after an error. */
  canLoadMore: boolean;
  /** The most rows `loadMore` brings at once. */
  pageSize: number;
  loadMore: () => void;
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
}

/**
 * Keeps the rows in view where they are when an update adds or removes rows above them; a list
 * at its top stays there and shows what is new. It also remembers the position and the
 * previewed result of a list for this tab, and brings both back when the user returns to it,
 * such as from a result's full page, loading further pages when the position lies beyond the
 * first. Returns the table's scroll handler.
 */
export function useBrowsePosition({
  listKey,
  scrollRef,
  items,
  rowHeight,
  settled,
  canLoadMore,
  pageSize,
  loadMore,
  selectedTaskId,
  onSelect,
}: BrowsePositionOptions): () => void {
  const [stored] = useState(() => readPosition(listKey));
  // The position to return to once enough rows have loaded; null after that.
  const pending = useRef<ScrollPosition | null>(stored.scrollTop > 0 ? stored : null);
  const restorePages = useRef(
    Math.ceil(stored.scrollTop / rowHeight / pageSize) + EXTRA_RESTORE_PAGES,
  );
  const latest = useRef({ listKey, taskId: selectedTaskId, items, scrollTop: 0 });

  useLayoutEffect(() => {
    const previous = latest.current;
    const scroller = scrollRef.current;
    latest.current = { ...previous, listKey, taskId: selectedTaskId, items };
    const moveTo = (scrollTop: number) => {
      latest.current.scrollTop = scrollTop;
      if (scroller) scroller.scrollTop = scrollTop;
    };

    if (previous.listKey !== listKey) {
      pending.current = null;
      moveTo(0);
      return;
    }
    if (pending.current) {
      const { scrollTop, anchorId, anchorOffset } = pending.current;
      const index = anchorId ? items.findIndex((item) => item.task_id === anchorId) : -1;
      const target = index === -1 ? scrollTop : index * rowHeight + anchorOffset;
      const found = index !== -1 || !anchorId;
      // Without a match so far there is no table, though a further page may bring the row.
      const reachable = !!scroller && items.length * rowHeight >= target + scroller.clientHeight;
      if (!(found && reachable)) {
        if (!settled) return;
        if (canLoadMore && restorePages.current > 0) {
          restorePages.current -= 1;
          loadMore();
          return;
        }
      }
      if (scroller) {
        pending.current = null;
        moveTo(target);
        return;
      }
    }
    if (!scroller) {
      // The table is not on screen; it comes back at its top.
      latest.current.scrollTop = 0;
      return;
    }
    if (previous.items === items || previous.scrollTop === 0) return;
    const first = Math.floor(previous.scrollTop / rowHeight);
    const shift = rowShift(previous.items, items, first);
    if (shift !== 0) moveTo(Math.max(0, previous.scrollTop + shift * rowHeight));
  }, [listKey, selectedTaskId, items, rowHeight, settled, canLoadMore, loadMore, scrollRef]);

  useEffect(() => {
    if (stored.taskId && !selectedTaskId) onSelect(stored.taskId);
    // Only the first render returns to a stored result.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const save = () => {
      const { listKey: key, taskId, items: rows, scrollTop } = latest.current;
      const position = pending.current ?? positionAt(rows, scrollTop, rowHeight);
      writePosition(key, { ...position, taskId });
    };
    window.addEventListener("pagehide", save);
    return () => {
      window.removeEventListener("pagehide", save);
      save();
    };
  }, [rowHeight]);

  return () => {
    const scrollTop = scrollRef.current?.scrollTop ?? 0;
    // Scrolling before the stored position is reached means the user has moved on from it.
    if (scrollTop > 0) pending.current = null;
    if (pending.current === null) latest.current.scrollTop = scrollTop;
  };
}
