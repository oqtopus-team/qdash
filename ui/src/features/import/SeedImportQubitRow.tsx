import { Pencil, RotateCcw, Trash2 } from "lucide-react";
import { useId } from "react";

import {
  STATUS_LABELS,
  STATUS_STYLES,
  formatComparisonValue,
  formatValue,
  parseImportValue,
  proposedUnit,
  type ParameterData,
  type QubitData,
} from "./seedParameters";
import { CurrentValue } from "./SeedUnitLabels";
import type { SeedParametersState } from "./useSeedParameters";

interface SeedImportQubitRowProps {
  paramName: string;
  paramData: ParameterData;
  qid: string;
  qubitData: QubitData;
  paramSelected: Set<string>;
  parameterEdits: Record<string, string>;
  state: SeedParametersState;
}

export function SeedImportQubitRow({
  paramName,
  paramData,
  qid,
  qubitData,
  paramSelected,
  parameterEdits,
  state,
}: SeedImportQubitRowProps) {
  const {
    editingCell,
    setEditingCell,
    editingDraft,
    setEditingDraft,
    setDeleteTarget,
    deleteMutation,
    toggleQubit,
    setEditedValue,
    resetEditedValue,
  } = state;
  const errorId = useId();
  const cellKey = `${paramName}:${qid}`;
  const editedRaw = parameterEdits[qid];
  const isEdited = editedRaw !== undefined;
  const isEditing = editingCell === cellKey;
  const parsedValue = isEdited ? parseImportValue(editedRaw) : null;
  const inputValue = editedRaw ?? String(qubitData.yaml_value ?? "");
  const isInvalid = isEditing && parseImportValue(editingDraft) === null;
  const selectable = qubitData.status !== "same" || isEdited;
  const valueUnit = proposedUnit(qubitData, paramData.unit);

  return (
    <tr
      className={
        isEdited
          ? "bg-info/5"
          : qubitData.status === "same"
            ? "opacity-60"
            : qubitData.status === "different"
              ? "bg-warning/5"
              : ""
      }
    >
      <td>
        <span className="font-mono">{qid}</span>
        {qubitData.yaml_qid && qubitData.yaml_qid !== qid && (
          <span className="ml-2 text-xs text-base-content/50">
            YAML: <span className="font-mono">{qubitData.yaml_qid}</span>
          </span>
        )}
      </td>
      <td>
        <input
          type="checkbox"
          className="checkbox checkbox-xs"
          aria-label={`Select ${paramName} for qubit ${qid}`}
          checked={paramSelected.has(qid)}
          disabled={!selectable}
          onChange={() => toggleQubit(paramName, qid)}
        />
      </td>
      <td className="font-mono text-xs text-base-content/60">
        <span title={String(qubitData.yaml_value ?? "-")}>
          {formatComparisonValue(qubitData.yaml_value, qubitData.status === "different")}
        </span>
      </td>
      <td className="font-mono text-xs font-medium">
        <CurrentValue
          value={qubitData.qdash_value}
          unit={qubitData.qdash_unit}
          detailed={qubitData.status === "different"}
        />
      </td>
      <td className="min-w-48">
        {isEditing ? (
          <div className="flex items-center gap-1">
            <input
              autoFocus
              type="text"
              inputMode="decimal"
              aria-invalid={isInvalid || undefined}
              aria-describedby={isInvalid ? errorId : undefined}
              className={`input input-xs input-bordered w-36 font-mono ${isInvalid ? "input-error" : "input-info"}`}
              aria-label={`Proposed value for ${paramName}, qubit ${qid}`}
              value={editingDraft}
              onChange={(event) => setEditingDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !isInvalid) {
                  setEditedValue(paramName, qid, editingDraft, qubitData.yaml_value);
                  setEditingCell(null);
                }
                if (event.key === "Escape") setEditingCell(null);
              }}
            />
            {valueUnit && <span className="text-xs text-base-content/50">{valueUnit}</span>}
            <button
              type="button"
              className="btn btn-xs btn-primary"
              disabled={isInvalid}
              onClick={() => {
                setEditedValue(paramName, qid, editingDraft, qubitData.yaml_value);
                setEditingCell(null);
              }}
            >
              Save
            </button>
            {qubitData.qdash_value !== null && qubitData.qdash_value !== undefined && (
              <button
                type="button"
                className="btn btn-xs btn-error btn-outline"
                aria-label={`Delete current ${paramName} for qubit ${qid}`}
                onClick={() => {
                  deleteMutation.reset();
                  setDeleteTarget({
                    parameterName: paramName,
                    qid,
                    value: qubitData.qdash_value as number | string,
                    unit: qubitData.qdash_unit ?? "",
                  });
                }}
              >
                <Trash2 data-icon="inline-start" aria-hidden="true" />
                Delete
              </button>
            )}
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setEditingCell(null)}
            >
              Cancel
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <span className={`font-mono text-xs ${selectable ? "font-medium text-success" : ""}`}>
              {formatValue(isEdited ? parsedValue : qubitData.yaml_value)}
            </span>
            {valueUnit && (isEdited || qubitData.yaml_value !== null) && (
              <span className="text-xs text-base-content/50">{valueUnit}</span>
            )}
            {isEdited && <span className="badge badge-info badge-xs">Edited</span>}
          </div>
        )}
        {isInvalid && (
          <p id={errorId} className="mt-1 text-xs text-error">
            Enter a valid number.
          </p>
        )}
      </td>
      <td>
        {qubitData.yaml_value === null && !isEdited ? (
          <span className="badge badge-ghost badge-xs">Current</span>
        ) : (
          <span className={`badge badge-xs ${STATUS_STYLES[qubitData.status]}`}>
            {STATUS_LABELS[qubitData.status]}
          </span>
        )}
      </td>
      <td>
        <div className="flex justify-end gap-1">
          {isEdited && (
            <button
              type="button"
              className="btn btn-xs btn-ghost btn-square"
              aria-label={`Reset ${paramName} for qubit ${qid} to YAML value`}
              title="Reset to YAML value"
              onClick={() => resetEditedValue(paramName, qid, qubitData.status === "same")}
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            className="btn btn-xs btn-ghost btn-square"
            aria-label={`Edit ${paramName} for qubit ${qid}`}
            title="Edit import value"
            onClick={() => {
              setEditingDraft(inputValue);
              setEditingCell(cellKey);
            }}
          >
            <Pencil className="h-3.5 w-3.5" />
          </button>
        </div>
      </td>
    </tr>
  );
}
