"use client";

import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { CommandItem } from "@/components/ui/Command";

import type { PaletteView } from "./paletteState";

/** What every palette view needs from the palette to run a selection. */
export interface PaletteActions {
  /** Navigates, or opens a new tab when the selection was made with Cmd/Ctrl held. */
  openHref: (href: string) => void;
  close: () => void;
  enter: (view: PaletteView, options?: { replace?: boolean }) => void;
}

interface PaletteItemProps {
  value: string;
  icon: LucideIcon;
  label: ReactNode;
  /** Short trailing text, such as the item's kind. */
  hint?: ReactNode;
  keywords?: string[];
  disabled?: boolean;
  onSelect: () => void;
}

export function PaletteItem({
  value,
  icon: Icon,
  label,
  hint,
  keywords,
  disabled,
  onSelect,
}: PaletteItemProps) {
  return (
    <CommandItem value={value} keywords={keywords} disabled={disabled} onSelect={onSelect}>
      <Icon size={15} className="shrink-0 opacity-60" aria-hidden="true" />
      <span className="min-w-0 truncate">{label}</span>
      {hint != null && (
        <span className="ml-auto shrink-0 text-xs text-base-content/40">{hint}</span>
      )}
    </CommandItem>
  );
}
