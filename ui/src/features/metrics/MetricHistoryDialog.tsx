import type { ReactNode } from "react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

interface MetricHistoryDialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description: string;
  /** The history view, such as `QubitMetricHistoryModal`. */
  children: ReactNode;
}

/** Full-height history dialog the canvas inspectors open, laid out like the grids' modals. */
export function MetricHistoryDialog({
  open,
  onClose,
  title,
  description,
  children,
}: MetricHistoryDialogProps) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        className="max-sm:top-auto max-sm:bottom-0 max-sm:translate-y-0 max-sm:rounded-b-none w-full p-0 h-[90vh] sm:h-[95vh] !overflow-hidden flex flex-col"
        style={{ maxWidth: "1800px" }}
      >
        <div className="px-4 sm:px-6 py-3 sm:py-4 border-b border-base-300 flex items-center justify-between">
          <div className="min-w-0 flex-1">
            <DialogTitle className="text-sm font-medium truncate">{title}</DialogTitle>
            <DialogDescription className="text-sm text-base-content/70 mt-0.5 sm:mt-1">
              {description}
            </DialogDescription>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn btn-ghost btn-sm btn-circle flex-shrink-0 ml-2"
            aria-label="Close history"
          >
            ✕
          </button>
        </div>
        <div className="flex-1 overflow-auto p-3 sm:p-6">{children}</div>
      </DialogContent>
    </Dialog>
  );
}
