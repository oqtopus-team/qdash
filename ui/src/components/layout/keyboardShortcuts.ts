import type { AppHotkeyId } from "@tanstack/react-hotkeys";

/** The event that asks the mounted GlobalKeyboardShortcuts to open its help dialog. */
const OPEN_HELP_EVENT = "qdash:open-keyboard-shortcuts";

export interface NavigationShortcut {
  /** The app hotkey (a `g` sequence) that reaches the destination. */
  id: AppHotkeyId;
  href: string;
  /** Hidden and inactive for members who cannot edit the project. */
  requiresEdit?: boolean;
}

/** Destinations reached with `g` followed by a key; bindings and labels live in `appHotkeys`. */
const NAVIGATION_SHORTCUTS: readonly NavigationShortcut[] = [
  { id: "nav.home", href: "/home" },
  { id: "nav.overview", href: "/overview" },
  { id: "nav.chip", href: "/chip" },
  { id: "nav.metrics", href: "/metrics" },
  { id: "nav.execution", href: "/execution" },
  { id: "nav.taskResults", href: "/task-results" },
  { id: "nav.analysis", href: "/analysis" },
  { id: "nav.workflow", href: "/workflow", requiresEdit: true },
  { id: "nav.forum", href: "/forum" },
  { id: "nav.settings", href: "/settings" },
];

export function getNavigationShortcuts(canEdit: boolean): NavigationShortcut[] {
  return NAVIGATION_SHORTCUTS.filter((shortcut) => canEdit || !shortcut.requiresEdit);
}

/** Navigation app hotkeys a member cannot use, so the help dialog leaves them out. */
export function getUnavailableNavigationIds(canEdit: boolean): ReadonlySet<AppHotkeyId> {
  return new Set(
    NAVIGATION_SHORTCUTS.filter((shortcut) => shortcut.requiresEdit && !canEdit).map(
      (shortcut) => shortcut.id,
    ),
  );
}

interface OpenHelpDetail {
  /** Where focus goes when the dialog closes; defaults to whatever has focus when it opens. */
  returnFocus: HTMLElement | null;
}

/**
 * Opens the keyboard shortcuts help dialog from anywhere. A caller that is itself closing, such
 * as the command palette, passes the element focus should return to, since focus is still
 * inside the caller at this point.
 */
export function openKeyboardShortcutsHelp(returnFocus?: HTMLElement | null): void {
  const fallback = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  window.dispatchEvent(
    new CustomEvent<OpenHelpDetail>(OPEN_HELP_EVENT, {
      detail: { returnFocus: returnFocus === undefined ? fallback : returnFocus },
    }),
  );
}

export function subscribeOpenKeyboardShortcutsHelp(
  listener: (returnFocus: HTMLElement | null) => void,
): () => void {
  const handle = (event: Event) => {
    listener(
      event instanceof CustomEvent
        ? (event as CustomEvent<OpenHelpDetail>).detail.returnFocus
        : null,
    );
  };
  window.addEventListener(OPEN_HELP_EVENT, handle);
  return () => window.removeEventListener(OPEN_HELP_EVENT, handle);
}
