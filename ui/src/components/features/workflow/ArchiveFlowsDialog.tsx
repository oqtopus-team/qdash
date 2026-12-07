"use client";

import { useState } from "react";

import { Archive } from "lucide-react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { ARCHIVE_EXPLANATION, workflowCount } from "@/lib/flowArchive";

/** Confirms archiving one or more workflows; it cannot be dismissed while the archive runs. */
export function ArchiveFlowsDialog({
  names,
  pending,
  progress,
  onCancel,
  onConfirm,
}: {
  names: readonly string[];
  pending: boolean;
  /** Workflows processed so far, shown while a multi-workflow archive runs. */
  progress?: number;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const single = names.length === 1;
  // The dialog opens without a Radix trigger, so remember what had focus (the archive button)
  // before the dialog takes it, and hand focus back there when the dialog closes.
  const [returnFocus] = useState(() =>
    typeof document !== "undefined" && document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null,
  );
  return (
    <Dialog open onOpenChange={(open) => !open && !pending && onCancel()}>
      <DialogContent
        className="max-w-md"
        onCloseAutoFocus={(event) => {
          if (!returnFocus?.isConnected) return;
          event.preventDefault();
          returnFocus.focus({ preventScroll: true });
        }}
      >
        <DialogTitle>
          {single ? "Archive workflow" : `Archive ${workflowCount(names.length)}`}
        </DialogTitle>
        <DialogDescription className="mt-2 text-sm text-base-content/70">
          {ARCHIVE_EXPLANATION}
        </DialogDescription>
        <ul
          className="mt-3 max-h-48 space-y-1 overflow-y-auto rounded-box bg-base-200 p-3 text-sm"
          aria-label="Workflows to archive"
        >
          {names.map((name) => (
            <li key={name} className="truncate font-medium">
              {name}
            </li>
          ))}
        </ul>
        {pending && !single && progress !== undefined && (
          <p className="mt-3 text-xs text-base-content/70" aria-live="polite">
            Processed {progress} of {names.length}…
          </p>
        )}
        <div className="modal-action">
          <button type="button" className="btn btn-ghost" onClick={onCancel} disabled={pending}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={onConfirm}
            disabled={pending || names.length === 0}
          >
            {pending ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
            ) : (
              <Archive data-icon="inline-start" />
            )}
            {single ? "Archive" : `Archive ${workflowCount(names.length)}`}
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
