import { useHotkey, useHotkeys } from "@tanstack/react-hotkeys";
import { type RefObject, useState } from "react";

import { appHotkeys } from "@/lib/appHotkeys";
import { isCharacterShortcutBlocked } from "@/lib/utils/keyboard";
import type { TaskResultListItem } from "@/schemas";

const clamp = (value: number, max: number) => Math.max(0, Math.min(value, max));

/** Whether focus is on nothing in particular or inside the view that holds the table. */
function isFocusInView(scroller: HTMLElement | null): boolean {
  const active = document.activeElement;
  if (!active || active === document.body) return true;
  return scroller?.closest("section")?.contains(active) ?? false;
}

function isNavigationAllowed(): boolean {
  return !isCharacterShortcutBlocked() && document.querySelector('[role="listbox"]') === null;
}

interface BrowseKeyboardNavigationOptions {
  items: readonly TaskResultListItem[];
  /** The table's scroll container: a sticky header, then rows of `rowHeight` pixels each. */
  scrollRef: RefObject<HTMLDivElement | null>;
  rowHeight: number;
  /** The height assumed while the scroll container reports none. */
  fallbackViewportHeight: number;
  /** The previewed result; while there is one, the preview follows the cursor. */
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
  /** Called before the cursor moves or opens its row. */
  onNavigate: () => void;
  /** Whether something over the table takes the next Escape. */
  escapeTaken: boolean;
}

interface BrowseKeyboardNavigation {
  activeTaskId: string | null;
  /** Put the cursor on a result, as opening one with the pointer does. */
  setActiveTaskId: (taskId: string | null) => void;
}

/**
 * Vim-like keys for the compact table: they move a row cursor, keep its row in view, and open its
 * preview. The cursor names its result rather than a position, so it stays on it when rows are
 * added above. Without one, moving starts from the previewed row or else the first row in view.
 */
export function useBrowseKeyboardNavigation({
  items,
  scrollRef,
  rowHeight,
  fallbackViewportHeight,
  selectedTaskId,
  onSelect,
  onNavigate,
  escapeTaken,
}: BrowseKeyboardNavigationOptions): BrowseKeyboardNavigation {
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);

  const indexOf = (taskId: string | null) =>
    taskId === null ? -1 : items.findIndex((item) => item.task_id === taskId);

  /** The height the rows have below the sticky header. */
  const rowsViewport = (scroller: HTMLElement) =>
    (scroller.clientHeight || fallbackViewportHeight) -
    (scroller.querySelector("thead")?.offsetHeight ?? 0);

  const moveTo = (target: number) => {
    const scroller = scrollRef.current;
    if (!scroller || items.length === 0) return;
    onNavigate();
    // A button focused earlier would otherwise keep Enter for itself.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();

    const index = clamp(target, items.length - 1);
    const top = index * rowHeight;
    const lowestTop = top + rowHeight - rowsViewport(scroller);
    if (scroller.scrollTop > top) scroller.scrollTop = top;
    else if (scroller.scrollTop < lowestTop) scroller.scrollTop = lowestTop;

    const taskId = items[index].task_id;
    setActiveTaskId(taskId);
    if (selectedTaskId !== null && selectedTaskId !== taskId) onSelect(taskId);
  };

  const moveBy = (step: number) => {
    const active = indexOf(activeTaskId);
    const current = active === -1 ? indexOf(selectedTaskId) : active;
    // The first press shows the cursor where the user is looking.
    if (current === -1) moveTo(Math.ceil((scrollRef.current?.scrollTop ?? 0) / rowHeight));
    else moveTo(current + step);
  };

  const moveByHalfPage = (direction: 1 | -1) => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    const viewport = rowsViewport(scroller);
    const step = direction * Math.max(1, Math.floor(viewport / rowHeight / 2));
    scroller.scrollTop = clamp(
      scroller.scrollTop + step * rowHeight,
      items.length * rowHeight - viewport,
    );
    moveBy(step);
  };

  const openActive = () => {
    if (activeTaskId === null || indexOf(activeTaskId) === -1) return;
    onNavigate();
    onSelect(activeTaskId);
  };

  // Arrow, paging and Enter keys belong to whatever has focus outside the view, such as the
  // preview sidebar, which scrolls with them. The browser keeps its default action then.
  const key = (run: () => void) => (event: KeyboardEvent) => {
    const typesCharacter = event.key.length === 1;
    if (!typesCharacter && !isFocusInView(scrollRef.current)) return;
    event.preventDefault();
    run();
  };

  useHotkeys(
    [
      { hotkey: appHotkeys["taskResults.nextRow"], callback: key(() => moveBy(1)) },
      { hotkey: appHotkeys["taskResults.previousRow"], callback: key(() => moveBy(-1)) },
      { hotkey: appHotkeys["taskResults.halfPageDown"], callback: key(() => moveByHalfPage(1)) },
      { hotkey: appHotkeys["taskResults.halfPageUp"], callback: key(() => moveByHalfPage(-1)) },
      { hotkey: appHotkeys["taskResults.firstRow"], callback: key(() => moveTo(0)) },
      { hotkey: appHotkeys["taskResults.lastRow"], callback: key(() => moveTo(items.length - 1)) },
      { hotkey: appHotkeys["taskResults.openRow"], callback: key(openActive) },
    ],
    { enabled: isNavigationAllowed, preventDefault: false, stopPropagation: false },
  );
  // An open sidebar or figure takes Escape first, through its own layer.
  useHotkey("Escape", () => setActiveTaskId(null), {
    conflictBehavior: "allow",
    enabled: () =>
      activeTaskId !== null && selectedTaskId === null && !escapeTaken && isNavigationAllowed(),
  });

  return { activeTaskId, setActiveTaskId };
}
