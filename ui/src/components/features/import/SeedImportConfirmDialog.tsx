"use client";

import { AlertTriangle, Loader2 } from "lucide-react";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

import { formatValue, type ImportEntry } from "./seedParameters";

interface SeedImportConfirmDialogProps {
  selectedChip: string;
  entries: ImportEntry[];
  isPending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function SeedImportConfirmDialog({
  selectedChip,
  entries,
  isPending,
  onConfirm,
  onCancel,
}: SeedImportConfirmDialogProps) {
  return (
    <Dialog open onOpenChange={(open) => !open && !isPending && onCancel()}>
      <DialogContent>
        <div className="flex items-start gap-3">
          <AlertTriangle className="h-6 w-6 text-warning flex-shrink-0 mt-1" />
          <div className="min-w-0 flex-1">
            <DialogTitle>Review calibration updates</DialogTitle>
            <DialogDescription className="py-3">
              Apply {entries.length} value(s) to {selectedChip}.{" "}
              <span className="font-medium text-warning">
                {
                  entries.filter(
                    (entry) => entry.currentValue !== null && entry.currentValue !== undefined,
                  ).length
                }{" "}
                existing value(s)
              </span>{" "}
              will be overwritten.
            </DialogDescription>
            <div className="max-h-72 overflow-auto rounded-lg border border-base-300">
              <table className="table table-xs">
                <thead>
                  <tr>
                    <th>Parameter</th>
                    <th>Qubit</th>
                    <th>YAML</th>
                    <th>Current QDash</th>
                    <th>Proposed</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((entry) => (
                    <tr key={`${entry.parameterName}:${entry.qid}`}>
                      <td>
                        <span className="font-medium">{entry.parameterName}</span>
                        {entry.edited && (
                          <span className="badge badge-info badge-xs ml-2">Edited</span>
                        )}
                      </td>
                      <td className="font-mono">{entry.qid}</td>
                      <td className="font-mono text-base-content/60">
                        {formatValue(entry.yamlValue)}
                      </td>
                      <td className="font-mono text-base-content/60">
                        {formatValue(entry.currentValue)}
                      </td>
                      <td className="font-mono font-medium text-success">
                        {formatValue(entry.value)} {entry.unit}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
        <div className="modal-action">
          <button type="button" className="btn btn-ghost" onClick={onCancel} disabled={isPending}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-warning"
            onClick={onConfirm}
            disabled={isPending}
          >
            {isPending ? (
              <>
                <Loader2 data-icon="inline-start" className="animate-spin" />
                Importing...
              </>
            ) : (
              `Apply ${entries.length} values`
            )}
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
