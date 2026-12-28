import { X } from "lucide-react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

import { LinkedForumPanel } from "./LinkedForumPanel";
import { formatTargetLabel } from "./targetForumLinks";

interface OverviewTargetForumDialogProps {
  chipId: string;
  /** "0" for a qubit, "0-1" for a coupling. */
  targetId: string;
  cooldownId?: string | null;
  onClose: () => void;
}

/** Dialog listing the forum topics of the qubit or coupling picked on the overview topology. */
export function OverviewTargetForumDialog({
  chipId,
  targetId,
  cooldownId,
  onClose,
}: OverviewTargetForumDialogProps) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-xl">
        <div className="mb-4 flex items-start justify-between gap-2">
          <div>
            <DialogTitle>{formatTargetLabel(targetId)}</DialogTitle>
            <DialogDescription className="mt-0.5 text-sm text-base-content/60">
              Forum topics about this target on {chipId}.
            </DialogDescription>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-circle"
            onClick={onClose}
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <LinkedForumPanel chipId={chipId} targetId={targetId} cooldownId={cooldownId} />
      </DialogContent>
    </Dialog>
  );
}
