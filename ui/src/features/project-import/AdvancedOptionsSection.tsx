import type { ReactNode } from "react";

import { RotateCcw } from "lucide-react";

import { DisclosureButton } from "./DisclosureButton";

interface AdvancedOptionsSectionProps {
  /** ID of the collapsible panel. */
  id: string;
  expanded: boolean;
  onToggle: () => void;
  disabled: boolean;
  /** Whether an option failed validation, which is flagged while collapsed. */
  invalid: boolean;
  /** Labels of the options that differ from their defaults, listed while collapsed. */
  customized: string[];
  onReset: () => void;
  children: ReactNode;
}

/** Collapsible group of optional settings that never hides what was changed in it. */
export function AdvancedOptionsSection({
  id,
  expanded,
  onToggle,
  disabled,
  invalid,
  customized,
  onReset,
  children,
}: AdvancedOptionsSectionProps) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <DisclosureButton flush expanded={expanded} controls={id} onToggle={onToggle}>
          Advanced options
        </DisclosureButton>
        {!expanded && invalid && (
          <span className="badge badge-error badge-soft badge-sm">Needs attention</span>
        )}
        {!expanded && customized.length > 0 && (
          <ul aria-label="Customized options" className="flex min-w-0 flex-wrap gap-2">
            {customized.map((option) => (
              <li
                key={option}
                className="badge badge-info badge-soft badge-sm h-auto max-w-full wrap-anywhere"
              >
                {option}
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Kept mounted so aria-controls resolves and a failed submit can focus a field here. */}
      <div id={id} hidden={!expanded}>
        <fieldset
          className="grid gap-4 rounded-box border border-base-300 p-4 md:grid-cols-2"
          disabled={disabled}
        >
          <legend className="sr-only">Advanced options</legend>
          {children}
          <div className="flex justify-end md:col-span-2">
            <button type="button" className="btn btn-ghost btn-sm" onClick={onReset}>
              <RotateCcw data-icon="inline-start" aria-hidden="true" />
              Reset to defaults
            </button>
          </div>
        </fieldset>
      </div>
    </div>
  );
}
