/** How long the `g` chord waits for its second key. */
export const CHORD_TIMEOUT_MS = 1000;

/** The event that asks the mounted GlobalKeyboardShortcuts to open its help dialog. */
const OPEN_HELP_EVENT = "qdash:open-keyboard-shortcuts";

export interface NavigationShortcut {
  key: string;
  href: string;
  label: string;
  /** Hidden and inactive for members who cannot edit the project. */
  requiresEdit?: boolean;
}

/** Destinations reached with `g` followed by the key. */
const NAVIGATION_SHORTCUTS: readonly NavigationShortcut[] = [
  { key: "h", href: "/home", label: "Home" },
  { key: "o", href: "/overview", label: "Overview" },
  { key: "c", href: "/chip", label: "Chip" },
  { key: "m", href: "/metrics", label: "Metrics" },
  { key: "e", href: "/execution", label: "Execution" },
  { key: "t", href: "/task-results", label: "Task Results" },
  { key: "a", href: "/analysis", label: "Analysis" },
  { key: "w", href: "/workflow", label: "Workflow", requiresEdit: true },
  { key: "f", href: "/forum", label: "Forum" },
  { key: "s", href: "/settings", label: "Settings" },
];

export function getNavigationShortcuts(canEdit: boolean): NavigationShortcut[] {
  return NAVIGATION_SHORTCUTS.filter((shortcut) => canEdit || !shortcut.requiresEdit);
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
