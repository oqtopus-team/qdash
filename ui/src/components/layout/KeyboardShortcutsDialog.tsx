import { useAppHotkeyList, useFormatForDisplay } from "@tanstack/react-hotkeys";
import type { AppHotkeyId } from "@tanstack/react-hotkeys";
import { X } from "lucide-react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { HOTKEY_GROUPS } from "@/lib/appHotkeys";

interface KeyboardShortcutsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** App hotkeys to leave out, such as navigation the member cannot use. */
  unavailableIds: ReadonlySet<AppHotkeyId>;
  /** The element focus returns to on close; the dialog has no Radix trigger to return to. */
  returnFocus: HTMLElement | null;
}

interface ShortcutRow {
  keys: string[];
  label: string;
}

function ShortcutList({ heading, rows }: { heading: string; rows: ShortcutRow[] }) {
  return (
    <section>
      <h3 className="mb-2 text-sm font-medium text-base-content/70">{heading}</h3>
      <dl className="divide-y divide-base-content/10 rounded-[var(--radius-box)] border border-base-content/10">
        {rows.map((row) => (
          <div key={row.label} className="flex items-center justify-between gap-4 px-3 py-2">
            <dt className="text-sm text-base-content">{row.label}</dt>
            <dd className="flex shrink-0 items-center gap-1">
              {row.keys.map((key, index) => (
                <kbd key={`${key}-${index}`} className="kbd kbd-sm">
                  {key}
                </kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** Keycaps for a label in parts: one per key of a chord, or every key of a sequence in order. */
function keycaps(parts: string | string[] | string[][]): string[] {
  return typeof parts === "string" ? [parts] : parts.flat();
}

/**
 * The cheat sheet, built from the app hotkey catalog with platform-aware labels. It renders
 * only inside the open dialog, so it subscribes to registrations only while shown.
 */
function ShortcutGroups({ unavailableIds }: { unavailableIds: ReadonlySet<AppHotkeyId> }) {
  const items = useAppHotkeyList();
  const formatForDisplay = useFormatForDisplay();
  const groups = HOTKEY_GROUPS.map((heading) => ({
    heading,
    rows: items.flatMap(({ appHotkey }): ShortcutRow[] => {
      const { hotkey, meta } = appHotkey;
      if (!hotkey || meta?.group !== heading || unavailableIds.has(appHotkey.id)) return [];
      return [
        {
          keys: keycaps(formatForDisplay(hotkey, { parts: true })),
          label: meta.name ?? appHotkey.id,
        },
      ];
    }),
  })).filter((group) => group.rows.length > 0);

  return (
    <div className="grid gap-5">
      {groups.map((group) => (
        <ShortcutList key={group.heading} heading={group.heading} rows={group.rows} />
      ))}
    </div>
  );
}

export function KeyboardShortcutsDialog({
  open,
  onOpenChange,
  unavailableIds,
  returnFocus,
}: KeyboardShortcutsDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-w-xl"
        onCloseAutoFocus={(event) => {
          if (!returnFocus?.isConnected) return;
          event.preventDefault();
          returnFocus.focus({ preventScroll: true });
        }}
      >
        <div className="mb-4 flex items-start justify-between gap-4">
          <div>
            <DialogTitle className="text-sm font-medium">Keyboard shortcuts</DialogTitle>
            <DialogDescription className="mt-1 text-sm text-base-content/70">
              Single-key shortcuts work anywhere outside text fields and other dialogs. Task
              Results, editor, and chat shortcuts work on their own pages. For navigation, press{" "}
              <kbd className="kbd kbd-xs">G</kbd> and then the destination key.
            </DialogDescription>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-square"
            aria-label="Close"
            onClick={() => onOpenChange(false)}
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
        <ShortcutGroups unavailableIds={unavailableIds} />
      </DialogContent>
    </Dialog>
  );
}
