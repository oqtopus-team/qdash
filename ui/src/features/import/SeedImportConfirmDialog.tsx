import { AlertTriangle } from "lucide-react";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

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
  const overwriteCount = entries.filter(
    (entry) => entry.currentValue !== null && entry.currentValue !== undefined,
  ).length;

  return (
    <ConfirmDialog
      open
      title="Review calibration updates"
      description={
        <>
          Apply {entries.length} value(s) to {selectedChip}.{" "}
          <span className="font-medium text-warning">{overwriteCount} existing value(s)</span> will
          be overwritten.
        </>
      }
      confirmLabel={`Apply ${entries.length} values`}
      pendingLabel="Importing..."
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onCancel()}
      pending={isPending}
      tone="warning"
      contentClassName="max-w-lg"
      titlePrefix={<AlertTriangle className="mt-1 h-6 w-6 text-warning" aria-hidden="true" />}
    >
      <div className="mt-3 max-h-72 overflow-auto rounded-lg border border-base-300">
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
                  {entry.edited && <span className="badge badge-info badge-xs ml-2">Edited</span>}
                </td>
                <td className="font-mono">{entry.qid}</td>
                <td className="font-mono text-base-content/60">{formatValue(entry.yamlValue)}</td>
                <td className="font-mono text-base-content/60">
                  {formatValue(entry.currentValue)}
                  {entry.currentValue !== null && ` ${entry.currentUnit || "(no unit)"}`}
                </td>
                <td className="font-mono font-medium text-success">
                  {formatValue(entry.value)} {entry.unit}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </ConfirmDialog>
  );
}
