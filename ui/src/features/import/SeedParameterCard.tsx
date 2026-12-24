import { ChevronDown, ChevronRight } from "lucide-react";

import { SeedImportQubitRow } from "./SeedImportQubitRow";
import type { ParameterData } from "./seedParameters";
import { CurrentValue, ParameterUnitLabel } from "./SeedUnitLabels";
import type { SeedParametersState } from "./useSeedParameters";

interface SeedParameterCardProps {
  paramName: string;
  paramData: ParameterData;
  state: SeedParametersState;
}

export function SeedParameterCard({ paramName, paramData, state }: SeedParameterCardProps) {
  const {
    viewMode,
    expandedParams,
    selectedQubits,
    editedValues,
    toggleParam,
    selectAllInParam,
    clearParamSelection,
  } = state;
  const isExpanded = expandedParams.has(paramName);
  const paramSelected = selectedQubits[paramName] || new Set<string>();
  const paramCounts = Object.values(paramData.qubits).reduce(
    (result, qubit) => ({
      ...result,
      [qubit.status]: result[qubit.status] + 1,
    }),
    { new: 0, different: 0, same: 0 },
  );
  const parameterEdits = editedValues[paramName] ?? {};
  const selectableCount = Object.entries(paramData.qubits).filter(
    ([qid, qubit]) => qubit.status !== "same" || parameterEdits[qid] !== undefined,
  ).length;

  return (
    <div className="overflow-hidden rounded-box border border-base-300 bg-base-100">
      {/* Parameter Header */}
      <button
        type="button"
        className="flex w-full flex-col gap-2 p-3 text-left transition-colors hover:bg-base-200 sm:flex-row sm:items-center sm:justify-between"
        onClick={() => toggleParam(paramName)}
        aria-expanded={isExpanded}
      >
        <div className="flex flex-wrap items-center gap-2 pl-6 sm:pl-0">
          {isExpanded ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          <span className="font-medium">{paramName}</span>
          <ParameterUnitLabel paramData={paramData} />
        </div>
        <div className="flex items-center gap-2">
          {viewMode === "import" && (
            <>
              {paramCounts.new > 0 && (
                <span className="badge badge-success badge-sm">{paramCounts.new} new</span>
              )}
              {paramCounts.different > 0 && (
                <span className="badge badge-warning badge-sm">
                  {paramCounts.different} different
                </span>
              )}
              {paramSelected.size > 0 && (
                <span className="badge badge-primary badge-sm">{paramSelected.size} selected</span>
              )}
              {Object.keys(parameterEdits).length > 0 && (
                <span className="badge badge-info badge-sm">
                  {Object.keys(parameterEdits).length} edited
                </span>
              )}
            </>
          )}
          <span className="text-xs text-base-content/60">
            {Object.keys(paramData.qubits).length} qubits
          </span>
        </div>
      </button>

      {/* Qubit Table */}
      {isExpanded && (
        <div className="border-t border-base-300 bg-base-100 p-3">
          {/* Quick Actions */}
          {viewMode === "import" && (
            <div className="mb-3 flex gap-2">
              <button
                className="btn btn-xs btn-ghost"
                onClick={(e) => {
                  e.stopPropagation();
                  selectAllInParam(paramName, paramData);
                }}
                disabled={selectableCount === 0}
              >
                Select All ({selectableCount})
              </button>
              <button
                className="btn btn-xs btn-ghost"
                onClick={(e) => {
                  e.stopPropagation();
                  clearParamSelection(paramName);
                }}
                disabled={paramSelected.size === 0}
              >
                Clear
              </button>
            </div>
          )}

          <div className="overflow-x-auto rounded-box border border-base-300">
            <table className="table table-xs table-zebra">
              <thead>
                <tr>
                  <th>Qubit</th>
                  {viewMode === "database" && <th>Current QDash</th>}
                  {viewMode === "import" && (
                    <>
                      <th className="w-8">
                        <span className="sr-only">Select</span>
                      </th>
                      <th>YAML{paramData.unit && ` (${paramData.unit})`}</th>
                      <th>Current QDash</th>
                      <th>Proposed</th>
                      <th>Status</th>
                      <th className="w-12">
                        <span className="sr-only">Edit</span>
                      </th>
                    </>
                  )}
                </tr>
              </thead>
              <tbody>
                {Object.entries(paramData.qubits).map(([qid, qubitData]) => {
                  if (viewMode === "database") {
                    return (
                      <tr key={qid}>
                        <td className="font-mono">{qid}</td>
                        <td className="font-mono text-xs font-medium">
                          <CurrentValue
                            value={qubitData.qdash_value}
                            unit={qubitData.qdash_unit}
                            detailed={false}
                          />
                        </td>
                      </tr>
                    );
                  }

                  return (
                    <SeedImportQubitRow
                      key={qid}
                      paramName={paramName}
                      paramData={paramData}
                      qid={qid}
                      qubitData={qubitData}
                      paramSelected={paramSelected}
                      parameterEdits={parameterEdits}
                      state={state}
                    />
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
