"use client";

import Link from "next/link";

import type { MetricScriptSummary } from "@/schemas";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

interface SharingBlockedDialogProps {
  /** Why sharing is blocked: the server's reason, or null when the scripts explain it. */
  blocked: { message: string | null } | null;
  privateScripts: MetricScriptSummary[];
  onClose: () => void;
}

/** Explains why a dashboard cannot be shared yet; nothing is shared on the user's behalf. */
export function SharingBlockedDialog({
  blocked,
  privateScripts,
  onClose,
}: SharingBlockedDialogProps) {
  return (
    <Dialog open={blocked !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogTitle>Share with project</DialogTitle>
        <DialogDescription className="mt-1 text-xs text-base-content/60">
          A shared dashboard can only show scripts that are shared with the project
        </DialogDescription>
        <div className="mt-3 flex flex-col gap-3 text-sm">
          {blocked?.message && (
            <div role="alert" className="alert alert-warning alert-soft text-sm">
              {blocked.message}
            </div>
          )}
          {privateScripts.length > 0 && (
            <>
              <p>
                These scripts are private. Share each one first, or replace its panels, then share
                the dashboard. Nothing is shared on your behalf.
              </p>
              <ul className="divide-y divide-base-content/10 rounded-[var(--radius-box)] border border-base-content/10">
                {privateScripts.map((script) => (
                  <li
                    key={script.script_id}
                    className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                  >
                    <span className="min-w-0">
                      <span className="block truncate font-medium">{script.name}</span>
                      <span className="block text-xs text-base-content/60">
                        by {script.owner_username}
                      </span>
                    </span>
                    {script.can_edit ? (
                      <Link
                        href={`/dashboards/scripts/${script.script_id}#metric-script-settings`}
                        className="btn btn-sm"
                      >
                        Open script settings
                      </Link>
                    ) : (
                      <span className="text-xs text-base-content/60">
                        Ask {script.owner_username} to share it
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
        <div className="modal-action mt-2">
          <button type="button" className="btn" onClick={onClose}>
            Close
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
