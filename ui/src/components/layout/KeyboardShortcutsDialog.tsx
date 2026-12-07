"use client";

import { X } from "lucide-react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { isMacPlatform } from "@/lib/utils/keyboard";

import type { NavigationShortcut } from "./keyboardShortcuts";

interface KeyboardShortcutsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  navigationShortcuts: readonly NavigationShortcut[];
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

export function KeyboardShortcutsDialog({
  open,
  onOpenChange,
  navigationShortcuts,
  returnFocus,
}: KeyboardShortcutsDialogProps) {
  // Content only renders while open, on the client, so reading the platform here is safe.
  const mod = isMacPlatform() ? "⌘" : "Ctrl";
  const shift = isMacPlatform() ? "⇧" : "Shift";
  const general: ShortcutRow[] = [
    { keys: [mod, "K"], label: "Open command palette" },
    { keys: [mod, shift, "K"], label: "Open command palette in command mode" },
    { keys: ["/"], label: "Focus page search" },
    { keys: ["["], label: "Toggle sidebar" },
    { keys: ["?"], label: "Show keyboard shortcuts" },
    { keys: ["Esc"], label: "Close dialog / clear search" },
  ];
  const navigation: ShortcutRow[] = navigationShortcuts.map((shortcut) => ({
    keys: ["g", shortcut.key],
    label: `Go to ${shortcut.label}`,
  }));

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
              Shortcuts work anywhere outside text fields and other dialogs. For navigation, press{" "}
              <kbd className="kbd kbd-xs">g</kbd> and then the destination key.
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
        <div className="grid gap-5">
          <ShortcutList heading="General" rows={general} />
          <ShortcutList heading="Navigation" rows={navigation} />
        </div>
      </DialogContent>
    </Dialog>
  );
}
