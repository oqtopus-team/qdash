import type { ReactNode } from "react";

import { ChevronDown, ChevronRight } from "lucide-react";

interface DisclosureButtonProps {
  /** Pull the icon to the section's left edge, for a button that starts a row. */
  flush?: boolean;
  expanded: boolean;
  /** ID of the element this button shows and hides; it stays in the DOM while collapsed. */
  controls: string;
  onToggle: () => void;
  children: ReactNode;
}

/** Button that shows and hides a secondary section of the import card. */
export function DisclosureButton({
  flush = false,
  expanded,
  controls,
  onToggle,
  children,
}: DisclosureButtonProps) {
  const Icon = expanded ? ChevronDown : ChevronRight;
  return (
    <button
      type="button"
      className={`btn btn-ghost btn-sm w-fit ${flush ? "-ml-2" : ""}`}
      aria-expanded={expanded}
      aria-controls={controls}
      onClick={onToggle}
    >
      <Icon data-icon="inline-start" aria-hidden="true" />
      {children}
    </button>
  );
}
