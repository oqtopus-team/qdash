import { Database, FileJson, Image, RotateCw, X } from "lucide-react";
import type { ReactNode } from "react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

export interface DownloadOptions {
  figureImages: boolean;
  jsonFigures: boolean;
  rawData: boolean;
}

export interface DownloadItemCounts {
  figureImages: number;
  jsonFigures: number;
  rawData: number;
}

interface DownloadConfirmModalProps {
  isOpen: boolean;
  selectedCount: number;
  options: DownloadOptions;
  counts: DownloadItemCounts;
  isSubmitting: boolean;
  /** Selected results whose files are still being looked up; `counts` leaves them out. */
  pendingCount?: number;
  /** Selected results whose files could not be looked up. */
  failedCount?: number;
  onRetryFailed?: () => void;
  onOptionsChange: (options: DownloadOptions) => void;
  onConfirm: () => void;
  onClose: () => void;
}

export function DownloadConfirmModal({
  isOpen,
  selectedCount,
  options,
  counts,
  isSubmitting,
  pendingCount = 0,
  failedCount = 0,
  onRetryFailed,
  onOptionsChange,
  onConfirm,
  onClose,
}: DownloadConfirmModalProps) {
  const selectedItemCount =
    (options.figureImages ? counts.figureImages : 0) +
    (options.jsonFigures ? counts.jsonFigures : 0) +
    (options.rawData ? counts.rawData : 0);

  const isPending = pendingCount > 0;

  const toggle = (key: keyof DownloadOptions) => {
    onOptionsChange({ ...options, [key]: !options[key] });
  };

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && !isSubmitting && onClose()}>
      <DialogContent className="max-w-lg">
        <div className="flex items-start justify-between gap-3">
          <div>
            <DialogTitle className="font-medium">Download task artifacts</DialogTitle>
            <DialogDescription className="text-sm text-base-content/70 mt-1">
              {selectedCount} task result{selectedCount === 1 ? "" : "s"} selected
            </DialogDescription>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-circle"
            onClick={onClose}
            disabled={isSubmitting}
            title="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-2">
          <DownloadOptionRow
            icon={<Image className="h-4 w-4" />}
            label="Figure images"
            count={counts.figureImages}
            isPending={isPending}
            checked={options.figureImages}
            onToggle={() => toggle("figureImages")}
          />
          <DownloadOptionRow
            icon={<FileJson className="h-4 w-4" />}
            label="JSON figures"
            count={counts.jsonFigures}
            isPending={isPending}
            checked={options.jsonFigures}
            onToggle={() => toggle("jsonFigures")}
          />
          <DownloadOptionRow
            icon={<Database className="h-4 w-4" />}
            label="Raw data"
            count={counts.rawData}
            isPending={isPending}
            checked={options.rawData}
            onToggle={() => toggle("rawData")}
          />
        </div>

        {isPending && (
          <p role="status" className="mt-3 flex items-center gap-2 text-xs text-base-content/60">
            <span className="loading loading-spinner loading-xs" aria-hidden="true" />
            Looking up files of the selected results
          </p>
        )}
        {!isPending && failedCount > 0 && (
          <div
            role="alert"
            className="mt-3 flex items-center justify-between gap-3 rounded-field border border-warning/40 bg-warning/10 px-3 py-2 text-xs"
          >
            <span>
              Files of {failedCount} result{failedCount === 1 ? "" : "s"} could not be looked up and
              will be left out
            </span>
            <button
              type="button"
              className="btn btn-xs"
              onClick={onRetryFailed}
              disabled={isSubmitting}
            >
              <RotateCw data-icon="inline-start" aria-hidden="true" />
              Retry
            </button>
          </div>
        )}

        <div className="modal-action">
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={isSubmitting}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={onConfirm}
            disabled={isSubmitting || isPending || selectedItemCount === 0}
          >
            {isSubmitting ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
            ) : null}
            Download
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function DownloadOptionRow({
  icon,
  label,
  count,
  isPending,
  checked,
  onToggle,
}: {
  icon: ReactNode;
  label: string;
  count: number;
  /** The count is not final, so the kind stays selectable and shows no number. */
  isPending: boolean;
  checked: boolean;
  onToggle: () => void;
}) {
  const isEmpty = count === 0 && !isPending;
  return (
    <label
      className={`choice-field items-center gap-3 rounded-lg border border-base-300 px-3 py-2 ${
        isEmpty ? "" : "hover:bg-base-200"
      }`}
    >
      <span className="flex flex-1 items-center gap-2 text-sm">
        {icon}
        {label}
      </span>
      <span className="text-xs text-base-content/60">{isPending ? "…" : count}</span>
      <input
        type="checkbox"
        className="checkbox checkbox-sm"
        checked={checked}
        onChange={onToggle}
        disabled={isEmpty}
      />
    </label>
  );
}
