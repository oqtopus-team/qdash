import type { Ref } from "react";

import { CircleAlert, Plus, RotateCcw, Save } from "lucide-react";

import { DisabledReason } from "@/components/ui/DisabledReason";

import { MAX_PANELS } from "./dashboardDraft";

interface DashboardEditToolbarProps {
  ref: Ref<HTMLDivElement>;
  isNew: boolean;
  dirty: boolean;
  busy: boolean;
  /** Why Save would be refused, when it is known beforehand. */
  saveBlocked: string | null;
  panelCount: number;
  onAddPanel: () => void;
  onDiscard: () => void;
  onSave: () => void;
  onDone: () => void;
}

/** Sticky edit-mode toolbar: unsaved status, Add panel, Discard, Save and Done. */
export function DashboardEditToolbar({
  ref,
  isNew,
  dirty,
  busy,
  saveBlocked,
  panelCount,
  onAddPanel,
  onDiscard,
  onSave,
  onDone,
}: DashboardEditToolbarProps) {
  return (
    <div
      ref={ref}
      role="toolbar"
      aria-label="Edit dashboard"
      tabIndex={-1}
      className="sticky top-0 z-20 mb-4 flex flex-wrap items-center gap-2 rounded-[var(--radius-box)] border border-base-content/10 bg-base-100 p-2"
    >
      <span className="px-1 text-sm font-medium">{isNew ? "New dashboard" : "Editing"}</span>
      {dirty ? (
        <span className="inline-flex items-center gap-1 text-xs text-warning">
          <CircleAlert className="h-3.5 w-3.5" aria-hidden="true" />
          Unsaved changes
        </span>
      ) : (
        <span className="text-xs text-base-content/60">No unsaved changes</span>
      )}
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="btn btn-sm"
          disabled={panelCount >= MAX_PANELS}
          title={panelCount >= MAX_PANELS ? `At most ${MAX_PANELS} panels` : undefined}
          onClick={onAddPanel}
        >
          <Plus data-icon="inline-start" aria-hidden="true" />
          Add panel
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          disabled={!dirty || busy}
          onClick={onDiscard}
        >
          <RotateCcw data-icon="inline-start" aria-hidden="true" />
          Discard
        </button>
        <DisabledReason reason={saveBlocked}>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={!dirty || busy || saveBlocked !== null}
            onClick={onSave}
          >
            {busy ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
            ) : (
              <Save data-icon="inline-start" aria-hidden="true" />
            )}
            Save
          </button>
        </DisabledReason>
        {!isNew && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onDone}>
            Done
          </button>
        )}
      </div>
    </div>
  );
}
