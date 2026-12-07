"use client";

import { X } from "lucide-react";

import { isMacPlatform } from "@/lib/utils/keyboard";

import { PAGE_SCOPE_LABELS, VIEW_LABELS, type PageScope, type PaletteView } from "./paletteState";

interface ScopeChipsProps {
  pageScope: PageScope | null;
  stack: readonly PaletteView[];
  onRemovePageScope: () => void;
  /** Removes the chip at `index` and every chip after it. */
  onTruncate: (index: number) => void;
}

function ScopeChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  return (
    <span className="badge badge-soft badge-primary badge-sm shrink-0 gap-0.5 pe-0.5">
      {label}
      {/* Backspace removes chips from the keyboard; this button is a pointer shortcut, and
          keeping focus in the input lets typing continue after a click. */}
      <button
        type="button"
        tabIndex={-1}
        className="btn btn-ghost btn-circle btn-xs size-4 min-h-0"
        aria-label={`Remove ${label} scope`}
        onMouseDown={(event) => event.preventDefault()}
        onClick={onRemove}
      >
        <X className="size-3" aria-hidden="true" />
      </button>
    </span>
  );
}

/** The active page scope, mode, and subpage, shown inline before the search text. */
export function ScopeChips({ pageScope, stack, onRemovePageScope, onTruncate }: ScopeChipsProps) {
  if (!pageScope && stack.length === 0) return null;
  return (
    <span className="flex shrink-0 items-center gap-1">
      {pageScope && <ScopeChip label={PAGE_SCOPE_LABELS[pageScope]} onRemove={onRemovePageScope} />}
      {stack.map((view, index) => (
        <ScopeChip key={view} label={VIEW_LABELS[view]} onRemove={() => onTruncate(index)} />
      ))}
    </span>
  );
}

function Hint({ keys, label }: { keys: string[]; label: string }) {
  return (
    <span className="flex items-center gap-1.5">
      {keys.map((key) => (
        <kbd key={key} className="kbd kbd-xs">
          {key}
        </kbd>
      ))}
      {label}
    </span>
  );
}

/** Keyboard hints; touch layouts have no keyboard to hint at. */
export function PaletteFooter({ scoped, inMode }: { scoped: boolean; inMode: boolean }) {
  // The footer renders only inside the open dialog, on the client, so the platform is known.
  const mod = isMacPlatform() ? "⌘" : "Ctrl";
  return (
    <div className="hidden flex-wrap items-center gap-x-4 gap-y-1 border-t border-base-content/10 px-4 py-2 text-xs text-base-content/50 sm:flex">
      <Hint keys={["↑", "↓"]} label="Navigate" />
      <Hint keys={["Enter"]} label="Run" />
      <Hint keys={[`${mod}↵`]} label="New tab" />
      {scoped && <Hint keys={["⌫"]} label="Clear scope" />}
      {!inMode && <Hint keys={["?"]} label="Modes" />}
      <Hint keys={["Esc"]} label="Close" />
    </div>
  );
}
