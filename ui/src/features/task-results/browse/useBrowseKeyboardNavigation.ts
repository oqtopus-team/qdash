import { useHotkey, useHotkeys } from "@tanstack/react-hotkeys";
import { type RefObject, useState } from "react";

import { appHotkeys } from "@/lib/appHotkeys";
import { isCharacterShortcutBlocked } from "@/lib/utils/keyboard";
import type { TaskResultListItem } from "@/schemas";

const clamp = (value: number, max: number) => Math.max(0, Math.min(value, max));

/** Controls that take Space for themselves. */
const SPACE_TAKING_SELECTOR = [
  "button",
  "a",
  "summary",
  "input",
  "textarea",
  "select",
  "[contenteditable]",
  '[role="button"]',
  '[role="tab"]',
  '[role="checkbox"]',
  '[role="switch"]',
  '[role="listbox"]',
].join(", ");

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
  /** Called before the cursor moves to a result, or stays on it at an end of the list. */
  onMove: (item: TaskResultListItem) => void;
  /** Called before the cursor's result opens. */
  onOpen: () => void;
  /** The result with an enlarged figure, which takes the next Escape. */
  enlargedTaskId: string | null;
  /** Enlarge the first figure of a result; null closes the enlarged one. */
  onEnlarge: (taskId: string | null) => void;
  /** Enlarge the next or previous figure of the same result; absent when it has no other. */
  onStepFigure?: (step: 1 | -1) => void;
}

interface BrowseKeyboardNavigation {
  activeTaskId: string | null;
  /** Put the cursor on a result, as opening one with the pointer does. */
  setActiveTaskId: (taskId: string | null) => void;
}

/**
 * Vim-like keys for the compact table: they move a row cursor, keep its row in view, open its
 * preview, and enlarge its figures. The cursor names its result rather than a position, so it stays on it when rows are
 * added above. Without one, moving starts from the previewed row or else the first row in view.
 */
export function useBrowseKeyboardNavigation({
  items,
  scrollRef,
  rowHeight,
  fallbackViewportHeight,
  selectedTaskId,
  onSelect,
  onMove,
  onOpen,
  enlargedTaskId,
  onEnlarge,
  onStepFigure,
}: BrowseKeyboardNavigationOptions): BrowseKeyboardNavigation {
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);

  const indexOf = (taskId: string | null) =>
    taskId === null ? -1 : items.findIndex((item) => item.task_id === taskId);

  /** The height the rows have below the sticky header. */
  const rowsViewport = (scroller: HTMLElement) =>
    (scroller.clientHeight || fallbackViewportHeight) -
    (scroller.querySelector("thead")?.offsetHeight ?? 0);

  const scrollIntoView = (scroller: HTMLElement, index: number) => {
    const top = index * rowHeight;
    const lowestTop = top + rowHeight - rowsViewport(scroller);
    if (scroller.scrollTop > top) scroller.scrollTop = top;
    else if (scroller.scrollTop < lowestTop) scroller.scrollTop = lowestTop;
  };

  const moveTo = (target: number) => {
    const scroller = scrollRef.current;
    if (!scroller || items.length === 0) return;
    const index = clamp(target, items.length - 1);
    onMove(items[index]);
    // A button focused earlier would otherwise keep Enter for itself.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();

    scrollIntoView(scroller, index);
    const taskId = items[index].task_id;
    setActiveTaskId(taskId);
    if (selectedTaskId !== null && selectedTaskId !== taskId) onSelect(taskId);
  };

  /** The row the keys start from: the cursor's, or else the previewed one; -1 without either. */
  const currentIndex = () => {
    const active = indexOf(activeTaskId);
    return active === -1 ? indexOf(selectedTaskId) : active;
  };
  const firstIndexInView = () => Math.ceil((scrollRef.current?.scrollTop ?? 0) / rowHeight);

  const moveBy = (step: number) => {
    const current = currentIndex();
    // The first press shows the cursor where the user is looking.
    moveTo(current === -1 ? firstIndexInView() : current + step);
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
    onOpen();
    onSelect(activeTaskId);
  };

  const toggleFigure = () => {
    const scroller = scrollRef.current;
    if (!scroller || items.length === 0) return;
    const current = currentIndex();
    const index = current === -1 ? clamp(firstIndexInView(), items.length - 1) : current;
    const { task_id: taskId, figure_count: figureCount } = items[index];
    setActiveTaskId(taskId);
    if (enlargedTaskId === taskId) {
      onEnlarge(null);
    } else if ((figureCount ?? 0) > 0) {
      // The row may have been scrolled away from its cursor.
      scrollIntoView(scroller, index);
      onEnlarge(taskId);
    }
  };

  // Arrow, paging and Enter keys belong to whatever has focus outside the view, such as the
  // preview sidebar, which scrolls with them. The browser keeps its default action then.
  const key = (run: () => void) => (event: KeyboardEvent) => {
    const typesCharacter = event.key.length === 1;
    if (!typesCharacter && !isFocusInView(scrollRef.current)) return;
    event.preventDefault();
    run();
  };

  const onSpace = (event: KeyboardEvent) => {
    if (document.activeElement?.closest(SPACE_TAKING_SELECTOR)) return;
    if (!isFocusInView(scrollRef.current)) return;
    // Held down, it would otherwise scroll the page.
    event.preventDefault();
    if (!event.repeat) toggleFigure();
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
      { hotkey: appHotkeys["taskResults.previewFigure"], callback: onSpace },
    ],
    { enabled: isNavigationAllowed, preventDefault: false, stopPropagation: false },
  );
  // Without an enlarged figure, the arrows scroll the table sideways.
  useHotkeys(
    [
      { hotkey: appHotkeys["taskResults.nextFigure"], callback: key(() => onStepFigure?.(1)) },
      { hotkey: appHotkeys["taskResults.previousFigure"], callback: key(() => onStepFigure?.(-1)) },
    ],
    {
      enabled: () => onStepFigure !== undefined && isNavigationAllowed(),
      preventDefault: false,
      stopPropagation: false,
    },
  );
  // An open sidebar or figure takes Escape first, through its own layer.
  useHotkey("Escape", () => setActiveTaskId(null), {
    conflictBehavior: "allow",
    enabled: () =>
      activeTaskId !== null &&
      selectedTaskId === null &&
      enlargedTaskId === null &&
      isNavigationAllowed(),
  });

  return { activeTaskId, setActiveTaskId };
}
